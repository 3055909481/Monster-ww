"""Opt-in shadow-runtime layer: PEB scrubbing and module-list unlinking.

Ported from the community shadow-runtime layer (AGPL-3.0), trimmed to the
in-process parts that can be rolled back or rebuilt at startup:

* command line -- if the PEB copy mentions this application, overwrite it in
  place with a neutral loader-style string (never growing the buffer);
* environment block -- drop Python path variables and path-list entries that
  point at the install, then point ``ProcessParameters.Environment`` at a
  freshly allocated heap copy (the old block is deliberately leaked: the C
  runtime still holds a pointer to it);
* current directory -- reported only; no fake path is invented;
* module list -- unlink the CPython runtime DLLs from the three PEB Ldr
  lists. The DLLs stay mapped and ``GetModuleHandle`` keeps working;
  :func:`restore` puts the links back;
* thread names -- later ``threading.Thread`` instances get a neutral name.

Everything is best-effort: a failing step is logged and skipped. The layer is
controlled by the ``PEB Scrubbing And Module Unlinking`` Basic Option and is
**off by default**. It does not touch the game process, input or other
processes' memory, and it does not change task logic.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import threading
from pathlib import Path

from src import peb_stealth_native as native

logger = logging.getLogger(__name__)

OPTION_KEY = "PEB Scrubbing And Module Unlinking"
_BASIC_OPTIONS_FILE = "Basic Options.json"
_CONFIG_FOLDER_NAME = "AppRuntime"

_ENABLED_CACHE = None

# Substrings that identify this application inside PEB strings.
_APP_MARKERS = ("appruntime", "app-instance-", "app-lock-", "app-child-session")

_ENV_NAME_MARKERS = (
    "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONUSERBASE",
    "PYTHONEXECUTABLE", "VIRTUAL_ENV", "CONDA_", "PIP_INDEX_URL",
    "PIP_TARGET", "APP_CONFIG_DIR",
)
_ENV_PATH_LIKE = {"PATH", "PSMODULEPATH", "PATHEXT", "PYTHONPATH", "LIB", "INCLUDE"}

# CPython runtime DLLs unlinked from the PEB loader lists.
_MODULE_NAMES = ("python312.dll", "python3.dll")


# ---------------------------------------------------------------------------
# Option lookup (same resolution order as src.identity)
# ---------------------------------------------------------------------------
def _read_option() -> bool:
    """Read the Basic Option straight from the saved config file.

    Runs before the framework config exists, so the JSON is read directly.
    Missing file, missing key and malformed JSON all mean "off".
    """
    global _ENABLED_CACHE
    if _ENABLED_CACHE is not None:
        return _ENABLED_CACHE
    enabled = False
    try:
        custom = os.environ.get("APP_CONFIG_DIR")
        path = None
        if custom and custom.strip():
            path = Path(custom.strip()) / _BASIC_OPTIONS_FILE
        else:
            base = os.environ.get("APPDATA")
            if base:
                path = Path(base) / _CONFIG_FOLDER_NAME / "configs" / _BASIC_OPTIONS_FILE
        if path is not None and path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                enabled = bool(data.get(OPTION_KEY, False))
    except Exception:
        enabled = False
    _ENABLED_CACHE = enabled
    return enabled


def _reset_option_cache() -> None:
    """Drop the cached option value (tests only)."""
    global _ENABLED_CACHE
    _ENABLED_CACHE = None


def enabled() -> bool:
    return bool(_read_option())


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------
def _has_marker(text: str) -> bool:
    low = (text or "").lower()
    return any(marker in low for marker in _APP_MARKERS)


def _neutral_name(prefix: str) -> str:
    return f"{prefix}-{hashlib.sha1(os.urandom(16)).hexdigest()[:4]}"


def _neutral_command_line(executable: str) -> str:
    """Neutral loader-style command line that fits the existing buffer."""
    return f'"{executable}" "{_neutral_name("entry")}.py"'


def _filter_environment(entries, app_dir):
    """Return (kept_entries, dropped_count) after scrubbing the PEB block."""
    kept = []
    dropped = 0
    app_dir_low = (app_dir or "").lower()
    for offset, name, value in entries:
        upper = name.upper()
        if any(upper.startswith(marker) for marker in _ENV_NAME_MARKERS):
            dropped += 1
            continue
        if upper in _ENV_PATH_LIKE:
            parts = [p for p in (value or "").split(";") if p]
            kept_parts = [
                p for p in parts
                if not _has_marker(p)
                and not (app_dir_low and app_dir_low in p.lower())
            ]
            if len(kept_parts) != len(parts):
                value = ";".join(kept_parts)
                dropped += 1
        elif _has_marker(value) or (app_dir_low and app_dir_low in (value or "").lower()):
            dropped += 1
            continue
        kept.append((offset, name, value))
    return kept, dropped


# ---------------------------------------------------------------------------
# Steps (each returns a short status word for the log)
# ---------------------------------------------------------------------------
def _scrub_command_line() -> str:
    raw = native.command_line()
    if not raw:
        return "empty"
    if not _has_marker(raw):
        return "clean"
    replacement = _neutral_command_line(os.path.abspath(sys.executable))
    return "rewritten" if native.set_command_line(replacement) else "failed"


def _scrub_environment() -> str:
    if sys.platform != "win32":
        return "skipped"
    entries = native.environment_entries()
    if not entries:
        return "empty"
    kept, dropped = _filter_environment(entries, os.path.abspath(os.getcwd()))
    if dropped == 0:
        return "clean"
    return "rebuilt" if native.rebuild_environment(kept) else f"failed(dropped {dropped})"


def _report_cwd() -> str:
    raw = native.current_directory()
    if not raw:
        return "empty"
    return "marked" if _has_marker(raw) else "clean"


def _unlink_modules() -> str:
    unlinked = []
    for name in _MODULE_NAMES:
        try:
            if native.unlink_module(name):
                unlinked.append(name)
        except Exception:
            pass
    return ",".join(unlinked) if unlinked else "none"


def _scrub_thread_names() -> str:
    base_init = threading.Thread.__init__
    if getattr(base_init, "_peb_stealth_wrapped", False):
        return "already"
    prefix = _neutral_name("worker")

    def __init__(self, *args, **kwargs):
        base_init(self, *args, **kwargs)
        try:
            self.name = prefix + "-" + hashlib.sha1(
                str(self.name).encode("utf-8", "ignore")).hexdigest()[:3]
        except Exception:
            pass

    __init__._peb_stealth_wrapped = True
    threading.Thread.__init__ = __init__
    return "patched"


_STEPS = (
    ("cmdline", _scrub_command_line),
    ("env", _scrub_environment),
    ("cwd", _report_cwd),
    ("modules", _unlink_modules),
    ("threads", _scrub_thread_names),
)


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------
def apply() -> dict:
    """Apply the layer when the Basic Option is on; otherwise do nothing."""
    result = {"enabled": False, "steps": []}
    if not _read_option():
        return result
    result["enabled"] = True
    steps = []
    for label, step in _STEPS:
        try:
            steps.append(f"{label}:{step()}")
        except Exception as exc:
            logger.warning("peb_stealth step %s failed: %s", label, exc)
            steps.append(f"{label}:error")
    result["steps"] = steps
    logger.info("peb_stealth applied: %s", ", ".join(steps))
    return result


def restore() -> int:
    """Re-link the module lists that were unlinked; returns the count."""
    return native.restore()


def capabilities() -> dict:
    """Read-only probe of what this platform supports (for diagnostics)."""
    return native.capabilities()
