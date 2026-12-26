"""双 buff 刷新对轴追踪器（采购专员 5/7 刷 × 水鸟社交达人/大师 2 刷）。

原理（已与官方知识库核对）：
- 采购专员•彩：每 5 次刷新出 5 张同费卡（费用 = 备战席最左角色费用）。
- 采购专员•金：每 7 次刷新出 5 张同费卡。
- 知更鸟•晴歌 + 社交达人 / 社交大师：每 2 次刷新必出 1 个共享羁绊角色。
- 5 费中唯一与知更鸟•晴歌共享羁绊的角色是「翡翠」。

对轴收益：
- 不对齐时，自然重合周期为 lcm(5, 2) = 10（或 lcm(7, 2) = 14）。
- 在两计数器奇偶不一致时，将知更鸟•晴歌临时撤回备战席刷新 1 次再放回场上，
  之后每次采购专员触发都与社交光环同时触发：周期缩短为 5（或 7），期望金币成本减半！
"""

from __future__ import annotations

from dataclasses import dataclass
from math import lcm
from typing import Any, Literal

SyncAction = Literal["refresh_now", "bench_water_bird_and_refresh", "deploy_water_bird_and_refresh", "wait_anchor"]


@dataclass
class SyncAdvice:
    action: SyncAction
    reason: str
    rem_specialist: int
    rem_social: int
    will_guarantee_jade: bool


class RefreshSyncTracker:
    """追踪采购专员与水鸟社交光环的刷新周期并给出对齐建议。"""

    def __init__(self, specialist_period: int = 5, social_period: int = 2) -> None:
        if specialist_period <= 0 or social_period <= 0:
            raise ValueError("刷新周期必须为正整数")
        self.specialist_period = specialist_period
        self.social_period = social_period
        self.spec_count = 0   # 已刷新次数 mod specialist_period
        self.soc_count = 0    # 水鸟在场时已刷新次数 mod social_period
        self.total_refreshes = 0
        self.guaranteed_hits = 0
        self.toggles_done = 0

    @property
    def rem_specialist(self) -> int:
        return self.specialist_period - (self.spec_count % self.specialist_period)

    @property
    def rem_social(self) -> int:
        return self.social_period - (self.soc_count % self.social_period)

    @property
    def is_aligned(self) -> bool:
        """当前奇偶/余数是否能在下一次采购专员触发时同步命中社交光环。"""
        return (self.rem_specialist % self.social_period) == (self.rem_social % self.social_period)

    @property
    def next_hit_is_guaranteed(self) -> bool:
        return self.rem_specialist == 1 and self.rem_social == 1

    @property
    def natural_cycle(self) -> int:
        return lcm(self.specialist_period, self.social_period)

    def reset_counters(self) -> None:
        self.spec_count = 0
        self.soc_count = 0

    def record_refresh(
        self,
        *,
        water_bird_on_board: bool,
        has_five_cost_anchor: bool,
    ) -> dict[str, bool]:
        """记录一次实际发生的商店刷新，返回本次触发情况。"""
        self.total_refreshes += 1
        self.spec_count = (self.spec_count + 1) % self.specialist_period
        spec_fired = self.spec_count == 0

        soc_fired = False
        if water_bird_on_board:
            self.soc_count = (self.soc_count + 1) % self.social_period
            soc_fired = self.soc_count == 0

        guaranteed = spec_fired and soc_fired and has_five_cost_anchor
        if guaranteed:
            self.guaranteed_hits += 1
        return {
            "specialist_fired": spec_fired,
            "social_fired": soc_fired,
            "guaranteed_jade": guaranteed,
        }

    def record_toggle(self) -> None:
        self.toggles_done += 1

    def advise(
        self,
        *,
        water_bird_on_board: bool,
        has_five_cost_anchor: bool,
        allow_toggle: bool = True,
        can_bench_water_bird: bool = True,
        can_deploy_water_bird: bool = True,
    ) -> SyncAdvice:
        """给出下一步操作建议。"""
        if not has_five_cost_anchor:
            return SyncAdvice(
                action="wait_anchor",
                reason="备战席最左侧还没有 5 费锚点角色，暂停对轴刷新",
                rem_specialist=self.rem_specialist,
                rem_social=self.rem_social,
                will_guarantee_jade=False,
            )

        rem_sp = self.rem_specialist
        rem_so = self.rem_social

        if self.is_aligned:
            if not water_bird_on_board and can_deploy_water_bird:
                return SyncAdvice(
                    action="deploy_water_bird_and_refresh",
                    reason=f"周期已对齐（距采购 {rem_sp} 刷 / 距社交 {rem_so} 刷），将知更鸟•晴歌放回场上吃双 buff",
                    rem_specialist=rem_sp,
                    rem_social=rem_so,
                    will_guarantee_jade=(rem_sp == 1 and rem_so == 1),
                )
            will_hit = water_bird_on_board and rem_sp == 1 and rem_so == 1
            return SyncAdvice(
                action="refresh_now",
                reason=(
                    "本次同步触发采购专员 + 社交光环，必出翡翠！"
                    if will_hit
                    else f"正常刷新推进周期（距采购 {rem_sp} 刷 / 距社交 {rem_so} 刷）"
                ),
                rem_specialist=rem_sp,
                rem_social=rem_so,
                will_guarantee_jade=will_hit,
            )

        # 未对齐：若允许切换且水鸟在场且有空备战格，撤下水鸟刷 1 次即可对齐
        if allow_toggle and rem_sp > 1:
            if water_bird_on_board and can_bench_water_bird:
                return SyncAdvice(
                    action="bench_water_bird_and_refresh",
                    reason=(
                        f"周期未对齐（距采购 {rem_sp} 刷 / 距社交 {rem_so} 刷），"
                        "先将知更鸟•晴歌撤下刷新 1 次，对齐后周期减半"
                    ),
                    rem_specialist=rem_sp,
                    rem_social=rem_so,
                    will_guarantee_jade=False,
                )
            if not water_bird_on_board:
                return SyncAdvice(
                    action="refresh_now",
                    reason=(
                        f"知更鸟•晴歌已在备战席，刷新 1 次对齐周期"
                        f"（距采购 {rem_sp} 刷 → {rem_sp - 1} 刷 / 距社交 {rem_so} 刷）"
                    ),
                    rem_specialist=rem_sp,
                    rem_social=rem_so,
                    will_guarantee_jade=False,
                )

        # 无法切换时退化为自然重合
        if not water_bird_on_board and can_deploy_water_bird:
            return SyncAdvice(
                action="deploy_water_bird_and_refresh",
                reason="将知更鸟•晴歌放回场上，等待自然周期重合",
                rem_specialist=rem_sp,
                rem_social=rem_so,
                will_guarantee_jade=False,
            )
        return SyncAdvice(
            action="refresh_now",
            reason=f"无法撤下知更鸟•晴歌对齐，按自然周期刷新（距采购 {rem_sp} / 距社交 {rem_so}）",
            rem_specialist=rem_sp,
            rem_social=rem_so,
            will_guarantee_jade=False,
        )

    def snapshot(self) -> dict[str, Any]:
        return {
            "specialist_period": self.specialist_period,
            "social_period": self.social_period,
            "spec_count": self.spec_count,
            "soc_count": self.soc_count,
            "rem_specialist": self.rem_specialist,
            "rem_social": self.rem_social,
            "aligned": self.is_aligned,
            "total_refreshes": self.total_refreshes,
            "guaranteed_hits": self.guaranteed_hits,
            "toggles_done": self.toggles_done,
        }

