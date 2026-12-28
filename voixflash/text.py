"""Nettoyage du texte reconnu : phrases parasites, hésitations, vocabulaire de l'utilisateur.

Tout se fait APRÈS la transcription, sans modèle. Le vocabulaire n'est volontairement pas
passé au décodeur (hotwords, initial_prompt) : une courte liste de mots y domine la sortie
et dégrade le reste de la phrase."""

import functools
import json
import os
import re
import unicodedata
from collections.abc import Callable, Iterable
from typing import Any

from voixflash.config import VOCAB_PATH, log, save_json

# Phrase bien ponctuée donnée en amorce à Whisper, qui poursuit dans le même registre.
# Très courte à dessein : ce n'est pas une liste de vocabulaire.
STYLE_PROMPTS = {
    "fr": "Bonjour, comment allez-vous ? Ravi de vous rencontrer.",
    "en": "Hello, how are you? Nice to meet you.",
}


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s)
                   if unicodedata.category(c) != "Mn")


# ---------------------------------------------------------------- phrases parasites --
# Sur du silence, Whisper invente des crédits de sous-titres et des formules de fin de
# vidéo. Mieux vaut en laisser passer une que supprimer de la vraie parole, d'où deux
# niveaux :
#   - un PASSAGE qui est à lui seul un crédit connu est retiré, où qu'il soit ;
#   - une formule qu'on pourrait vouloir dicter (« Abonnez-vous ») n'est retirée que si
#     elle constitue la TOTALITÉ de l'enregistrement.
_CREDIT_RE = re.compile(
    r"^\W*(?:"
    r"(?:sous-?titr\w+|subtitles)\b.*(?:amara\.org|soustitreur\.com|société radio)"
    r"|(?:www\.)?(?:amara\.org|soustitreur\.com)\W*$"
    r")", re.IGNORECASE)
_WHOLE_CREDIT_RE = re.compile(r"^\W*sous-?titres (?:réalisés|faits?) par\b", re.IGNORECASE)
_CREDIT_MAX_WORDS = 12

HALLUCINATION_PHRASES = (
    "merci d'avoir regardé cette vidéo",
    "merci d'avoir regardé",
    "merci à tous d'avoir regardé cette vidéo",
    "abonnez-vous",
    "n'oubliez pas de vous abonner",
    "n'hésitez pas à vous abonner",
    "abonnez-vous à la chaîne",
    "likez et abonnez-vous",
    "à bientôt pour une nouvelle vidéo",
    "merci d'avoir suivi cette vidéo",
    "thanks for watching",
    "thank you for watching",
    "please subscribe",
    *STYLE_PROMPTS.values(),       # Whisper répète parfois son amorce sur du silence
)


def _normalized_phrase(text: str) -> str:
    words = strip_accents(text.lower()).replace("’", "'").split()
    return " ".join(words).strip(" .,!?;:…-\u2013\u2014\"«»")


_WHOLE_PHRASES = frozenset(_normalized_phrase(p) for p in HALLUCINATION_PHRASES)


def is_subtitle_credit(text: str) -> bool:
    """True si CE PASSAGE n'est qu'un crédit de sous-titres inventé."""
    return len(text.split()) <= _CREDIT_MAX_WORDS and bool(_CREDIT_RE.match(text))


def is_probably_hallucination(text: str) -> bool:
    """True si le texte ENTIER d'un enregistrement se résume à une phrase parasite."""
    if not text.strip():
        return False
    return (is_subtitle_credit(text)
            or (len(text.split()) <= _CREDIT_MAX_WORDS and bool(_WHOLE_CREDIT_RE.match(text)))
            or _normalized_phrase(text) in _WHOLE_PHRASES)


def drop_credits(segments: Iterable[Any]) -> list[Any]:
    """Passages de Whisper (objets avec .text) sans les crédits inventés."""
    return [s for s in segments if not is_subtitle_credit(s.text)]


# ----------------------------------------------------------------------- nettoyage --
# Ce ne sont des mots ni en français ni en anglais.
FILLERS_UNIVERSAL = ("euh", "euhm", "euhh", "heuh", "hmm", "hmmm", "mmm", "mmh", "ehm", "ehmm")
# « hum » est un mot anglais et « um » un mot portugais : retirés seulement quand la
# langue est établie.
FILLERS_BY_LANGUAGE = {
    "fr": ("hum", "humm", "heu"),
    "en": ("um", "umm", "uh", "uhm", "erm"),
}

# Un mot = lettres et chiffres, apostrophes internes comprises (« aujourd'hui »).
WORD_RE = re.compile(r"\w+(?:['’]\w+)*")


def fail_open(step: Callable[..., str]) -> Callable[..., str]:
    """Une étape de nettoyage en erreur rend le texte reçu : jamais de dictée perdue."""
    @functools.wraps(step)
    def wrapper(text: str, *args: Any, **kwargs: Any) -> str:
        try:
            return step(text, *args, **kwargs)
        except Exception as e:
            log(f"post-traitement « {step.__name__} » ignoré : {type(e).__name__}")
            return text
    return wrapper


@fail_open
def remove_fillers(text: str, language: str = "fr") -> str:
    """Retire les hésitations avec la ponctuation qu'elles laisseraient orpheline."""
    words = FILLERS_UNIVERSAL + FILLERS_BY_LANGUAGE.get(language, ())
    filler = rf"(?<![\w-])(?:{'|'.join(words)})(?![\w-])"
    blank = r"[^\S\n]*"

    # En tête de phrase, l'hésitation part avec sa ponctuation (« Oui. Euh. Je » donne
    # « Oui. Je ») et rend sa majuscule au mot suivant.
    def at_start(m: re.Match[str]) -> str:
        following = m["next"]
        return m["lead"] + (following.upper() if m["fillers"][0].isupper() else following)

    text = re.sub(rf"(?P<lead>(?:^|[.!?…\]]){blank})"
                  rf"(?P<fillers>(?:{filler}(?:{blank}[,.!?…])*{blank})+)(?P<next>\w?)",
                  at_start, text, flags=re.IGNORECASE | re.MULTILINE)
    return re.sub(rf"{filler}{blank},?", "", text, flags=re.IGNORECASE)


@fail_open
def collapse_stutters(text: str) -> str:
    """Trois répétitions ou plus d'un même mot n'en font qu'une.

    Deux sont conservées (« non non c'est bon »). Les nombres ne sont jamais touchés :
    « 06 22 22 22 10 » est un numéro de téléphone, pas un bégaiement."""
    return re.sub(r"\b([^\W\d_]+)((?:[^\S\n]+\1\b){2,})", r"\1", text, flags=re.IGNORECASE)


@fail_open
def apply_corrections(text: str, corrections: dict[str, str]) -> str:
    """Remplacements exacts, les déclencheurs les plus longs d'abord."""
    for trigger in sorted(corrections, key=len, reverse=True):
        # L'antislash est doublé : dans un texte de remplacement, re l'interpréterait.
        text = re.sub(rf"(?<!\w){re.escape(trigger)}(?!\w)",
                      corrections[trigger].replace("\\", r"\\"), text, flags=re.IGNORECASE)
    return text


def fold_key(s: str) -> str:
    """Clé de rapprochement : minuscules, sans accents ni ponctuation."""
    return "".join(ch for ch in strip_accents(s).lower() if ch.isalnum())


def edit_distance(a: str, b: str, cap: int) -> int:
    """Distance de Levenshtein, abandonnée (cap + 1) dès qu'elle dépasse `cap`."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > cap:
            return cap + 1
        prev = cur
    return prev[-1]


_VOCAB_MAX_KEY = 50
_VOCAB_MIN_JOINED = 8     # lettres exigées pour recoller des mots avec une faute


@fail_open
def apply_vocabulary(text: str, words: Iterable[str], threshold: float = 0.18) -> str:
    """Ramène les groupes de 1 à 3 mots proches du vocabulaire à l'orthographe voulue.

    Les groupes rattrapent ce que Whisper découpe (« voie flash » devient « VoixFlash »).
    La distance admise est proportionnelle à la longueur : les mots courts ne sont
    remplacés que s'ils ont exactement les mêmes lettres."""
    targets = [(w, k) for w in words if (k := fold_key(w)) and len(k) <= _VOCAB_MAX_KEY]
    tokens = [m.span() for m in WORD_RE.finditer(text)]
    if not targets or not tokens:
        return text

    @functools.cache
    def closest(i: int, n: int) -> tuple[float, str] | None:
        """(écart, mot du vocabulaire) pour les n mots à partir du i-ème, ou None."""
        span = text[tokens[i][0]:tokens[i + n - 1][1]]
        if n > 1 and re.search(r"[^\w \t'’-]", span):
            return None                       # un groupe ne franchit pas une ponctuation
        key = fold_key(span)
        if not key or len(key) > _VOCAB_MAX_KEY:
            return None
        best: tuple[float, str] | None = None
        for word, wk in targets:
            if wk == key:
                return 0.0, word
            if key in (wk + "s", wk + "x"):
                continue                      # un pluriel n'est pas une faute
            if n > 1 and len(key) < _VOCAB_MIN_JOINED:
                continue
            longest = max(len(wk), len(key))
            cap = int(threshold * longest)
            if (cap and (d := edit_distance(key, wk, cap)) <= cap
                    and (best is None or d / longest < best[0])):
                best = (d / longest, word)
        return best

    def swallows_neighbour(i: int, n: int, score: float) -> bool:
        """« à VoixFlash » est à une lettre de « VoixFlash » : sans ce contrôle, le « à »
        disparaîtrait. Si une partie du groupe convient aussi bien, c'est elle la bonne."""
        return any((part := closest(i + a, m)) is not None and part[0] <= score
                   for m in range(1, n) for a in range(n - m + 1))

    out, last, i = [], 0, 0
    while i < len(tokens):
        step = 1
        for n in range(min(3, len(tokens) - i), 0, -1):
            hit = closest(i, n)
            if hit and not (n > 1 and swallows_neighbour(i, n, hit[0])):
                out += [text[last:tokens[i][0]], hit[1]]
                last = tokens[i + n - 1][1]
                step = n
                break
        i += step
    out.append(text[last:])
    return "".join(out)


@fail_open
def tidy_spacing(text: str) -> str:
    """Espaces et virgules laissés par les étapes précédentes.

    Les espaces avant « ; : ! ? » restent : la typographie française les exige."""
    text = re.sub(r",([^\S\n]*[.!?…])", r"\1", text)
    text = re.sub(r"[^\S\n]{2,}", " ", text)
    text = re.sub(r"[^\S\n]+([,.])", r"\1", text)
    text = re.sub(r"[^\S\n]*\n[^\S\n]*", "\n", text)
    return text.strip()


def postprocess_text(text: str, language: str = "fr", vocab: dict[str, Any] | None = None,
                     remove_hesitations: bool = True) -> str:
    """Chaîne de nettoyage complète. `language` vide = langue incertaine."""
    if not text:
        return text
    vocab = vocab or empty_vocabulary()
    text = unicodedata.normalize("NFC", text)
    if remove_hesitations:
        text = remove_fillers(text, language)
    text = apply_vocabulary(text, vocab["mots"])
    text = apply_corrections(text, vocab["corrections"])
    text = collapse_stutters(text)
    return tidy_spacing(text)


# ------------------------------------------------------------------- vocabulaire --
def empty_vocabulary() -> dict[str, Any]:
    return {"mots": [], "corrections": {}}


def read_vocabulary() -> dict[str, Any]:
    """Vocabulaire de l'utilisateur. Lève ValueError si le fichier est abîmé.

    Le fichier s'édite à la main : l'appelant qui veut le RÉÉCRIRE doit s'arrêter sur
    cette erreur, sinon une virgule de trop effacerait toute la liste."""
    if not os.path.exists(VOCAB_PATH):
        return empty_vocabulary()
    with open(VOCAB_PATH, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("un objet JSON est attendu")
    words, corrections = data.get("mots", []), data.get("corrections", {})
    if not isinstance(words, list) or not isinstance(corrections, dict):
        raise ValueError("« mots » doit être une liste et « corrections » un objet")
    return {
        "mots": [w.strip() for w in words if isinstance(w, str) and w.strip()],
        "corrections": {k.strip(): v for k, v in corrections.items()
                        if isinstance(v, str) and k.strip()},
    }


def load_vocabulary() -> dict[str, Any]:
    """Vocabulaire pour une transcription : vide plutôt qu'une dictée perdue."""
    try:
        return read_vocabulary()
    except (OSError, ValueError) as e:
        log(f"vocabulaire illisible, ignoré : {type(e).__name__}")
        return empty_vocabulary()


def save_vocabulary(vocab: dict[str, Any]) -> bool:
    return save_json(VOCAB_PATH, {"mots": vocab["mots"], "corrections": vocab["corrections"]})
