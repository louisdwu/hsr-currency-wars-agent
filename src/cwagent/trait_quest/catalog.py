"""S2 羁绊成员、星徽配方、相关投资环境与投资策略目录。

静态兜底数据来自实机 knowledge.sqlite（S2「入画奇航」）；运行时若存在 knowledge.sqlite，
会自动补全/校验成员费用、站位、档位与星徽合成配方。
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from ..jade_farm.knowledge import norm_name


@dataclass(frozen=True)
class MemberInfo:
    name: str
    cost: int
    position: str  # "前台" | "后台" | "前后台"


@dataclass(frozen=True)
class TraitPlaybook:
    """每个羁绊任务独立的零 token 战术模板（来源于 S2 官方攻略池）。"""

    carries: tuple[str, ...] = ()
    preferred_fillers: tuple[str, ...] = ()
    positions: dict[str, str] = field(default_factory=dict)  # norm/原名 -> "前台" | "后台"
    equip_recipes: tuple[tuple[str, str, str], ...] = ()  # (成品, 材料A, 材料B) 按优先级
    equip_targets: dict[str, tuple[str, ...]] = field(default_factory=dict)  # 成品 -> 优先穿戴者
    avoid_equips: tuple[str, ...] = ()  # 不合成/不给主 C 穿的装备
    preferred_augments: tuple[str, ...] = ()
    roll_level_override: int | None = None

    def carry_rank(self, name: str) -> int:
        nn = norm_name(name)
        for i, c in enumerate(self.carries):
            if norm_name(c) == nn:
                return len(self.carries) - i
        return 0

    def filler_rank(self, name: str) -> int:
        nn = norm_name(name)
        for i, f in enumerate(self.preferred_fillers):
            if norm_name(f) == nn:
                return len(self.preferred_fillers) - i
        return 0

    def position_for(self, name: str) -> str | None:
        nn = norm_name(name)
        for k, v in self.positions.items():
            if norm_name(k) == nn:
                return v
        return None

    def target_hosts_for(self, equip_name: str) -> tuple[str, ...]:
        en = norm_name(equip_name)
        for k, v in self.equip_targets.items():
            if norm_name(k) == en:
                return v
        return ()

    def core_components(self, limit: int = 3) -> set[str]:
        out: set[str] = set()
        for _, a, b in self.equip_recipes[:limit]:
            out.add(norm_name(a))
            out.add(norm_name(b))
        return out


@dataclass(frozen=True)
class TraitSpec:
    name: str
    category: str  # "流派" | "阵营"
    default_goal: int
    layers: tuple[int, ...]
    members: tuple[MemberInfo, ...]
    emblem: str = ""
    emblem_recipes: tuple[tuple[str, str], ...] = ()
    portals: tuple[str, ...] = ()
    augments: tuple[str, ...] = ()
    member_names: frozenset[str] = field(init=False)
    norm_members: frozenset[str] = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "member_names", frozenset(m.name for m in self.members))
        object.__setattr__(self, "norm_members", frozenset(norm_name(m.name) for m in self.members))

    def member(self, name: str) -> MemberInfo | None:
        key = norm_name(name)
        for m in self.members:
            if norm_name(m.name) == key:
                return m
        return None


# 与 Windows knowledge.sqlite 核对后的 S2 静态表（供无 DB 测试环境与兜底使用）
_STATIC_SPECS: dict[str, TraitSpec] = {
    "治疗": TraitSpec(
        name="治疗",
        category="流派",
        default_goal=6,
        layers=(2, 4, 6),
        members=(
            MemberInfo("灵砂", 1, "前后台"),
            MemberInfo("娜塔莎", 2, "后台"),
            MemberInfo("白露", 2, "后台"),
            MemberInfo("罗刹", 3, "前后台"),
            MemberInfo("藿藿", 4, "后台"),
            MemberInfo("风堇", 4, "前后台"),
        ),
        emblem="治疗星徽",
        emblem_recipes=(),
        portals=(),
        augments=("治疗星徽", "治疗星徽套组"),
    ),
    "群攻": TraitSpec(
        name="群攻",
        category="流派",
        default_goal=6,
        layers=(2, 4, 6, 8),
        members=(
            MemberInfo("灵砂", 1, "前后台"),
            MemberInfo("瓦尔特", 1, "前后台"),
            MemberInfo("大黑塔", 2, "前台"),
            MemberInfo("赛飞儿", 3, "后台"),
            MemberInfo("千冶•刃", 4, "前后台"),
            MemberInfo("黄泉", 4, "前台"),
            MemberInfo("翡翠", 5, "后台"),
        ),
        emblem="群攻星徽",
        emblem_recipes=(("蓝钻", "幸运星"),),
        portals=("群攻邀请", "群攻概念股"),
        augments=("群攻星徽", "群攻星徽套组"),
    ),
    "连击": TraitSpec(
        name="连击",
        category="流派",
        default_goal=6,
        layers=(2, 4, 6, 8),
        members=(
            MemberInfo("刻律德菈", 1, "后台"),
            MemberInfo("那刻夏", 1, "前台"),
            MemberInfo("星期日", 2, "前后台"),
            MemberInfo("白露", 2, "后台"),
            MemberInfo("镜流", 3, "前后台"),
            MemberInfo("寒鸦", 4, "后台"),
            MemberInfo("阿格莱雅", 5, "前台"),
        ),
        emblem="连击星徽",
        emblem_recipes=(("蓝钻", "折叠小刀"),),
        portals=("连击邀请", "连击概念股"),
        augments=("连击星徽", "连击星徽套组"),
    ),
    "持续伤害": TraitSpec(
        name="持续伤害",
        category="流派",
        default_goal=7,
        layers=(3, 5, 7, 9),
        members=(
            MemberInfo("桂乃芬", 1, "前后台"),
            MemberInfo("黑天鹅", 1, "后台"),
            MemberInfo("娜塔莎", 2, "后台"),
            MemberInfo("海瑟音", 2, "前后台"),
            MemberInfo("椒丘", 3, "前台"),
            MemberInfo("希露瓦", 4, "前台"),
            MemberInfo("卡芙卡", 5, "前台"),
        ),
        emblem="持续伤害星徽",
        emblem_recipes=(("蓝钻", "量产型装甲"),),
        portals=("持续伤害邀请", "持续伤害概念股"),
        augments=("持续伤害星徽", "持续伤害星徽套组"),
    ),
    "少女乐队": TraitSpec(
        name="少女乐队",
        category="阵营",
        default_goal=4,
        layers=(1, 4),
        members=(
            MemberInfo("火花", 1, "前后台"),
            MemberInfo("知更鸟", 2, "前台"),
            MemberInfo("乱破", 3, "后台"),
            MemberInfo("希露瓦", 4, "前台"),
        ),
        emblem="",
        emblem_recipes=(),
        portals=(),
        augments=(),
    ),
    "幻月游戏": TraitSpec(
        name="幻月游戏",
        category="阵营",
        default_goal=7,
        layers=(3, 5, 7, 10),
        members=(
            MemberInfo("火花", 1, "前后台"),
            MemberInfo("真珠", 1, "后台"),
            MemberInfo("星期日", 2, "前后台"),
            MemberInfo("绯英", 2, "前后台"),
            MemberInfo("银狼LV.999", 3, "前台"),
            MemberInfo("千冶•刃", 4, "前后台"),
            MemberInfo("不死途", 5, "后台"),
        ),
        emblem="幻月游戏星徽",
        emblem_recipes=(("红钻", "和平手枪"),),
        portals=("幻月游戏邀请", "幻月游戏概念股"),
        augments=("幻月集结", "幻月游戏星徽", "幻月游戏星徽套组"),
    ),
    "仙舟舰队": TraitSpec(
        name="仙舟舰队",
        category="阵营",
        default_goal=6,
        layers=(2, 4, 6, 9),
        members=(
            MemberInfo("桂乃芬", 1, "前后台"),
            MemberInfo("灵砂", 1, "前后台"),
            MemberInfo("云璃", 2, "前后台"),
            MemberInfo("椒丘", 3, "前台"),
            MemberInfo("飞霄", 3, "前台"),
            MemberInfo("寒鸦", 4, "后台"),
            MemberInfo("雪衣", 5, "前台"),
        ),
        emblem="仙舟舰队星徽",
        emblem_recipes=(("红钻", "折叠小刀"),),
        portals=("仙舟舰队邀请", "仙舟舰队概念股"),
        augments=("舰装焕新", "仙舟舰队星徽", "仙舟舰队星徽套组"),
    ),
    "星间旅人": TraitSpec(
        name="星间旅人",
        category="阵营",
        default_goal=6,
        layers=(1, 2, 3, 4, 5, 6, 7, 8),
        members=(
            MemberInfo("忘归人", 1, "前后台"),
            MemberInfo("波提欧", 1, "前台"),
            MemberInfo("大黑塔", 2, "前台"),
            MemberInfo("娜塔莎", 2, "后台"),
            MemberInfo("罗刹", 3, "前后台"),
            MemberInfo("砂金", 4, "前后台"),
            MemberInfo("克拉拉", 5, "前后台"),
        ),
        emblem="星间旅人星徽",
        emblem_recipes=(("红钻", "以太钻头"),),
        portals=("星间旅人邀请", "星间旅人概念股"),
        augments=("星间旅人星徽", "星间旅人星徽套组"),
    ),
    "小小巨人": TraitSpec(
        name="小小巨人",
        category="阵营",
        default_goal=5,
        layers=(2, 3, 4, 5, 6),
        members=(
            MemberInfo("刻律德菈", 1, "后台"),
            MemberInfo("花火", 2, "前台"),
            MemberInfo("符玄", 3, "后台"),
            MemberInfo("缇宝", 4, "前后台"),
            MemberInfo("藿藿", 4, "后台"),
        ),
        emblem="小小巨人星徽",
        emblem_recipes=(("红钻", "幸运星"),),
        portals=("小小巨人邀请",),
        augments=("小小巨人星徽", "小小巨人星徽套组"),
    ),
    "欢愉": TraitSpec(
        name="欢愉",
        category="流派",
        default_goal=6,
        layers=(3, 5, 6, 8),
        members=(
            MemberInfo("火花", 1, "前后台"),
            MemberInfo("花火", 2, "前台"),
            MemberInfo("爻光", 3, "后台"),
            MemberInfo("银狼LV.999", 3, "前台"),
            MemberInfo("砂金•戏浪", 4, "前台"),
            MemberInfo("星神★阿哈", 5, "前台"),
        ),
        emblem="欢愉星徽",
        emblem_recipes=(("红钻", "垃圾袋"), ("蓝钻", "垃圾袋")),
        portals=("欢愉邀请", "欢愉概念股"),
        augments=("欢愉星徽", "欢愉星徽套组"),
    ),
}

# 通用强力投资环境（没有目标专属邀请/概念股时的首选）
UNIVERSAL_PORTALS: dict[str, int] = {
    "增发货币": 48,
    "深井角斗场": 50,
    "长线利好": 46,
    "刷刷刷": 42,
    "二手市场": 44,
    "彩虹时代": 40,
    "黄金时代": 34,
    "银•金•彩": 38,
    "头彩": 32,
    "尾彩": 30,
    "联席决策": 42,
    "策略大师": 38,
    "成功经验": 32,
    "光环采购": 30,
    "提前登场": 30,
    "劳务派遣合同": 36,
    "三星佩佩": 32,
    "粗星佩佩": 30,
    "蓝海": 26,
    "经济严重过热": 40,
    "经济过热": 35,
    "过剩经费": 36,
    "人才引进": 34,
    "英雄登场": 32,
    "人才下沉": 28,
    "特权阶级": 34,
    "红钻贵族": 38,
    "蓝钻贵族": 38,
}

# 通用高价值投资策略关键词
UNIVERSAL_AUGMENT_SCORES: tuple[tuple[str, int], ...] = (
    ("财富宝钻", 70),
    ("扩编筹备", 68),
    ("星徽大使叽米", 72),
    ("人脉网络+", 68),
    ("人脉网络", 60),
    ("人脉进阶", 58),
    ("佩佩驾到", 62),
    ("复印件", 60),
    ("终身学习", 58),
    ("双星馈赠", 56),
    ("秘密典籍+", 54),
    ("秘密典籍", 48),
    ("买彩票+", 46),
    ("买彩票", 40),
    ("星徽", 30),
    ("中坚接力", 42),
    ("不要小看我们的羁绊", 36),
    ("经验", 26),
    ("升级", 24),
    ("金币", 22),
    ("刷新", 20),
    ("利息", 22),
    ("生命", 18),
    ("护盾", 16),
    ("攻击", 14),
    ("伤害", 14),
)

# 与目标无关但强力的通用过渡卡（用于凑人口、稳血线，避免 A6-1 前期暴毙）
STRONG_FILLERS: dict[str, int] = {
    "星神★阿哈": 35,
    "翡翠": 28,
    "那刻夏": 22,
    "砂金": 22,
    "藿藿": 22,
    "风堇": 22,
    "罗刹": 18,
    "符玄": 18,
    "缇宝": 18,
    "花火": 18,
    "星期日": 16,
    "知更鸟": 16,
    "银狼LV.999": 20,
    "千冶•刃": 20,
    "黄泉": 20,
    "卡芙卡": 20,
    "大黑塔": 18,
    "飞霄": 18,
    "镜流": 18,
    "刻律德菈": 15,
    "灵砂": 15,
    "桂乃芬": 12,
    "火花": 14,
}


def _find_knowledge_db() -> Path | None:
    try:
        from .. import paths

        db = paths.knowledge_db()
        if db.exists():
            return db
    except Exception:
        pass
    return None


@lru_cache(maxsize=4)
def _load_db_overrides(db_path_str: str) -> dict[str, TraitSpec]:
    db_path = Path(db_path_str)
    if not db_path.exists():
        return {}
    out: dict[str, TraitSpec] = {}
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        roles = [json.loads(r["data"]) for r in con.execute("SELECT data FROM roles")]
        eq_by_id = {r["id"]: r["name"] for r in con.execute("SELECT id, name FROM equipment")}
        trait_rows = {r["name"]: (r["id"], json.loads(r["data"])) for r in con.execute("SELECT id, name, data FROM traits")}
        for name, base in _STATIC_SPECS.items():
            if name not in trait_rows:
                continue
            tid, _ = trait_rows[name]
            layers = tuple(
                int(r["count"])
                for r in con.execute("SELECT count FROM trait_layers WHERE trait_id=? ORDER BY count", (tid,))
            )
            members_map: dict[str, MemberInfo] = {}
            for rd in roles:
                ts = [t if isinstance(t, str) else t.get("name", "") for t in (rd.get("traits") or [])]
                if name not in ts:
                    continue
                rname = str(rd.get("name") or "").strip()
                cost = int(rd.get("cost") or 1)
                pos = str(rd.get("position") or "前后台")
                # 同名角色（如星神★阿哈 4/5/7 费）取中间费作为代表
                if rname not in members_map or abs(cost - 5) < abs(members_map[rname].cost - 5):
                    members_map[rname] = MemberInfo(rname, cost, pos)
            members = tuple(sorted(members_map.values(), key=lambda m: (m.cost, m.name))) or base.members
            emblem = base.emblem
            recipes: list[tuple[str, str]] = list(base.emblem_recipes)
            if emblem:
                row = con.execute("SELECT id FROM equipment WHERE name=?", (emblem,)).fetchone()
                if row:
                    db_recipes = [
                        (eq_by_id.get(x["a_id"], x["a_id"]), eq_by_id.get(x["b_id"], x["b_id"]))
                        for x in con.execute("SELECT a_id, b_id FROM recipes WHERE product_id=?", (row["id"],))
                    ]
                    if db_recipes:
                        recipes = db_recipes
            out[name] = TraitSpec(
                name=name,
                category=base.category,
                default_goal=base.default_goal,
                layers=layers or base.layers,
                members=members,
                emblem=emblem,
                emblem_recipes=tuple(recipes),
                portals=base.portals,
                augments=base.augments,
            )
    except Exception:
        return {}
    finally:
        con.close()
    return out


TRAIT_CATALOG: dict[str, TraitSpec] = dict(_STATIC_SPECS)


TRAIT_PLAYBOOKS: dict[str, TraitPlaybook] = {
    "少女乐队": TraitPlaybook(
        carries=("希露瓦", "那刻夏", "千冶•刃"),
        preferred_fillers=("刻律德菈", "星期日", "寒鸦", "白露", "千冶•刃", "缇宝", "知更鸟"),
        positions={
            "希露瓦": "前台",
            "刻律德菈": "前台",
            "知更鸟": "前台",
            "星期日": "前台",
            "寒鸦": "后台",
            "白露": "后台",
            "火花": "后台",
            "乱破": "后台",
            "千冶•刃": "后台",
            "缇宝": "后台",
        },
        equip_recipes=(
            ("碎星斩舰刀", "折叠小刀", "折叠小刀"),
            ("火力风暴潮", "轮滑鞋", "折叠小刀"),
            ("永动机", "光能电池", "光能电池"),
            ("电磁弹射器", "和平手枪", "轮滑鞋"),
            ("痛觉阻断芯片", "量产型装甲", "生命之花"),
            ("生命之环", "生命之花", "生命之花"),
        ),
        equip_targets={
            "碎星斩舰刀": ("希露瓦", "那刻夏"),
            "火力风暴潮": ("希露瓦", "那刻夏"),
            "永动机": ("知更鸟", "希露瓦"),
            "电磁弹射器": ("寒鸦", "刻律德菈"),
            "痛觉阻断芯片": ("白露",),
            "生命之环": ("白露",),
        },
        avoid_equips=("高周波电锯", "冷笑话引擎"),
        preferred_augments=("本金充裕+", "采购专员•彩", "搜打撤"),
        roll_level_override=8,
    ),
    "小小巨人": TraitPlaybook(
        carries=("瓦尔特", "千冶•刃"),
        preferred_fillers=("花火", "星期日", "刻律德菈", "寒鸦", "缇宝", "藿藿", "千冶•刃", "三月七"),
        positions={
            "瓦尔特": "前台",
            "花火": "前台",
            "星期日": "前台",
            "缇宝": "前台",
            "刻律德菈": "后台",
            "藿藿": "后台",
            "三月七": "后台",
            "千冶•刃": "后台",
        },
        equip_recipes=(
            ("蓄能帆", "光能电池", "和平手枪"),
            ("火力风暴潮", "轮滑鞋", "折叠小刀"),
            ("冷笑话引擎", "光能电池", "幸运星"),
            ("永动机", "光能电池", "光能电池"),
            ("电磁弹射器", "和平手枪", "轮滑鞋"),
            ("痛觉阻断芯片", "量产型装甲", "生命之花"),
        ),
        equip_targets={
            "蓄能帆": ("花火", "星期日"),
            "火力风暴潮": ("瓦尔特",),
            "冷笑话引擎": ("瓦尔特",),
            "永动机": ("花火",),
            "电磁弹射器": ("刻律德菈",),
            "痛觉阻断芯片": ("藿藿",),
        },
        preferred_augments=("开源节流", "幸运之子", "战术义眼++", "定期福利", "长期主义"),
        roll_level_override=7,
    ),
    "治疗": TraitPlaybook(
        carries=("那刻夏", "大黑塔", "刃"),
        preferred_fillers=("那刻夏", "刻律德菈", "大黑塔", "波提欧", "忘归人"),
        positions={
            "那刻夏": "前台",
            "大黑塔": "前台",
            "波提欧": "前台",
            "克拉拉": "前台",
            "刃": "前台",
            "灵砂": "前台",
            "罗刹": "前台",
            "刻律德菈": "后台",
            "白露": "后台",
            "娜塔莎": "后台",
            "藿藿": "后台",
            "风堇": "后台",
            "忘归人": "后台",
        },
        equip_recipes=(
            ("火力风暴潮", "轮滑鞋", "折叠小刀"),
            ("高周波电锯", "幸运星", "折叠小刀"),
            ("反螺旋舞步", "生命之花", "轮滑鞋"),
            ("幻造巨铠", "量产型装甲", "幸运星"),
            ("绝对热量", "光能电池", "生命之花"),
            ("生命之环", "生命之花", "生命之花"),
            ("痛觉阻断芯片", "量产型装甲", "生命之花"),
        ),
        equip_targets={
            "火力风暴潮": ("那刻夏", "大黑塔"),
            "高周波电锯": ("那刻夏", "大黑塔"),
            "反螺旋舞步": ("那刻夏", "大黑塔"),
            "幻造巨铠": ("刃", "克拉拉"),
            "热血沸腾拳": ("刃",),
            "绝对热量": ("风堇", "万敌"),
            "生命之环": ("万敌", "白露", "风堇"),
            "痛觉阻断芯片": ("风堇", "白露"),
        },
        preferred_augments=("多元化团队", "军备供应链", "采购专员•彩", "好运来"),
        roll_level_override=8,
    ),
    "群攻": TraitPlaybook(
        carries=("黄泉", "大黑塔", "翡翠"),
        preferred_fillers=("花火", "缇宝", "藿藿", "大丽花", "星期日"),
        positions={
            "黄泉": "前台",
            "花火": "前台",
            "缇宝": "前台",
            "大黑塔": "前台",
            "翡翠": "后台",
            "赛飞儿": "后台",
            "瓦尔特": "后台",
            "千冶•刃": "后台",
            "藿藿": "后台",
        },
        equip_recipes=(
            ("火力风暴潮", "轮滑鞋", "折叠小刀"),
            ("冷笑话引擎", "光能电池", "幸运星"),
            ("碎星斩舰刀", "折叠小刀", "折叠小刀"),
            ("蓄能帆", "光能电池", "和平手枪"),
            ("永动机", "光能电池", "光能电池"),
            ("电磁弹射器", "和平手枪", "轮滑鞋"),
        ),
        equip_targets={
            "火力风暴潮": ("黄泉", "大黑塔"),
            "冷笑话引擎": ("黄泉", "大黑塔"),
            "碎星斩舰刀": ("黄泉", "大黑塔"),
            "高周波电锯": ("黄泉", "大黑塔"),
            "蓄能帆": ("花火", "藿藿"),
            "永动机": ("黄泉", "花火"),
        },
        preferred_augments=("公司军火更新•金", "好运来", "钻石恒永久"),
        roll_level_override=8,
    ),
    "连击": TraitPlaybook(
        carries=("那刻夏", "镜流", "阿格莱雅"),
        preferred_fillers=("花火", "知更鸟", "昔涟", "风堇", "千冶•刃", "缇宝"),
        positions={
            "那刻夏": "前台",
            "花火": "前台",
            "知更鸟": "前台",
            "昔涟": "前台",
            "阿格莱雅": "前台",
            "刻律德菈": "后台",
            "寒鸦": "后台",
            "星期日": "后台",
            "白露": "后台",
            "风堇": "后台",
            "镜流": "后台",
        },
        equip_recipes=(
            ("火力风暴潮", "轮滑鞋", "折叠小刀"),
            ("反螺旋舞步", "生命之花", "轮滑鞋"),
            ("反重力皮靴", "轮滑鞋", "轮滑鞋"),
            ("蓄能帆", "光能电池", "和平手枪"),
            ("永动机", "光能电池", "光能电池"),
            ("电磁弹射器", "和平手枪", "轮滑鞋"),
            ("痛觉阻断芯片", "量产型装甲", "生命之花"),
        ),
        equip_targets={
            "火力风暴潮": ("那刻夏", "镜流", "阿格莱雅"),
            "反螺旋舞步": ("那刻夏", "镜流", "阿格莱雅"),
            "反重力皮靴": ("寒鸦",),
            "蓄能帆": ("花火",),
            "永动机": ("昔涟", "知更鸟"),
            "电磁弹射器": ("刻律德菈",),
            "痛觉阻断芯片": ("风堇",),
        },
        preferred_augments=("公司军火更新•金", "好运来", "钻石恒永久", "市场活力", "五百强"),
        roll_level_override=8,
    ),
    "仙舟舰队": TraitPlaybook(
        carries=("那刻夏", "飞霄", "镜流", "景元"),
        preferred_fillers=("那刻夏", "刻律德菈", "星期日", "缇宝", "千冶•刃"),
        positions={
            "那刻夏": "前台",
            "星期日": "前台",
            "缇宝": "前台",
            "雪衣": "前台",
            "寒鸦": "后台",
            "刻律德菈": "后台",
            "白露": "后台",
            "镜流": "后台",
            "千冶•刃": "后台",
        },
        equip_recipes=(
            ("反重力皮靴", "轮滑鞋", "轮滑鞋"),
            ("火力风暴潮", "轮滑鞋", "折叠小刀"),
            ("反螺旋舞步", "生命之花", "轮滑鞋"),
            ("永动机", "光能电池", "光能电池"),
            ("行星钻地弹", "光能电池", "以太钻头"),
        ),
        equip_targets={
            "反重力皮靴": ("寒鸦",),
            "火力风暴潮": ("那刻夏", "飞霄", "镜流"),
            "反螺旋舞步": ("那刻夏", "飞霄", "镜流"),
            "永动机": ("雪衣",),
            "行星钻地弹": ("千冶•刃",),
            "绝对热量": ("千冶•刃",),
        },
        preferred_augments=("公司军火更新•彩", "好运来", "自由市场", "专家招募"),
        roll_level_override=8,
    ),
    "星间旅人": TraitPlaybook(
        carries=("大黑塔", "波提欧", "忘归人"),
        preferred_fillers=("白露", "娜塔莎", "罗刹", "风堇", "藿藿", "灵砂"),
        positions={
            "大黑塔": "前台",
            "波提欧": "前台",
            "克拉拉": "前台",
            "忘归人": "后台",
            "灵砂": "后台",
            "白露": "后台",
            "娜塔莎": "后台",
            "罗刹": "后台",
            "风堇": "后台",
            "藿藿": "后台",
        },
        equip_recipes=(
            ("高周波电锯", "幸运星", "折叠小刀"),
            ("反螺旋舞步", "生命之花", "轮滑鞋"),
            ("火力风暴潮", "轮滑鞋", "折叠小刀"),
            ("斩首行动", "以太钻头", "和平手枪"),
            ("虫洞掘进钻头", "以太钻头", "以太钻头"),
            ("星航履", "光能电池", "轮滑鞋"),
        ),
        equip_targets={
            "高周波电锯": ("大黑塔",),
            "反螺旋舞步": ("大黑塔",),
            "火力风暴潮": ("大黑塔",),
            "星航履": ("大黑塔",),
            "虫洞掘进钻头": ("波提欧",),
            "斩首行动": ("波提欧",),
            "幻造巨铠": ("克拉拉",),
            "流星飞翼": ("风堇",),
            "绝对热量": ("风堇",),
        },
        preferred_augments=("好运来", "定期福利", "自由市场"),
        roll_level_override=7,
    ),
    "幻月游戏": TraitPlaybook(
        carries=("绯英", "火花", "星神★阿哈"),
        preferred_fillers=("开拓者", "昔涟", "风堇", "千冶•刃", "不死途"),
        positions={
            "绯英": "前台",
            "开拓者": "前台",
            "星神★阿哈": "前台",
            "昔涟": "前台",
            "真珠": "后台",
            "火花": "后台",
            "爻光": "后台",
            "风堇": "后台",
            "千冶•刃": "后台",
            "不死途": "后台",
        },
        equip_recipes=(
            ("永动机", "光能电池", "光能电池"),
            ("火力风暴潮", "轮滑鞋", "折叠小刀"),
            ("冷笑话引擎", "光能电池", "幸运星"),
            ("反重力皮靴", "轮滑鞋", "轮滑鞋"),
            ("胜利之旗", "以太钻头", "幸运星"),
        ),
        equip_targets={
            "永动机": ("绯英", "开拓者", "昔涟", "星神★阿哈"),
            "火力风暴潮": ("绯英",),
            "冷笑话引擎": ("绯英",),
            "反重力皮靴": ("爻光",),
            "胜利之旗": ("千冶•刃",),
        },
        preferred_augments=("终结加演", "星魂升华", "好运来", "公司军火更新•金"),
        roll_level_override=8,
    ),
    "持续伤害": TraitPlaybook(
        carries=("海瑟音", "卡芙卡", "黑天鹅"),
        preferred_fillers=("赛飞儿", "风堇", "千冶•刃", "娜塔莎", "希露瓦"),
        positions={
            "卡芙卡": "前台",
            "海瑟音": "前台",
            "希露瓦": "前台",
            "椒丘": "前台",
            "桂乃芬": "后台",
            "黑天鹅": "后台",
            "娜塔莎": "后台",
            "赛飞儿": "后台",
            "风堇": "后台",
            "千冶•刃": "后台",
        },
        equip_recipes=(
            ("蓄能帆", "光能电池", "和平手枪"),
            ("碎星斩舰刀", "折叠小刀", "折叠小刀"),
            ("永动机", "光能电池", "光能电池"),
            ("痛觉阻断芯片", "量产型装甲", "生命之花"),
            ("追逐星辰", "幸运星", "轮滑鞋"),
        ),
        equip_targets={
            "蓄能帆": ("卡芙卡", "海瑟音"),
            "碎星斩舰刀": ("海瑟音",),
            "永动机": ("海瑟音",),
            "追逐星辰": ("椒丘",),
            "痛觉阻断芯片": ("风堇",),
        },
        preferred_augments=("定期福利", "爆晶矿•金", "成长基金", "自由市场"),
        roll_level_override=7,
    ),
}


def get_trait_playbook(name: str) -> TraitPlaybook:
    return TRAIT_PLAYBOOKS.get((name or "").strip(), TraitPlaybook())


def get_trait_spec(name: str) -> TraitSpec | None:
    clean = (name or "").strip()
    if not clean:
        return None
    db = _find_knowledge_db()
    if db is not None:
        overrides = _load_db_overrides(str(db))
        if clean in overrides:
            return overrides[clean]
    return _STATIC_SPECS.get(clean)


def trait_members(name: str) -> tuple[MemberInfo, ...]:
    spec = get_trait_spec(name)
    return spec.members if spec else ()


def is_member_of(unit_name: str, trait_name: str) -> bool:
    if not unit_name or not trait_name:
        return False
    spec = get_trait_spec(trait_name)
    if spec is None:
        return False
    nn = norm_name(unit_name)
    if nn in spec.norm_members:
        return True
    # 兼容 OCR 对特殊点号或括号的微弱误差（注意避免「知更鸟」误匹配「知更鸟•晴歌」）
    if nn in ("知更鸟晴歌", "知更鸟·晴歌") and trait_name == "少女乐队":
        return False
    return False
