# VoixFlash

[Read in English](README.md)

Pour écrire sans taper. Tu parles, et ton texte apparaît là où se trouve ton curseur. C'est
gratuit, ça marche sans internet, et rien ne quitte ton Mac.

VoixFlash vit dans la barre des menus. Il transcrit aussi tes réunions, et les fichiers audio ou
vidéo que tu as déjà.

## Installer

Il te faut un Mac à puce Apple (M1 ou plus récent), macOS 14 ou plus récent, et internet le temps
de l'installation.

1. Sur la page du projet : bouton vert **Code**, puis **Download ZIP**. Décompresse le fichier.
2. Double-clique sur **`install.command`**. Laisse tous les fichiers ensemble.
3. macOS le bloque, car l'application n'est pas signée auprès d'Apple. Ouvre **Réglages Système ›
   Confidentialité et sécurité**, tout en bas, et clique **Ouvrir quand même**.
4. Une fenêtre noire s'ouvre et travaille quelques minutes. Un micro apparaît ensuite en haut à
   droite de l'écran.

Pour mettre à jour, refais la même chose : tes réglages, ton historique et tes autorisations
restent.

## Donner les trois autorisations

Une seule fois. Icône VoixFlash › **Aide & autorisations**, puis les trois boutons :

1. **Microphone**, pour t'entendre.
2. **Accessibilité**, pour coller le texte.
3. **Surveillance des entrées**, pour reconnaître ta touche de dictée.

Dans ces listes, VoixFlash s'appelle **Python**. Termine par **Redémarrer VoixFlash**.

## T'en servir

**Dicter.** Place ton curseur, maintiens **Option droite**, attends le petit son, parle, relâche.
Échap annule. Si rien ne s'est écrit : icône › **Recoller la dernière dictée**.

**Une réunion.** Icône › **Démarrer une réunion**, puis **Arrêter la réunion**. Pendant la réunion,
ta touche de dictée pose un repère, pour retrouver un moment important. L'audio s'enregistre au fur
et à mesure : si le Mac s'éteint, ou si tu annules la transcription, VoixFlash te propose de le
transcrire au redémarrage.

**Un fichier.** Icône › **Réunions › Importer un fichier audio…** Tu peux arrêter en route et garder
ce qui est déjà écrit.

**Tes mots à toi.** Icône › **Texte dicté › Ajouter un mot au vocabulaire…** pour un nom propre ou un
mot de ton métier. « voie flash » devient « VoixFlash ».

**Qui parle.** Icône › **Réunions › Séparer les locuteurs**. Tu peux ensuite donner un nom à chaque
voix, ou le même nom à deux voix pour les réunir.

**Plus vite ou plus précis.** Icône › **Qualité / vitesse**. Plus la qualité est haute, plus c'est
lent.

Tout le reste est expliqué dans l'application : **Aide & autorisations › Mode d'emploi complet**.

## Ce qu'il faut savoir

- Le texte arrive quand tu relâches la touche, pas pendant que tu parles.
- Le français et l'anglais mélangés dans la même phrase passent mal.
- Quand plusieurs personnes parlent en même temps, les voix se séparent moins bien.
- Le moteur peut mal entendre, ou inventer un mot. Relis avant de t'appuyer sur un texte.
- Tes textes sont gardés sur ton Mac, en clair, dans `~/Library/Application Support/VoixFlash`.
  Les journaux ne contiennent jamais ce que tu dis.

## Si ça coince

- **Rien ne s'écrit** : vérifie **Accessibilité** et **Surveillance des entrées**, puis **Redémarrer
  VoixFlash**.
- **La touche ne répond plus** : **Aide & autorisations › La touche de dictée ne répond plus ?**
- **« Le micro n'a rien capté »** : regarde **Réglages Système › Son**, et si un appel vidéo occupe
  le micro.
- **« macOS ne laisse pas VoixFlash utiliser le dossier Documents »** : **Réglages Système ›
  Confidentialité et sécurité › Fichiers et dossiers › Python**, active **Documents**.
- **Pas d'icône** : sur un MacBook, elle peut se cacher derrière l'encoche. Retire quelques icônes
  voisines.
- **Demander de l'aide** : **Aide & autorisations › Copier les informations système**, puis colle le
  bloc dans ton message. Il cite le nom de tes micros, jamais ce que tu as dicté.

## Désinstaller

Double-clique sur **`uninstall.command`**. Il demande confirmation, car il efface aussi
l'historique. Tes fichiers déjà exportés dans Documents restent.

## Licence

[MIT](LICENSE). Les bibliothèques gardent la leur ; pynput est sous LGPL-3.0.
