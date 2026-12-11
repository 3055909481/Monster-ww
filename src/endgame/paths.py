"""AppData-safe path helpers for endgame configs, caches, and bundled assets."""

from pathlib import Path

from Mon.util.config import Config

ROOT_DIR = Path(__file__).resolve().parents[2]
ASSETS_DATA_DIR = ROOT_DIR / 'assets' / 'data'
WORKSHOP_BUNDLE_DIR = ROOT_DIR / 'workshop_bundle'


def config_dir() -> Path:
    folder = getattr(Config, 'config_folder', None) or 'configs'
    return Path(folder)


def cache_dir() -> Path:
    return config_dir().parent / 'cache' / 'endgame'
