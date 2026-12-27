"""cwagent 消息上下文解析器：将截图识别文字与增量消息转为结构化 GameView。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .knowledge import is_specialist_augment, is_social_spotlight, norm_name

_ZONE_MAP = {"前台": "front", "后台": "back", "备战席": "bench"}


@dataclass
class UnitSlot:
    zone: str
    index: int
    name: str = ""
    stars: int = 0
    cost: int | None = None
    position: str = ""
    empty: bool = True
    is_item: bool = False
    fixed: bool = False
    x: float | None = None
    y: float | None = None


@dataclass
class ShopSlot:
    slot: int
    name: str = ""
    cost: int | None = None
    stars: int = 1
    empty: bool = True
    is_equip: bool = False
    is_item: bool = False
    raw: str = ""


@dataclass
class EquipSlot:
    index: int
    name: str
    category: str = ""
    x: float | None = None
    y: float | None = None


@dataclass
class ItemSlot:
    index: int
    name: str
    count: int = 1
    x: float | None = None
    y: float | None = None


@dataclass
class ChoiceCard:
    title: str
    desc: str = ""
    mark: int | None = None
    x: float | None = None
    y: float | None = None
    raw: str = ""


@dataclass
class GameView:
    screen: str = ""
    node: str = ""
    plane: int = 1
    hp: int | None = None
    gold: int | None = None
    level: int | None = None
    exp_cur: int | None = None
    exp_need: int | None = None
    pop_cur: int | None = None
    pop_cap: int | None = None
    refresh_cost: int = 2
    free_refreshes: int = 0
    portal_refresh_left: int = 0
    confirm_grey: bool = False
    front: list[UnitSlot] = field(default_factory=list)
    back: list[UnitSlot] = field(default_factory=list)
    bench: list[UnitSlot] = field(default_factory=list)
    shop: list[ShopSlot] = field(default_factory=list)
    equipment: list[EquipSlot] = field(default_factory=list)
    items: list[ItemSlot] = field(default_factory=list)
    marks: dict[int, str] = field(default_factory=dict)
    choices: list[ChoiceCard] = field(default_factory=list)
    portal: str = ""
    augments: list[str] = field(default_factory=list)
    spotlights: list[tuple[str, str]] = field(default_factory=list)  # (owner, spotlight_name)
    companions: list[str] = field(default_factory=list)
    affixes: list[str] = field(default_factory=list)
    raw_text: str = ""
    last_tool_text: str = ""
    tool_history: list[str] = field(default_factory=list)
    spotlight_reselect_left: int = 0
    spotlight_refresh_left: int | None = None
    spotlight_refresh_cost: int | None = None
    strategy_refreshes_left: list[int] = field(default_factory=list)
    strategy_refresh_marks: list[int] = field(default_factory=list)

    def all_units(self) -> list[UnitSlot]:
        return [u for u in (*self.front, *self.back, *self.bench) if not u.empty and not u.is_item and u.name]

    def board_units(self) -> list[UnitSlot]:
        return [u for u in (*self.front, *self.back) if not u.empty and u.name]

    def bench_units(self) -> list[UnitSlot]:
        return [u for u in self.bench if not u.empty and not u.is_item and u.name]

    def find_units(self, predicate) -> list[UnitSlot]:
        return [u for u in self.all_units() if predicate(u)]

    def empty_slots(self, zone: str) -> list[UnitSlot]:
        arr = getattr(self, zone)
        return [u for u in arr if u.empty]

    def has_specialist(self, *, allow_gold: bool = False) -> tuple[bool, int]:
        for a in self.augments:
            ok, period = is_specialist_augment(a, allow_gold=allow_gold)
            if ok:
                return True, period
        return False, 0

    def has_social_on_water_bird(self) -> bool:
        for owner, sp in self.spotlights:
            if "知更鸟" in owner and "晴歌" in owner and is_social_spotlight(sp):
                return True
        return False

    def max_stars_of(self, predicate) -> int:
        stars = [u.stars for u in self.all_units() if predicate(u)]
        return max(stars) if stars else 0

    def count_copies_equiv(self, predicate) -> int:
        """按 1 星卡等价数统计（1星=1, 2星=3, 3星=9）。"""
        total = 0
        for u in self.all_units():
            if predicate(u):
                total += 9 if u.stars >= 3 else (3 if u.stars == 2 else 1)
        return total

    def mark_of(self, pattern: str) -> int | None:
        rx = re.compile(pattern)
        for idx, text in self.marks.items():
            if rx.search(text):
                return idx
        return None


def _extract_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
        return "\n".join(parts)
    return ""


def _parse_zone_line(zone: str, line: str) -> list[UnitSlot]:
    out: list[UnitSlot] = []
    # 例：1号 知更鸟•晴歌 2星(2费、前后台) (0.410,0.451);2号(空) (0.470,0.451)
    for chunk in line.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        m_idx = re.match(r"(\d+)\s*号\s*(.*)", chunk)
        if not m_idx:
            continue
        idx = int(m_idx.group(1))
        rest = m_idx.group(2).strip()
        m_xy = re.search(r"\((0?\.\d+)\s*,\s*(0?\.\d+)\)", rest)
        x = float(m_xy.group(1)) if m_xy else None
        y = float(m_xy.group(2)) if m_xy else None
        if m_xy:
            rest = (rest[:m_xy.start()] + rest[m_xy.end():]).strip()
        if not rest or rest.startswith("(空)") or rest == "空":
            out.append(UnitSlot(zone=zone, index=idx, empty=True, x=x, y=y))
            continue
        if "开启" in rest or "武装箱" in rest or "聘用书" in rest or "秘典" in rest:
            name = re.sub(r"[()（）].*$", "", rest).strip()
            out.append(UnitSlot(zone=zone, index=idx, name=name, empty=False, is_item=True, x=x, y=y))
            continue
        is_fixed = "奇遇占位" in rest or "不能拖动" in rest or "固定" in rest
        m_stars = re.search(r"(\d)\s*星", rest)
        stars = int(m_stars.group(1)) if m_stars else 1
        m_cost = re.search(r"(\d)\s*费", rest)
        cost = int(m_cost.group(1)) if m_cost else None
        m_pos = re.search(r"(前后台|前台|后台)", rest)
        pos = m_pos.group(1) if m_pos else ""
        # 角色名：截到星级、方括号或左括号前
        name = re.split(r"\s+\d\s*星|\s*\[|\s*[（(]", rest, maxsplit=1)[0].strip()
        if name in ("认不出", "未知", ""):
            out.append(UnitSlot(zone=zone, index=idx, name=name, stars=stars, cost=cost, empty=False, fixed=is_fixed, x=x, y=y))
        else:
            out.append(
                UnitSlot(
                    zone=zone,
                    index=idx,
                    name=name,
                    stars=stars,
                    cost=cost,
                    position=pos,
                    empty=False,
                    fixed=is_fixed,
                    x=x,
                    y=y,
                )
            )
    return out


def _parse_shop_line(line: str) -> tuple[int, int, list[ShopSlot]]:
    refresh_cost = 2
    free_refreshes = 0
    m_rc = re.search(r"刷新\s*(\d+)\s*金币", line)
    if m_rc:
        refresh_cost = int(m_rc.group(1))
    m_fr = re.search(r"免费(?:刷新)?\s*(\d+)\s*次", line)
    if m_fr:
        free_refreshes = int(m_fr.group(1))
    colon = line.find(":")
    if colon < 0:
        colon = line.find("：")
    body = line[colon + 1:] if colon >= 0 else line
    slots: list[ShopSlot] = []
    for chunk in body.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        m_idx = re.match(r"(\d+)\s*号\s*(.*)", chunk)
        if not m_idx:
            continue
        s_idx = int(m_idx.group(1))
        rest = m_idx.group(2).strip()
        if not rest or rest.startswith("(空)") or rest == "空" or "已购买" in rest or "售罄" in rest:
            slots.append(ShopSlot(slot=s_idx, empty=True, raw=chunk))
            continue
        m_cost = re.search(r"(\d+)\s*(?:金币|费)", rest)
        cost = int(m_cost.group(1)) if m_cost else None
        m_stars = re.search(r"(\d)\s*星", rest)
        stars = int(m_stars.group(1)) if m_stars else 1
        is_equip = "装备" in rest or "星徽" in rest or "宝钻" in rest
        is_item = "道具" in rest or "投影仪" in rest or "武装箱" in rest or "秘典" in rest
        name = re.split(r"\s*\[试用\]|\s*\[|\s*[（(]|\s+\d+\s*(?:金币|费|星)", rest, maxsplit=1)[0].strip()
        slots.append(
            ShopSlot(
                slot=s_idx,
                name=name,
                cost=cost,
                stars=stars,
                empty=False,
                is_equip=is_equip,
                is_item=is_item,
                raw=chunk,
            )
        )
    if not slots and "号" not in body:
        return refresh_cost, free_refreshes, []
    return refresh_cost, free_refreshes, slots


def _parse_equipment_line(line: str) -> list[EquipSlot]:
    out: list[EquipSlot] = []
    colon = line.find(":")
    if colon < 0:
        colon = line.find("：")
    body = line[colon + 1:] if colon >= 0 else line
    for chunk in body.split(";"):
        chunk = chunk.strip()
        m = re.match(r"(\d+)\s*号\s*(.+)", chunk)
        if not m:
            continue
        idx = int(m.group(1))
        rest = m.group(2).strip()
        m_xy = re.search(r"\((0?\.\d+)\s*,\s*(0?\.\d+)\)", rest)
        x = float(m_xy.group(1)) if m_xy else None
        y = float(m_xy.group(2)) if m_xy else None
        if m_xy:
            rest = (rest[:m_xy.start()] + rest[m_xy.end():]).strip()
        parens = re.findall(r"\(([^()]*)\)", rest)
        category = parens[-1].strip() if parens else ""
        name = re.split(r"[（(]", rest, maxsplit=1)[0].strip()
        out.append(EquipSlot(index=idx, name=name, category=category, x=x, y=y))
    return out


def _parse_items_line(line: str) -> list[ItemSlot]:
    out: list[ItemSlot] = []
    colon = max(line.find(":"), line.find("："))
    body = line[colon + 1:] if colon >= 0 else line
    # 真实提示词格式（vision.items.describe）：
    #   道具栏(...):精密拆装扳手(0.961,0.152)、冶金炉×1(0.921,0.152)
    # 兼容旧/测试格式：
    #   道具栏:1号 完美投影仪×2;2号 冶金炉×1
    chunks: list[tuple[int | None, str]] = []
    for chunk in body.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        m = re.match(r"(\d+)\s*号\s*(.+)", chunk)
        if m:
            chunks.append((int(m.group(1)), m.group(2).strip()))
    if chunks:
        passes = chunks
    else:
        passes = []
        for i, chunk in enumerate(body.split("、"), 1):
            chunk = chunk.strip()
            if chunk:
                passes.append((i, chunk))
    for idx, rest in passes:
        m_xy = re.search(r"\((0?\.\d+)\s*,\s*(0?\.\d+)\)", rest)
        x = float(m_xy.group(1)) if m_xy else None
        y = float(m_xy.group(2)) if m_xy else None
        if m_xy:
            rest = (rest[:m_xy.start()] + rest[m_xy.end():]).strip()
        m_cnt = re.search(r"[×x]\s*(\d+)", rest)
        cnt = int(m_cnt.group(1)) if m_cnt else 1
        name = re.split(r"[（(×x]", rest, maxsplit=1)[0].strip()
        if name:
            out.append(ItemSlot(index=idx, name=name, count=cnt, x=x, y=y))
    return out


def _parse_marks(section_text: str) -> dict[int, str]:
    marks: dict[int, str] = {}
    for line in section_text.splitlines():
        for part in line.split(";"):
            m_range = re.match(r"\s*(\d+)\s*~\s*(\d+)\s*=\s*(.+?)\s*$", part)
            if m_range:
                start, end = int(m_range.group(1)), int(m_range.group(2))
                if end < start or (end - start) > 20:
                    continue
                label = m_range.group(3).strip()
                m_rhs = re.match(r"^(.*?)(\d+)\s*~\s*(\d+)$", label)
                if m_rhs:
                    prefix = m_rhs.group(1)
                    v_start, v_end = int(m_rhs.group(2)), int(m_rhs.group(3))
                    if (v_end - v_start) == (end - start):
                        for offset in range(end - start + 1):
                            marks[start + offset] = f"{prefix}{v_start + offset}"
                else:
                    for idx in range(start, end + 1):
                        marks[idx] = label
                continue
            m = re.match(r"\s*(\d+)\s*=\s*(.+?)\s*$", part)
            if m:
                marks[int(m.group(1))] = m.group(2).strip()
    return marks


def _parse_known_facts(text: str, view: GameView) -> None:
    """从「整局已知事实 / 规则修正 / 当前状态」提取环境、策略、光环、奇遇、词条。"""
    for line in text.splitlines():
        s = line.strip().lstrip("-•* ").strip()
        if not s:
            continue
        m_p = re.match(r"投资环境(?:\s*[:：]\s*|\s+)([^（(\n,;，；:：]+)", s)
        if m_p:
            view.portal = m_p.group(1).strip()
            continue
        if s.startswith(("投资策略:", "投资策略：", "已拿投资策略:", "已拿投资策略：")):
            _, body = re.split(r"[:：]", s, maxsplit=1)
            for item in re.split(r"[、,，;；]", body):
                item = item.strip()
                if item and item not in view.augments:
                    view.augments.append(item)
            continue
        m_aug = re.match(r"投资策略\s+([^（(\n,;，；:：]+)", s)
        if m_aug:
            aug_name = m_aug.group(1).strip()
            if aug_name and aug_name not in view.augments:
                view.augments.append(aug_name)
            continue
        m_comp = re.match(r"(?:本局)?奇遇伙伴(?:\([^)]*\)|（[^）]*）)?(?:\s*[:：]\s*|\s+)(.+)", s)
        if m_comp:
            body = re.sub(r"[（(].*$", "", m_comp.group(1)).strip()
            for item in re.split(r"[、,，;；]", body):
                item = item.strip()
                if item and item not in view.companions:
                    view.companions.append(item)
            continue
        m_aff = re.match(r"(?:位面\s*\d+\s*的)?(?:怪物词条|敌人词条)(?:\s*[:：]\s*|\s+)(.+)", s)
        if m_aff:
            body = m_aff.group(1).strip()
            for item in re.split(r"[、,，;；]", body):
                item = item.strip()
                if item and item not in view.affixes:
                    view.affixes.append(item)
            continue
        # 兼容两种格式：
        # 1) cwagent 实际输出：主角光环 社交达人 → 知更鸟•晴歌(1-9 选择):...
        # 2) 旧/简写格式：主角光环: 知更鸟•晴歌 → 社交达人
        m_sp = re.search(r"主角光环(?:\s*[:：]\s*|\s+)([^（(→\n]+?)\s*[→\-—]\s*([^（(;\n,，:：]+)", s)
        if m_sp:
            left = m_sp.group(1).strip()
            right = m_sp.group(2).strip()
            # 统一存为 (owner, spotlight_name)
            if is_social_spotlight(left) or ("•" in right or "知更鸟" in right or "那刻夏" in right or "翡翠" in right):
                pair = (right, left)
            else:
                pair = (left, right)
            if pair not in view.spotlights:
                view.spotlights.append(pair)
        m_rs = re.search(r"重选(?:次数)?\s*[:：]?\s*(\d+)", s)
        if m_rs and "主角" in s:
            view.spotlight_reselect_left = int(m_rs.group(1))
        # 直接识别正文提到的采购专员 / 社交光环（避免不同格式漏掉）
        if "采购专员" in s and not any("采购专员" in a for a in view.augments):
            if "投资策略" in s or "已选" in s or "已拿" in s or "规则修正" in s:
                view.augments.append(s)


_CHOICE_SKIP_RE = re.compile(
    r"^(确认|确认选择|确认更换|取消|返回|跳过|刷新|关闭|查看详情|详情|图例|投资环境|投资策略|攻略|角色|剩余次数|选择|请选择|遭遇节点|遭遇其[一二三四五六\d]|奖励预览|难度|选择一个角色|特殊羁绊|适配角色|尚未选择|角色详情|光环界面|主角空位|后续刷新费用|敌人难度|(?:速度|前排|后排|全能|控制|生存|前台|后台)(?:辅助|输出|核心|专家)$|装备$|持有$)"
)
_NOISE_LABEL_RE = re.compile(r"^[\s\-·•.,，。!?！？:;：；()（）×xX]+$")
_DIFFICULTY_LABEL_RE = re.compile(r"^[\s\-·•—]*难度[\s\-·•—]*$")
_SENTENCE_END_RE = re.compile(r"[。，、；;,.!?！？]$")
_REFRESH_COUNT_RE = re.compile(r"^刷新次数\s*[:：]?\s*\d+$")
_PURE_DIGIT_RE = re.compile(r"^\d+$")
_NOISE_SUBSTR_RE = re.compile(r"刷新还剩|后续刷新费用|敌人难度|\d+%")


def _is_valid_choice_label(label: str) -> bool:
    clean = label.strip()
    if not clean:
        return False
    if (
        _CHOICE_SKIP_RE.search(clean)
        or _NOISE_LABEL_RE.match(clean)
        or _DIFFICULTY_LABEL_RE.match(clean)
        or _REFRESH_COUNT_RE.match(clean)
        or _PURE_DIGIT_RE.match(clean)
        or _NOISE_SUBSTR_RE.search(clean)
    ):
        return False
    if len(clean) <= 1:
        return False
    if _SENTENCE_END_RE.search(clean):
        return False
    return True


def _extract_entry_descs(text: str, prefix: str) -> list[tuple[str, str]]:
    """从「条目说明 / 新出现的条目」提取 `- [投资环境] 名称:描述` 之类的官方描述。"""
    out: list[tuple[str, str]] = []
    pat = re.compile(rf"^\s*[-•*]\s*\[{re.escape(prefix)}\]\s*([^:：(\n]+)[:：]\s*(.*)$")
    for line in text.splitlines():
        m = pat.match(line)
        if m:
            out.append((m.group(1).strip(), m.group(2).strip()))
    return out


def _parse_supply_choices(latest_text: str, full_text: str, view: GameView) -> None:
    """解析补给阶段 `## 补给包` 组列表（兼容同回合后续轮次保留标题但省略重复组行的情况）。"""
    pat = re.compile(
        r"^\s*[-•*]\s*(\d+)\s*组\s*([^+(（\n\[]+?)"
        r"(?:\(([^()]*)\))?(?:\[试用\])?\s*\+\s*(.+?)"
        r"(?:\s*\((0?\.\d+)\s*,\s*(0?\.\d+)\))?\s*$"
    )

    def _extract_from(block: str) -> list[ChoiceCard]:
        found: list[ChoiceCard] = []
        body = block.split("\n## ", 1)[0]
        for line in body.splitlines():
            m = pat.match(line)
            if not m:
                continue
            role = m.group(2).strip()
            if not role or role == "角色没认出":
                continue
            traits = (m.group(3) or "").strip()
            equip = (m.group(4) or "").strip()
            x = float(m.group(5)) if m.group(5) else None
            y = float(m.group(6)) if m.group(6) else None
            mark = None
            for idx, label in view.marks.items():
                if norm_name(label) == norm_name(role):
                    mark = idx
                    break
            desc_parts = [p for p in (traits, equip) if p and p != "装备没认出"]
            found.append(
                ChoiceCard(
                    title=role,
                    desc=" + ".join(desc_parts),
                    mark=mark,
                    x=x,
                    y=y,
                    raw=line.strip(),
                )
            )
        return found

    if "## 补给包" in latest_text:
        cards = _extract_from(latest_text[latest_text.rfind("## 补给包"):])
        if cards:
            view.choices.extend(cards)
            return

    # 后续轮次仅保留 `## 补给包` 标题、省略了组行时，从 full_text 由后往前找最近一个非空补给包段落
    if "## 补给包" in full_text:
        parts = full_text.split("## 补给包")
        for chunk in reversed(parts[1:]):
            cards = _extract_from("## 补给包" + chunk)
            if cards:
                view.choices.extend(cards)
                return


def _parse_choices(latest_text: str, full_text: str, view: GameView) -> None:
    """从选择类界面解析选项卡片（如环境/策略三选一、补给包、光环卡）。"""
    if view.screen == "supply":
        _parse_supply_choices(latest_text, full_text, view)
        return
    if view.screen not in ("strategy_choice", "environment_choice", "encounter_choice", "spotlight_choice"):
        return

    # 1) 合并 full_text 与 latest_text 的条目说明，避免增量刷新只给 1 条「新出现的条目」时丢掉未变的卡片
    entry_tag = {
        "environment_choice": "投资环境",
        "strategy_choice": "投资策略",
        "spotlight_choice": "主角光环",
    }.get(view.screen, "")
    if entry_tag:
        full_entries = _extract_entry_descs(full_text, entry_tag)
        latest_entries = _extract_entry_descs(latest_text, entry_tag)
        desc_map: dict[str, str] = {}
        for title, desc in full_entries:
            desc_map[norm_name(title)] = desc
        for title, desc in latest_entries:
            desc_map[norm_name(title)] = desc
        if desc_map:
            if view.marks:
                matched: list[ChoiceCard] = []
                for idx, label in sorted(view.marks.items()):
                    clean = label.strip()
                    if not _is_valid_choice_label(clean):
                        continue
                    key = norm_name(clean)
                    if key in desc_map:
                        desc = desc_map[key]
                        matched.append(ChoiceCard(title=clean, desc=desc, mark=idx, raw=f"{clean}: {desc}"))
                if matched:
                    view.choices.extend(matched)
                    return
            fallback_entries = latest_entries or full_entries
            for title, desc in fallback_entries:
                mark = None
                for idx, label in view.marks.items():
                    if norm_name(label) == norm_name(title):
                        mark = idx
                        break
                view.choices.append(ChoiceCard(title=title, desc=desc, mark=mark, raw=f"{title}: {desc}"))
            return

    # 2) 解析 "- 1. 名称: 描述" 或 "选项1: 名称"
    for line in latest_text.splitlines():
        s = line.strip()
        m_opt = re.match(r"^(?:[-•*]\s*)?(?:选项\s*)?(\d+)[.、:：)]\s*([^:：(\n]+)(?:[:：]\s*(.*))?$", s)
        if m_opt:
            title = m_opt.group(2).strip()
            desc = (m_opt.group(3) or "").strip()
            if _CHOICE_SKIP_RE.search(title):
                continue
            view.choices.append(ChoiceCard(title=title, desc=desc, raw=s))

    # 3) 兜底：从 marks 中过滤出卡片标题（排除按钮/图例/碎片字/遭遇 UI 标签）
    if not view.choices and view.marks:
        for idx, label in sorted(view.marks.items()):
            clean = label.strip()
            if not _is_valid_choice_label(clean):
                continue
            view.choices.append(ChoiceCard(title=clean, mark=idx, raw=clean))


def _slice_screen_block(chunk: str) -> str:
    cut = -1
    for header in ("## 当前界面", "## 现在的界面"):
        pos = chunk.rfind(header)
        if pos > cut:
            cut = pos
    return chunk[cut:] if cut >= 0 else chunk


def _chunk_screen(chunk: str) -> str:
    m = re.search(r"程序判断的界面类型\s*[:：]\s*([a-zA-Z0-9_]+)", chunk)
    return m.group(1).strip() if m else ""


_SHOP_HEADER_RE = re.compile(r"^商店\s*[（(:：]")
_EQUIP_HEADER_RE = re.compile(r"^装备栏\s*[（(:：]")
_ITEM_HEADER_RE = re.compile(r"^道具栏\s*[（(:：]")
_SUMMARY_SECTIONS = (
    "## 局面要点",
    "## 本局经历",
    "## 整局已知事实",
    "## 条目说明",
    "## 新出现的条目",
    "## 执行结果",
)


def _parse_hud_and_zones(text: str, view: GameView) -> None:
    """将单个界面块里的 HUD 与站位/商店/装备/道具增量写入 GameView。"""
    m_node = re.search(r"节点\s*(\d+)\s*-\s*(\d+)", text)
    if m_node:
        view.plane = int(m_node.group(1))
        view.node = f"{m_node.group(1)}-{m_node.group(2)}"
    m_hp = re.search(r"小队生命\s*(?:最后确认\s*)?(\d+)", text)
    if m_hp:
        view.hp = int(m_hp.group(1))
    m_gold = re.search(r"金币\s*(?:最后确认\s*)?(\d+)", text)
    if m_gold:
        view.gold = int(m_gold.group(1))
    m_lv = re.search(r"等级\s*(\d+)", text)
    if m_lv:
        view.level = int(m_lv.group(1))
    m_exp = re.search(r"经验\s*(\d+)\s*/\s*(\d+)", text)
    if m_exp:
        view.exp_cur = int(m_exp.group(1))
        view.exp_need = int(m_exp.group(2))
    m_pop = re.search(r"上场\s*(\d+)\s*/\s*(\d+)", text)
    if m_pop:
        view.pop_cur = int(m_pop.group(1))
        view.pop_cap = int(m_pop.group(2))

    _COMPACT_EMPTY = {"(空)", "（空）", "空", "无", "暂无"}
    has_detailed_front = False
    has_detailed_back = False
    compact_front: list[UnitSlot] | None = None
    compact_back: list[UnitSlot] | None = None

    in_summary_section = False
    for line in text.splitlines():
        raw = line.strip()
        if raw.startswith("## "):
            in_summary_section = raw.startswith(_SUMMARY_SECTIONS)
            continue
        if in_summary_section:
            continue
        s = raw.lstrip("-•* ").strip()
        if s.startswith(("前台:", "前台：")):
            _, body = re.split(r"[:：]", s, maxsplit=1)
            view.front = _parse_zone_line("front", body)
            has_detailed_front = True
        elif s.startswith(("后台:", "后台：")):
            _, body = re.split(r"[:：]", s, maxsplit=1)
            view.back = _parse_zone_line("back", body)
            has_detailed_back = True
        elif s.startswith(("阵容:", "阵容：")):
            _, body = re.split(r"[:：]", s, maxsplit=1)
            for seg in re.split(r"[;；]", body):
                seg = seg.strip()
                m_f = re.match(r"前台\s+(.+)", seg)
                if m_f:
                    parsed: list[UnitSlot] = []
                    for raw_name in m_f.group(1).split("、"):
                        name = raw_name.strip()
                        if not name or name in _COMPACT_EMPTY:
                            continue
                        parsed.append(UnitSlot(zone="front", index=len(parsed) + 1, name=name, stars=1, empty=False))
                    compact_front = parsed
                    continue
                m_b = re.match(r"后台\s+(.+)", seg)
                if m_b:
                    parsed = []
                    for raw_name in m_b.group(1).split("、"):
                        name = raw_name.strip()
                        if not name or name in _COMPACT_EMPTY:
                            continue
                        parsed.append(UnitSlot(zone="back", index=len(parsed) + 1, name=name, stars=1, empty=False))
                    compact_back = parsed
        elif s.startswith(("备战席:", "备战席：")):
            _, body = re.split(r"[:：]", s, maxsplit=1)
            view.bench = _parse_zone_line("bench", body)
        elif _SHOP_HEADER_RE.match(s):
            rc, fr, slots = _parse_shop_line(s)
            if slots or "号" in s or "空" in s:
                view.refresh_cost = rc
                view.free_refreshes = fr
                view.shop = slots
        elif _EQUIP_HEADER_RE.match(s) and (":" in s or "：" in s):
            view.equipment = _parse_equipment_line(s)
        elif _ITEM_HEADER_RE.match(s) and (":" in s or "：" in s):
            view.items = _parse_items_line(s)

    if not has_detailed_front and compact_front is not None and not view.front:
        view.front = compact_front
    if not has_detailed_back and compact_back is not None and not view.back:
        view.back = compact_back


def parse_messages(messages: list[dict[str, Any]]) -> GameView:
    """解析完整对话，保留最新局面（兼容 user 与 tool 多轮增量）与历史工具反馈。"""
    view = GameView()
    state_chunks: list[str] = []
    for m in messages:
        role = m.get("role", "")
        txt = _extract_text(m.get("content", ""))
        if not txt:
            continue
        if role == "user":
            state_chunks.append(txt)
        elif role == "tool":
            view.tool_history.append(txt)
            view.last_tool_text = txt
            # cwagent 在第 2 轮起把新画面、新标号、新出现的条目放在 tool 消息里
            if any(k in txt for k in ("## 当前界面", "## 现在的界面", "## 截图标号", "## 新出现的条目", "程序判断的界面类型")):
                state_chunks.append(txt)

    # 从后往前扫描最新的界面信息，从前往后累积整局事实
    full_text = "\n\n".join(state_chunks)
    view.raw_text = full_text
    _parse_known_facts(full_text, view)

    # 切出最新的 "## 当前界面" 或 "## 现在的界面" 段（跨越 user 和 tool 消息）
    latest_text = state_chunks[-1] if state_chunks else ""
    cut = -1
    for header in ("## 当前界面", "## 现在的界面"):
        pos = full_text.rfind(header)
        if pos > cut:
            cut = pos
    if cut >= 0:
        latest_text = full_text[cut:]

    # 界面类型
    m_scr = re.search(r"程序判断的界面类型\s*[:：]\s*([a-zA-Z0-9_]+)", latest_text)
    if not m_scr:
        m_scr = re.search(r"程序判断的界面类型\s*[:：]\s*([a-zA-Z0-9_]+)", full_text)
    if m_scr:
        view.screen = m_scr.group(1).strip()

    # 免费刷新次数（如投资环境「刷新:还能刷新 1 次」或标号「剩余次数：1」）
    m_pr = re.search(r"还能刷新\s*(\d+)\s*次", latest_text)
    if m_pr:
        view.portal_refresh_left = int(m_pr.group(1))
    else:
        m_pr2 = re.search(r"剩余次数\s*[:：]\s*(\d+)", latest_text)
        if m_pr2:
            view.portal_refresh_left = int(m_pr2.group(1))

    # 同一界面内的多轮 delta 合并：按旧→新应用 HUD/站位/商店/装备/道具，避免 view_delta 省略导致前台/后台被清空
    same_screen_chunks: list[str] = []
    for chunk in reversed(state_chunks):
        block = _slice_screen_block(chunk)
        sc = _chunk_screen(block)
        if sc and view.screen and sc != view.screen:
            break
        same_screen_chunks.append(block)

    # 灰置确认按钮：仅在同界面内从新到旧查找，避免更早轮次的「灰色的」在已移除后被重新翻回 True
    confirm_grey_re = re.compile(r"「(?:确认|选择|确认选择)」按钮现在是灰色的")
    for idx, block in enumerate(same_screen_chunks):
        removed_line = ""
        other_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("(相比上一轮已移除:"):
                removed_line += line
            else:
                other_lines.append(line)
        other_text = "\n".join(other_lines)
        if removed_line and re.search(r"(?:确认|选择).*灰", removed_line):
            view.confirm_grey = False
            break
        if confirm_grey_re.search(other_text):
            view.confirm_grey = True
            break
        if idx == 0 and "没再列出" not in block:
            view.confirm_grey = False
            break

    for block in reversed(same_screen_chunks):
        _parse_hud_and_zones(block, view)
        rem = re.search(r"\(相比上一轮已移除:([^)]*)\)", block)
        if rem:
            rem_text = rem.group(1)
            if "装备栏" in rem_text and "装备栏:" not in block and "装备栏：" not in block:
                view.equipment = []
            if "道具栏" in rem_text and "道具栏:" not in block and "道具栏：" not in block:
                view.items = []

    # 解析最新截图标号（同回合后续轮次省略时，从 full_text 最近一次回填）
    if "## 截图标号" in latest_text:
        mark_part = latest_text.split("## 截图标号", 1)[1]
        mark_part = mark_part.split("\n## ", 1)[0]
        view.marks = _parse_marks(mark_part)
    elif "## 截图标号" in full_text:
        mark_part = full_text.rsplit("## 截图标号", 1)[1]
        mark_part = mark_part.split("\n## ", 1)[0]
        view.marks = _parse_marks(mark_part)

    # 免费刷新次数：若截图标号里读到了真实的「剩余次数：N」，以实际按钮文字为准
    # （cwagent 开局固定记为 1，若玩家启动前已手刷过会出现提示写 1、画面写 0）
    portal_refresh_from_mark: int | None = None
    for label in view.marks.values():
        m_lbl = re.search(r"^剩余次数\s*[:：]\s*(\d+)$", label.strip())
        if m_lbl:
            portal_refresh_from_mark = int(m_lbl.group(1))
            break
    if portal_refresh_from_mark is not None:
        view.portal_refresh_left = portal_refresh_from_mark
    elif view.portal_refresh_left == 0:
        for label in view.marks.values():
            m_lbl = re.search(r"剩余次数\s*[:：]\s*(\d+)", label)
            if m_lbl:
                view.portal_refresh_left = int(m_lbl.group(1))
                break

    if view.screen == "spotlight_choice":
        for label in view.marks.values():
            m_next_cost = re.search(r"后续刷新费用\s*(\d+)", label)
            if m_next_cost:
                view.spotlight_refresh_cost = int(m_next_cost.group(1))
                break
        if view.spotlight_refresh_cost is None:
            m_next_cost = re.search(r"后续刷新费用\s*(\d+)", latest_text)
            if m_next_cost:
                view.spotlight_refresh_cost = int(m_next_cost.group(1))

        srf_cost: int | None = None
        for label in view.marks.values():
            m_srf_cost = re.search(r"(?:^|[^\d])(\d+)\s*刷新还剩\s*(\d+)\s*次", label)
            if m_srf_cost:
                srf_cost = int(m_srf_cost.group(1))
                view.spotlight_refresh_left = int(m_srf_cost.group(2))
                break
            m_srf = re.search(r"刷新还剩\s*(\d+)\s*次", label)
            if m_srf:
                srf_cost = 1
                view.spotlight_refresh_left = int(m_srf.group(1))
                break
        if view.spotlight_refresh_left is None:
            m_srf_cost = re.search(r"(?:^|[^\d])(\d+)\s*刷新还剩\s*(\d+)\s*次", latest_text)
            if m_srf_cost:
                srf_cost = int(m_srf_cost.group(1))
                view.spotlight_refresh_left = int(m_srf_cost.group(2))
            else:
                m_srf = re.search(r"刷新还剩\s*(\d+)\s*次", latest_text)
                if m_srf:
                    srf_cost = 1
                    view.spotlight_refresh_left = int(m_srf.group(1))
        if view.spotlight_refresh_cost is None and srf_cost is not None:
            view.spotlight_refresh_cost = srf_cost

        for k in sorted(view.marks):
            if view.marks[k].strip() == "持有":
                nxt = view.marks.get(k + 1, "").strip()
                if _PURE_DIGIT_RE.match(nxt):
                    view.gold = int(nxt)
                    break

    if view.screen == "strategy_choice":
        card_refreshes = [
            (int(m.group(1)), int(m.group(2)))
            for m in re.finditer(r"第(\d+)张还剩\s*(\d+)\s*次", latest_text)
        ]
        if card_refreshes:
            card_refreshes.sort(key=lambda kv: kv[0])
            view.strategy_refreshes_left = [cnt for _idx, cnt in card_refreshes]
        rf_marks = [
            idx
            for idx, label in sorted(view.marks.items())
            if re.match(r"^刷新次数\s*[:：]?\s*[1-9]\d*$", label.strip())
        ]
        view.strategy_refresh_marks = rf_marks

    _parse_choices(latest_text, full_text, view)

    # 若主角光环卡在「已选光环」文本里用其它格式出现，做一次补充检测
    for u in view.all_units():
        if norm_name(u.name) == norm_name("知更鸟•晴歌") and "社交" in full_text:
            if any(k in full_text for k in ("知更鸟•晴歌(社交", "知更鸟•晴歌 社交", "知更鸟•晴歌: 社交")):
                if not view.has_social_on_water_bird():
                    view.spotlights.append((u.name, "社交达人"))

    return view
