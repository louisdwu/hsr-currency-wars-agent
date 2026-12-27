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
