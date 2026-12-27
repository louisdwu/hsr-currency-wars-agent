"""cwagent.trait_quest — 羁绊链路任务专精模式（零 token 进程内状态机）。"""

from .adapter import TRAIT_QUEST_MODEL_NAMES, complete_trait_quest, is_trait_quest_model
from .catalog import (
    TRAIT_CATALOG,
    TraitSpec,
    get_trait_spec,
    is_member_of,
    trait_members,
)
from .config import DEFAULT_TARGETS, QuestTarget, TraitQuestConfig, load_config
from .engine import (
    all_quests_done,
    decide,
    decide_and_log,
    get_machine,
    get_status,
    mark_abandoned,
    record_run_result,
    reset_machine,
    wants_abandon,
)
from .progress import QuestProgressStore
from .state_machine import TraitQuestStateMachine

__all__ = [
    "DEFAULT_TARGETS",
    "TRAIT_CATALOG",
    "TRAIT_QUEST_MODEL_NAMES",
    "QuestProgressStore",
    "QuestTarget",
    "TraitQuestConfig",
    "TraitQuestStateMachine",
    "TraitSpec",
    "all_quests_done",
    "complete_trait_quest",
    "decide",
    "decide_and_log",
    "get_machine",
    "get_status",
    "get_trait_spec",
    "is_member_of",
    "is_trait_quest_model",
    "load_config",
    "mark_abandoned",
    "record_run_result",
    "reset_machine",
    "trait_members",
    "wants_abandon",
]
