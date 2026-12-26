"""完美投影仪 + 阿哈电表倒转模式配置。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class ProjectorFarmConfig:
    """运行配置；可在 data/projector_farm.yaml 覆盖。

    默认从 3 星翡翠 + 阿哈的备战阶段接手：黑市买「完美投影仪」（9 金 3 个），
    拖到阿哈身上复制 1 星复制体并卖掉（5/7 费阿哈 = 5/7 金），循环到金币达到上限。
    """

    target_gold: int = 1000              # 刷到该金币后暂停（游戏金币上限一般 1000）
    projector_bundle_cost: int = 9       # 黑市「完美投影仪」一整包价格
    projectors_per_bundle: int = 3       # 一包给的投影仪数量
    max_screen_streak: int = 8           # 同屏同动作连续次数熔断
    max_drag_failures: int = 2           # 拖投影仪失败达到次数后暂停
    close_market_before_use: bool = True  # 黑市买完先关闭面板再使用投影仪
    # 黑市入口是「黑市主理人」羁绊右边的图标（没有可 OCR 的文字标号）；
    # 默认坐标按 1280x720 实机截图换算（中心约 (163,176)），可在 data/projector_farm.yaml 覆盖
    open_market_xy: tuple[float, float] | None = (0.127, 0.244)
    # 刷新成本/收益保护：每买一包投影仪为一个周期，周期内刷新累计花费达到该值时暂停
    # （留 1 金利润余量；阿哈 5 费时一包利润 6，7 费时 12；0 表示不限制）
    max_refresh_spend_per_cycle: int = 0
    log_path: str = ""
    log_keep_days: int = 7
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "ProjectorFarmConfig":
        if not data:
            return cls()
        known: dict[str, Any] = {}
        extra: dict[str, Any] = {}
        valid = set(cls.__dataclass_fields__.keys()) - {"extra"}
        for k, v in data.items():
            if k not in valid:
                extra[k] = v
                continue
            if k == "open_market_xy" and isinstance(v, (list, tuple)) and len(v) == 2:
                known[k] = (float(v[0]), float(v[1]))
            else:
                known[k] = v
        if extra:
            known["extra"] = extra
        return cls(**known)


def default_config_path() -> Path | None:
    try:
        from .. import paths

        return paths.data_dir() / "projector_farm.yaml"
    except Exception:
        return None


def load_config(path: Path | None = None) -> ProjectorFarmConfig:
    target = path if path is not None else default_config_path()
    if target is None or not target.exists():
        return ProjectorFarmConfig()
    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    except Exception:
        return ProjectorFarmConfig()
    if not isinstance(raw, dict):
        return ProjectorFarmConfig()
    return ProjectorFarmConfig.from_dict(raw)
