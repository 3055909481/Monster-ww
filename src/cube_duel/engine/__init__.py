# Copyright (c) 2026 Ryshcyn <https://github.com/Ryshcyn/cube-duel>
# Licensed under the MIT License; see LICENSE in this directory.
# app-runtime 定制增量保留原作者署名，详见 README.md 与 docs/plugins.md。

"""Core pure-logic engine for AppRuntime Cube Duel (FateDice)."""
from .models import (
    ActionType,
    BadgeDef,
    BattleDecision,
    BattlePhase,
    BattleState,
    ComboChoice,
    CoreBadgeArchetype,
    CoreBadgeDef,
    DiceDef,
    LoadoutPlan,
    RolledDie,
    WeatherModifiers,
)
from .weather_parser import parse_weather
from .rules_loader import RulesRepository
from .scoring import ScoringEngine
from .battle_solver import BattleSolver

__all__ = [
    "ActionType",
    "BadgeDef",
    "BattleDecision",
    "BattlePhase",
    "BattleState",
    "ComboChoice",
    "CoreBadgeArchetype",
    "CoreBadgeDef",
    "DiceDef",
    "LoadoutPlan",
    "RolledDie",
    "RulesRepository",
    "ScoringEngine",
    "BattleSolver",
]
