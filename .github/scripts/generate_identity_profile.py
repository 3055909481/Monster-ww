"""Generate a per-build runtime identity profile.

Run once per release workflow trigger, after the test suite and before the
slim release tree / PyInstaller bundle is assembled. The generated codename is
baked into the artifact as ``src/identity_profile.json``, so each build
presents a different window class, AUMID, log basename, thread-name prefix and
single-instance marker. The user config folder (``%APPDATA%/Monster-ww``) is
deliberately NOT part of the profile so existing user data survives updates.
"""

from __future__ import annotations

import json
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "src" / "identity_profile.json"

WORDS = (
    "Alder", "Amber", "Aster", "Basalt", "Beryl", "Birch", "Cedar", "Cinder",
    "Cobalt", "Coral", "Cypress", "Delta", "Dune", "Ember", "Fable", "Fjord",
    "Flint", "Grove", "Harbor", "Hazel", "Iris", "Jasper", "Juniper", "Kestrel",
    "Larch", "Linden", "Lumen", "Maple", "Marlow", "Mica", "Nimbus", "North",
    "Olive", "Onyx", "Opal", "Orchid", "Pebble", "Pine", "Quartz", "Quill",
    "Reed", "Rowan", "Sable", "Sage", "Slate", "Spruce", "Tundra", "Umber",
    "Vesper", "Willow", "Yarrow", "Zephyr",
)


def build_profile() -> dict:
    word = secrets.choice(WORDS)
    token = secrets.token_hex(3)
    title = f"{word}-{token}"
    slug = title.lower()
    return {
        "schema": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "run_id": os.environ.get("GITHUB_RUN_ID", ""),
        "commit": os.environ.get("GITHUB_SHA", ""),
        "version": os.environ.get("VERSION_TAG", ""),
        "app_slug": slug,
        "app_title": title,
        "log_basename": f"{title}-runtime",
        "overlay_window_class": f"{title}.Overlay",
        "notifier_app_user_model_id": f"{title}.Shell",
        "mutex_marker_prefix": f"{slug}-script-",
    }


def main() -> int:
    profile = build_profile()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(
        json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("Generated build identity profile:")
    for key in (
        "app_title",
        "log_basename",
        "overlay_window_class",
        "notifier_app_user_model_id",
        "mutex_marker_prefix",
    ):
        print(f"  {key}: {profile[key]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
