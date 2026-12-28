"""羁绊链路任务配置模型；可在 data/trait_quest.yaml 覆盖。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class QuestTarget:
    """单个羁绊链路目标。"""

    trait: str
    count: int
    min_rank: str = "A6"  # 投资大师及以上职级（A6~A8）；留空表示不限职级
    enabled: bool = True

    @property
    def key(self) -> str:
        return f"{self.trait}:{self.count}"


# 默认任务列表：按维护者 4 张截图中的未完成羁绊链路任务（并保留投资大师及以上职级要求）。
# 说明：
# - 「持续伤害」官方档位为 3 / 5 / 7 / 9，截图中的未完成项为「投资大师及以上职级 激活7持续伤害」，故设 7。
# - 「欢愉」截图中有「激活6欢愉」未完成，但用户本次列表未点名，先置 enabled=False 方便按需开启。
DEFAULT_TARGETS: tuple[QuestTarget, ...] = (
    QuestTarget(trait="少女乐队", count=4),
    QuestTarget(trait="小小巨人", count=5),
    QuestTarget(trait="治疗", count=6),
    QuestTarget(trait="群攻", count=6),
    QuestTarget(trait="连击", count=6),
    QuestTarget(trait="仙舟舰队", count=6),
    QuestTarget(trait="星间旅人", count=6),
    QuestTarget(trait="幻月游戏", count=7),
    QuestTarget(trait="持续伤害", count=7),
    QuestTarget(trait="欢愉", count=6, enabled=False),
)


@dataclass
class TraitQuestConfig:
    """运行配置；可在 data/trait_quest.yaml 覆盖。"""

    targets: tuple[QuestTarget, ...] = DEFAULT_TARGETS
    default_difficulty: str = "A6-1"  # 支持「A6-1」或「最高职级」
    lock_target: str = ""  # 非空时只做该羁绊（例如 "治疗"），否则自动从全部未完成任务中择优锁定
    auto_restart: bool = True  # 禁用条件/配置放弃时自动放弃结算重开；正常通关/失败由 rounds_loop 自动开下一局
    stop_when_all_done: bool = True  # 所有启用的目标都达成通关后自动停止连打
    max_restarts: int = 999

    # 动态换目标：1 位面拿到更高优先级未完成任务的星徽/概念股/专属策略时允许切换
    allow_dynamic_switch_plane1: bool = True

    # 开局禁用条件（仅在 auto_restart 开启时生效；可通过 data/trait_quest.yaml 覆盖）
    banned_companions: tuple[str, ...] = ("绷带猫",)
    banned_affixes: tuple[str, ...] = (
        "融资危机",
        "成长的烦恼",
        "永久创伤",
        "变宝为废",
        "供不应求",
        "开局不利",
        "吸星魔王",
    )

    # 经济与升级曲线（为了稳定找到 4/5 费成员并凑够 6~7 人口通关 A6-1）
    interest_gold_cap: int = 50
    min_level_to_roll_low: int = 5
    min_level_to_roll_mid: int = 7
    min_level_to_roll_high: int = 8  # 目标含 5 费或需求 >= 7 人时积极拉 8 级
    max_target_level: int = 9
    low_hp_panic: int = 35  # 血量低于此值时放宽利息线，主动花钱升人口/搜牌保命
    allow_sell_filler_for_target: bool = True  # 缺金币/空位买目标成员时允许卖非目标卡

    # 熔断与安全保护
    max_screen_streak: int = 8
    max_unknown_steps: int = 3
    log_path: str = ""
    state_path: str = ""
    log_keep_days: int = 7
    extra: dict[str, Any] = field(default_factory=dict)

    def active_targets(self) -> list[QuestTarget]:
        items = [t for t in self.targets if t.enabled]
        if self.lock_target:
            locked = [t for t in items if t.trait == self.lock_target.strip()]
            if locked:
                return locked
            return [QuestTarget(trait=self.lock_target.strip(), count=6)]
        return items

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "TraitQuestConfig":
        if not data:
            return cls()
        known: dict[str, Any] = {}
        extra: dict[str, Any] = {}
        valid = set(cls.__dataclass_fields__.keys()) - {"extra"}
        for k, v in data.items():
            if k not in valid:
                extra[k] = v
                continue
            if k == "targets" and isinstance(v, list):
                parsed: list[QuestTarget] = []
                for item in v:
                    if isinstance(item, dict) and item.get("trait"):
                        parsed.append(
                            QuestTarget(
                                trait=str(item["trait"]).strip(),
                                count=int(item.get("count", 6)),
                                min_rank=str(item.get("min_rank", "A6")).strip(),
                                enabled=bool(item.get("enabled", True)),
                            )
                        )
                    elif isinstance(item, str) and ":" in item:
                        name, cnt = item.split(":", 1)
                        parsed.append(QuestTarget(trait=name.strip(), count=int(cnt.strip())))
                if parsed:
                    known["targets"] = tuple(parsed)
            elif k in ("banned_companions", "banned_affixes") and isinstance(v, (list, tuple)):
                known[k] = tuple(str(x) for x in v)
            else:
                known[k] = v
        if extra:
            known["extra"] = extra
        return cls(**known)


def default_config_path() -> Path | None:
    try:
        from .. import paths

        return paths.data_dir() / "trait_quest.yaml"
    except Exception:
        return None


def load_config(path: Path | None = None) -> TraitQuestConfig:
    target = path if path is not None else default_config_path()
    if target is None or not target.exists():
        return TraitQuestConfig()
    raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return TraitQuestConfig()
    return TraitQuestConfig.from_dict(raw)
