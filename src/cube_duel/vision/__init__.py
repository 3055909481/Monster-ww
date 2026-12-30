# Copyright (c) 2026 Ryshcyn <https://github.com/Ryshcyn/cube-duel>
# Licensed under the MIT License; see LICENSE in this directory.
# app-runtime 定制增量保留原作者署名，详见 README.md 与 docs/plugins.md。

"""Vision recognition & UI actuation layer for AppRuntime Cube Duel."""
from .regions import BattleRegions
from .battle_recognizer import BattleRecognizer
from .actuator import UiActuator

__all__ = [
    "BattleRegions",
    "BattleRecognizer",
    "UiActuator",
]
