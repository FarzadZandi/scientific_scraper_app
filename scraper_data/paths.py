"""data_dir and cache_max_gb: from storage.yaml in the project folder (optional), else the defaults.
SCIENTIFIC_SCRAPER_DATA (environment) overrides data_dir; the offline tests use it to stay out of _data."""
from __future__ import annotations

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_DATA = "SCIENTIFIC_SCRAPER_DATA"
DEFAULTS = {"data_dir": "auto", "cache_max_gb": 3.0}
SETTINGS_FILE = "storage.yaml"


def settings(root: Path | None = None) -> dict:
    """storage.yaml as a dict (simple 'key: value' lines; read without PyYAML, which may not be installed yet)."""
    out = dict(DEFAULTS)
    path = Path(root or ROOT) / SETTINGS_FILE
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return out
    for line in text.splitlines():
        m = re.match(r"\s*([A-Za-z_]+)\s*:\s*(.*?)\s*$", line)
        if not m or line.lstrip().startswith("#"):
            continue
        key, value = m.group(1), m.group(2)
        if value.startswith(("'", '"')):
            q = value[0]
            value = value[1:value.find(q, 1)] if value.find(q, 1) > 0 else value[1:]
        else:
            value = value.split(" #", 1)[0].strip()
        if key == "cache_max_gb":
            try:
                out[key] = max(0.1, float(value))
            except ValueError:
                pass
        elif key in DEFAULTS:
            out[key] = value
    return out


def data_dir(root: Path | None = None) -> Path:
    root = Path(root or ROOT)
    env = os.environ.get(ENV_DATA, "").strip()
    value = env or str(settings(root).get("data_dir") or "auto").strip()
    if not value or value.lower() == "auto":
        return root / "_data"
    p = Path(os.path.expandvars(os.path.expanduser(value)))
    return p if p.is_absolute() else root / p


def cache_dir(tool: str, root: Path | None = None) -> Path:
    return data_dir(root) / "cache" / tool


def models_dir(root: Path | None = None) -> Path:
    return data_dir(root) / "models"


def lib_dir(root: Path | None = None) -> Path:
    return data_dir(root) / "lib"


def cache_max_gb(root: Path | None = None) -> float:
    return float(settings(root).get("cache_max_gb") or DEFAULTS["cache_max_gb"])


def old_home() -> Path:
    """The folder older versions used (venv, caches, model), outside the project."""
    return Path(os.environ.get("USERPROFILE") or Path.home()) / ".scientific_scraper"
