"""三星翡翠速刷 / 电表倒转 / 16 羁绊专精引擎的配置模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

# 视频 BV1pcsE6QEAn 提供的原版阵容码
VIDEO_16_TRAITS_CODE = (
    "##/wENiB+fpZqML6WVmoM/n52lgU+ZqZ5VX5+jnmJvnZWcdH+eqJ9Zj5mapnWfoZyoWK+ZlaZvv5qlnVTPnJ+lht+cpZ8AAAX//////wP////JAAAAAYEBgQIFhwEAJtUBAAA=##"
)
VIDEO_REMAINING_8_TRAITS_CODE = (
    "##/wENiB+blqRaJ6CbpFBXoJaiTzeWophmR5uWpHlnoJukanepoph1h6CboliWopiFrqmYdLWYW8SE1AAABf//////A////8kAAAAAAA==##"
)


@dataclass
class JadeFarmConfig:
    """运行配置；可在 data/jade_farm.yaml 覆盖。"""

    # 自动重开开关：条件未达成时放弃并结算重开；遇到未识别界面始终暂停不乱点
    auto_restart: bool = True
    fast_start: bool = True  # 拿到采购专员前跳过开局全局侦察（收集节点/读奇遇伙伴/认未知卡），拿到后自动补齐
    max_restarts: int = 999
    default_difficulty: str = "A6-1"  # 本策略运行默认难度（一律使用 A6-1）

    # 开局投资环境偏好：不锁死彩虹时代，接受光环采购/提前登场/千星及高经济环境
    require_preferred_portal: bool = False
    preferred_portals: tuple[str, ...] = (
        "光环采购",
        "提前登场",
        "千星商会概念股",
        "彩虹时代",
    )
    # 可接受的光环/千星/高经济环境（所有名称均来自官方 S2 knowledge.sqlite）
    acceptable_portals: tuple[str, ...] = (
        "光环采购",
        "提前登场",
        "千星商会概念股",
        "彩虹时代",
        "长线利好",
        "二手市场",
        "增发货币",
        "经济严重过热",
        "经济过热",
        "刷刷刷",
        "黄金时代",
        "银•金•彩",
        "头彩",
        "联席决策",
        "策略大师",
        "召唤概念股",
        "能量概念股",
        "人才下沉",
        "青梅牛马",
        "深井角斗场",
        "特权阶级",
        "蓝钻贵族",
        "红钻贵族",
        "人才引进",
        "英雄登场",
        "过剩经费",
    )

    # 投资策略目标（采购专员作为加速器，不再作为开局硬性重开门槛）
    accept_gold_specialist: bool = True  # 同时接受「采购专员•金」（每 7 刷触发）
    restart_on_first_strategy_miss: bool = False  # 1-3 未出采购专员不直接重开，先选最佳经济/光环卡
    restart_after_node_without_specialist: str = ""  # 关闭 2-2 兜底重开，以水鸟+社交光环为真实门槛

    # 开局禁用条件（仅在 auto_restart 开启时触发重开）
    banned_companions: tuple[str, ...] = ("绷带猫",)
    banned_affixes: tuple[str, ...] = ("成长的烦恼", "融资危机")

    # 过渡与主角光环
    transition_carry: str = "那刻夏"
    transition_target_level: int = 6  # 过渡期主动买经验达到的目标等级（稳血线并提高 5 费出现率）
    transition_hunt_start_node: str = "1-7"  # 过渡期付费刷商店找水鸟的最早节点，此前金币留给主角光环
    spotlight_target_gold: int = 60  # 1 位面进入主角光环时的目标金币，按剩余节点反推过渡期刷新保留金
    spotlight_gold_budget: int = 0  # 主角光环刷新金币上限（0=不额外限制，由金币与次数共同决定）
    max_spotlight_rerolls_plane1: int = 50  # 1 位面重投入凹社交达人/社交大师（光环采购下自动提升至 >=50）
    # 拿到好开局与水鸟后先用 G1 攻略打战力/经济，直到第二位面首领前才凹社交光环
    enable_g1_combat: bool = True
    social_spotlight_start_node: str = "2-9"
    max_spotlight_rerolls_plane2: int = 50
    restart_on_spotlight_miss: bool = True  # 主角光环缺水鸟或刷光预算未出社交光环时立刻重开
    max_spotlight_deploy_retries: int = 2  # 光环界面发现水鸟在备战席时，返回备战上场的最大次数

    # 主动搜牌与翡翠保护
    enable_active_search: bool = True  # 寻找水鸟（临近首领）与等首个 5 费时主动升级/刷新
    sell_board_clutter_for_jade: bool = True  # 商店出翡翠且备战席/金币不足时允许卖场上非核心角色

    # D 三星翡翠
    min_level_for_jade_roll: int = 6  # 视频演示 6 级即可靠双 buff 保底出翡翠；升 7 更稳
    prefer_level_before_roll: int = 6
    target_jade_stars: int = 3
    enable_bench_toggle_sync: bool = True  # 撤/放水鸟对齐 2 刷与 5/7 刷周期
    anchor_bench_index: int = 1  # 采购专员读取备战席最左侧（1 号位）
    min_gold_for_roll: int = 2  # 低于刷新费时停止刷新等待下回合

    # 后半程规划器（电表倒转 + 16 羁绊）
    enable_money_loop: bool = True
    enable_16_traits: bool = True
    target_max_pop: int = 13
    lineup_code_16: str = VIDEO_16_TRAITS_CODE
    lineup_code_extra_8: str = VIDEO_REMAINING_8_TRAITS_CODE

    # 经济与清理无用备战席角色
    auto_sell_for_interest: bool = True
    interest_gold_cap: int = 50  # 货币战争利息上限（50 金吃满 5 利息）

    # 熔断与安全保护
    max_screen_streak: int = 8
    max_unknown_steps: int = 3

    # 可选日志目录（空则使用 cwagent.paths.data_dir() / "jade_farm"；若填旧式 .log 文件路径则取同级同名目录）
    log_path: str = ""
    log_keep_days: int = 7  # 日志保留天数，超过该天数的 YYYY-MM-DD 目录和 summary 记录会自动清理
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "JadeFarmConfig":
        if not data:
            return cls()
        known: dict[str, Any] = {}
        extra: dict[str, Any] = {}
        tuple_fields = {
            "preferred_portals",
            "acceptable_portals",
            "banned_companions",
            "banned_affixes",
        }
        valid_fields = set(cls.__dataclass_fields__.keys()) - {"extra"}
        for k, v in data.items():
            if k not in valid_fields:
                extra[k] = v
                continue
            if k in tuple_fields and isinstance(v, (list, tuple)):
                known[k] = tuple(str(x) for x in v)
            else:
                known[k] = v
        if extra:
            known["extra"] = extra
        return cls(**known)


def default_config_path() -> Path | None:
    try:
        from .. import paths

        return paths.data_dir() / "jade_farm.yaml"
    except Exception:
        return None


def load_config(path: Path | None = None) -> JadeFarmConfig:
    target = path if path is not None else default_config_path()
    if target is None or not target.exists():
        return JadeFarmConfig()
    raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return JadeFarmConfig()
    return JadeFarmConfig.from_dict(raw)
