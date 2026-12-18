from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUTPUT = ROOT / "output"
CV_MASTER = ROOT / "cv_master.md"


def load_config() -> dict:
    cfg = ROOT / "config.toml"
    if not cfg.exists():   # premier lancement : on part du modèle publié (config.toml n'est jamais versionné)
        import shutil, sys
        shutil.copy(ROOT / "config.example.toml", cfg)
        print("config.toml créé depuis config.example.toml : renseigne ton adresse Gmail ([mail] gmail_address).", file=sys.stderr)
    with open(cfg, "rb") as f:
        return tomllib.load(f)
