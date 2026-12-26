"""完美投影仪 + 阿哈电表倒转刷钱模式（内置于 cwagent）。"""

from __future__ import annotations

from .adapter import PROJECTOR_FARM_MODEL_NAMES, complete_projector_farm, is_projector_farm_model
from .config import ProjectorFarmConfig, load_config
from .engine import decide, get_machine, reset_machine
from .state_machine import ProjectorFarmStateMachine, ProjectorContext

__all__ = [
    "PROJECTOR_FARM_MODEL_NAMES",
    "ProjectorContext",
    "ProjectorFarmConfig",
    "ProjectorFarmStateMachine",
    "complete_projector_farm",
    "decide",
    "get_machine",
    "is_projector_farm_model",
    "load_config",
    "reset_machine",
]
