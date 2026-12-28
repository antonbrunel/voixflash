"""Point d'entrée : `python -m voixflash`."""

import os

# huggingface_hub lit ces délais au moment de son import. Sans eux, un CDN qui ne répond
# pas (portail captif, VPN) laisse l'app sur « chargement » indéfiniment, sans message.
os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "20")
os.environ.setdefault("HF_HUB_ETAG_TIMEOUT", "10")
# L'app annonce « aucune télémétrie » : cela vaut aussi pour ses bibliothèques.
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

from voixflash.app import VoixFlashApp  # noqa: E402
from voixflash.config import ensure_dirs, log  # noqa: E402


def main() -> None:
    ensure_dirs()
    try:
        VoixFlashApp().run()
    except Exception as e:
        log(f"FATAL : {e}")
        raise


if __name__ == "__main__":
    main()
