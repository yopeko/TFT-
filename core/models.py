"""資料模型：陣容庫（daily_meta.json）、玩家局內狀態、比對結果。

所有結果類別都提供 to_dict()，輸出純 JSON 可序列化的結構，
之後 Streamlit 面板與 LLM 教練解說都直接吃這份結構。
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------- 裝備分類

def item_kind(item_id: str) -> str:
    """emblem（徽章）/ artifact（神器）/ normal（一般成裝或散件）。依 MetaTFT ID 命名判斷。"""
    if "Artifact" in item_id:
        return "artifact"
    if "Emblem" in item_id:
        return "emblem"
    return "normal"


# ---------------------------------------------------------------- 陣容庫

@dataclass(frozen=True)
class Unit:
    unit_id: str
    name: str
    cost: int
    role: str                      # carry / tank / secondary_carry / flex
    priority: int                  # 1 = 最優先拿裝
    pos: tuple[int, int] | None = None
    bis_items: tuple[str, ...] = ()          # 一般裝備（計入 S_item）
    alt_items: tuple[str, ...] = ()
    emblem_items: tuple[str, ...] = ()       # 推薦徽章（分開推薦，不佔一般裝備欄位）
    artifact_items: tuple[str, ...] = ()     # 推薦神器（分開推薦，不佔一般裝備欄位）
    unlock: bool = False                     # 要先解鎖才會進商店（影響同費牌池大小）

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Unit":
        return cls(
            unit_id=d["unit_id"], name=d.get("name", d["unit_id"]), cost=int(d.get("cost", 0)),
            role=d.get("role", "flex"), priority=int(d.get("priority", 99)),
            pos=tuple(d["pos"]) if d.get("pos") else None,
            bis_items=tuple(d.get("bis_items", [])), alt_items=tuple(d.get("alt_items", [])),
            emblem_items=tuple(d.get("emblem_items", [])), artifact_items=tuple(d.get("artifact_items", [])),
            unlock=bool(d.get("unlock", False)),
        )


@dataclass(frozen=True)
class CompStats:
    pick_rate: float        # 每場（8 人）平均使用人數
    avg_placement: float    # 1~8
    top4_rate: float        # 0~1
    games: int = 0          # 樣本場數（0 = 不知道，名次不做樣本收縮）


@dataclass(frozen=True)
class Comp:
    comp_id: str
    name: str
    playstyle: str                  # 原始字串，如 "Fast 8"、"Reroll"
    carry_type: str                 # AD / AP / tank
    stats: CompStats
    level_timings: dict[str, str]
    roll_notes: str
    units: tuple[Unit, ...]
    bis_augments: tuple[str, ...]
    synergy_traits: tuple[str, ...]
    calib: dict[str, Any] = field(default_factory=dict, compare=False)   # 對局資料整理出的一般打法（沒有 = 用規則常數）

    @property
    def style(self) -> str:
        """正規化後的節奏：fast8 / reroll / other。"""
        s = self.playstyle.lower().replace(" ", "")
        if "reroll" in s:
            return "reroll"
        if "fast8" in s or "fast9" in s or "lvl8" in s:
            return "fast8"
        return "other"

    def special_units(self) -> list[Unit]:
        """有推薦徽章或神器的英雄，依 priority 排序。"""
        return sorted((u for u in self.units if u.emblem_items or u.artifact_items), key=lambda u: u.priority)

    def item_units(self) -> list[Unit]:
        """有指定裝備的英雄，依 priority 排序。"""
        return sorted((u for u in self.units if u.bis_items), key=lambda u: u.priority)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Comp":
        st, tempo, aug = d.get("stats", {}), d.get("tempo", {}), d.get("augments", {})
        return cls(
            comp_id=d["comp_id"], name=d.get("name", d["comp_id"]), playstyle=d.get("playstyle", ""),
            carry_type=d.get("carry_type", ""),
            stats=CompStats(float(st.get("pick_rate", 0)), float(st.get("avg_placement", 4.5)),
                            float(st.get("top4_rate", 0.5)), int(st.get("games", 0) or 0)),
            level_timings=dict(tempo.get("level_timings", {})), roll_notes=tempo.get("roll_notes", ""),
            units=tuple(Unit.from_dict(u) for u in d.get("units", [])),
            bis_augments=tuple(aug.get("bis_augments", [])), synergy_traits=tuple(aug.get("synergy_traits", [])),
            calib=dict(d.get("calib") or {}),
        )


@dataclass(frozen=True)
class AugmentTag:
    """data/augment_tags.json 的一筆（由 LLM 分類產生）。"""
    id: str
    category: str                   # trait / tempo / item / combat
    comp_style: str = "any"         # fast8 / reroll / any
    carry_type: str = "any"         # AD / AP / tank / any
    traits: tuple[str, ...] = ()
    units: tuple[str, ...] = ()     # 英雄專屬海克斯對應的英雄
    source: str = "llm"             # llm（LLM 分類）/ auto（圖鑑標籤自動推得）

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "AugmentTag":
        return cls(id=d["id"], category=d.get("category", ""), comp_style=d.get("comp_style", "any") or "any",
                   carry_type=d.get("carry_type", "any") or "any", traits=tuple(d.get("traits") or []),
                   units=tuple(d.get("units") or []), source=d.get("source", "llm"))


@dataclass
class MetaDB:
    metadata: dict[str, Any]
    item_recipes: dict[str, tuple[str, str]]
    item_names: dict[str, str]
    comps: list[Comp]
    augment_tags: dict[str, AugmentTag] = field(default_factory=dict)
    augment_tiers: dict[str, str] = field(default_factory=dict)    # id → OP.GG 評級（augment_tiers.json）
    augment_names: dict[str, str] = field(default_factory=dict)    # id → 中文名（augments_all.json）
    unit_pool: dict[int, tuple[int, int]] = field(default_factory=dict)   # 費用階級 → (每隻張數, 免解鎖英雄數)
    calib: dict[str, Any] = field(default_factory=dict)            # 全域校準值（shrink_k、prior_place）

    def name_of(self, item_id: str) -> str:
        return self.item_names.get(item_id, item_id)

    def augment_name_of(self, aug_id: str) -> str:
        return self.augment_names.get(aug_id, aug_id)

    @classmethod
    def from_dict(cls, d: dict[str, Any], augment_tags: list[dict] | None = None) -> "MetaDB":
        return cls(
            metadata=d.get("metadata", {}),
            item_recipes={k: tuple(v) for k, v in d.get("item_recipes", {}).items()},
            item_names=dict(d.get("item_names", {})),
            comps=[Comp.from_dict(c) for c in d.get("comps", [])],
            augment_tags={t["id"]: AugmentTag.from_dict(t) for t in (augment_tags or [])},
            unit_pool={int(k): (int(v["copies"]), int(v["base_units"])) for k, v in (d.get("pool") or {}).items()},
            calib=dict(d.get("calib") or {}),
        )

    @classmethod
    def load(cls, meta_path: str | Path, tags_path: str | Path | None = None,
             tiers_path: str | Path | None = None, augments_path: str | Path | None = None) -> "MetaDB":
        """tags / tiers / augments 檔不存在時略過（對應分數退回中性）。"""
        def read(p):
            return json.loads(Path(p).read_text(encoding="utf-8")) if p and Path(p).exists() else None

        db = cls.from_dict(read(meta_path), read(tags_path))
        tiers = read(tiers_path)
        if tiers:
            db.augment_tiers = dict(tiers.get("tiers", tiers))
        augs = read(augments_path)
        if augs:
            db.augment_names = {a["id"]: a["name"] for a in augs}
            # 沒有 LLM 分類的海克斯，用圖鑑資訊補一份自動標籤（關聯羈絆、英雄專屬、節奏線索）
            for a in augs:
                auto = a.get("auto") or {}
                tag = db.augment_tags.get(a["id"])
                if tag is not None:
                    # 已有 LLM 分類：補上圖鑑的英雄專屬、關聯羈絆；LLM 給 any 時改用遊戲內節奏標籤
                    db.augment_tags[a["id"]] = replace(
                        tag,
                        units=tag.units or tuple(auto.get("units") or []),
                        traits=tuple(dict.fromkeys([*tag.traits, *(a.get("trait_ids") or [])])),
                        comp_style=tag.comp_style if tag.comp_style != "any" else auto.get("comp_style", "any"))
                    continue
                if a.get("trait_ids") or auto.get("units") or auto.get("comp_style", "any") != "any":
                    db.augment_tags[a["id"]] = AugmentTag(
                        id=a["id"], category="auto", comp_style=auto.get("comp_style", "any"),
                        traits=tuple(a.get("trait_ids") or []), units=tuple(auto.get("units") or []), source="auto")
        return db


# ---------------------------------------------------------------- 玩家狀態

@dataclass
class PlayerState:
    loose_components: Counter = field(default_factory=Counter)   # 備戰區散件
    completed_items: list[str] = field(default_factory=list)     # 已合成成裝
    augments: list[str] = field(default_factory=list)            # 已選海克斯（最多 3）
    stage: str | None = None                                      # 例 "3-2"，給 LLM 解說用
    level: int | None = None
    gold: int | None = None
    hp: int | None = None
    units: Counter = field(default_factory=Counter)              # 手上主力英雄張數（2 星 = 3 張）；空 = 沒填
    board: str | None = None                                      # 場上戰力自評：weak / even / strong

    def __post_init__(self) -> None:
        if not isinstance(self.loose_components, Counter):
            self.loose_components = Counter(self.loose_components)
        if not isinstance(self.units, Counter):
            self.units = Counter(self.units)
        if len(self.augments) > 3:
            raise ValueError("海克斯最多 3 個")

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["loose_components"] = dict(self.loose_components)
        d["units"] = {k: v for k, v in self.units.items() if v}
        return d


# ---------------------------------------------------------------- 比對結果

@dataclass
class SlotPlan:
    """某英雄的一個裝備欄位。"""
    item_id: str
    item_name: str
    status: str                     # done（已有成裝）/ slammable（散件齊可合）/ partial / missing
    via_item: str | None = None     # done 時實際使用的成裝（可能是 alt）
    have: list[str] = field(default_factory=list)      # 已分配到的散件
    need: list[str] = field(default_factory=list)      # 還缺的散件


@dataclass
class UnitItemPlan:
    unit_id: str
    name: str
    role: str
    priority: int
    weight: float
    slots: list[SlotPlan]


@dataclass
class CompMatchResult:
    comp_id: str
    name: str
    playstyle: str
    total_score: float
    s_item: float
    s_augment: float
    s_meta: float
    stats: dict[str, float]
    unit_plans: list[UnitItemPlan]
    slammable_now: list[dict[str, Any]]       # [{unit, item_id, item_name, components}]
    missing_components: dict[str, int]        # 選秀／野怪缺件（依優先順序累計）
    missing_order: list[str]                  # 缺件的建議拿取順序
    unused_components: dict[str, int]
    bad_slams: list[str]                      # 不在白名單、不計分的成裝
    surplus_items: list[str]                  # 在白名單但欄位已滿的成裝
    emblem_recs: list[dict[str, Any]]         # 徽章推薦：[{unit, item_id, item_name, status, components}]
    artifact_recs: list[dict[str, Any]]       # 神器推薦：同上（神器不能合成，status 只有 owned / wanted）
    off_plan_specials: list[str]              # 持有但本陣容沒推薦的徽章／神器（不算 Bad Slam）
    augment_notes: list[str]
    contest_warning: bool
    level_timings: dict[str, str]
    roll_notes: str
    reasons: list[str]
    stage_penalty: float = 0.0                # 回合太晚、賭陣時機已過的扣分
    stage_note: str = ""
    # ---- 三段式預估（core/forecast.py）；排名依 expected_placement，越小越好
    expected_placement: float = 4.5           # 預估名次
    strength: float = 4.5                     # 到了多強：收縮後平均名次 − 裝備／海克斯優勢
    base_placement: float = 4.5               # 依樣本數收縮後的平均名次
    p_reach: float | None = None              # 到得了嗎：主力到位率；None = 沒填等級或金幣
    p_reach_ref: float | None = None          # 一般玩家的到位率（同一個模型算的）
    reach_places: float | None = None         # 到位率和一般情況的差距，換算成幾名（正 = 比一般差）
    p_survive: float | None = None            # 撐得到嗎；None = 沒填血量或回合
    late_places: float = 0.0                  # 沒有到位率時，沿用舊回合規則扣的名次
    forecast: dict[str, Any] = field(default_factory=dict)    # {"reach": {...}, "survive": {...}} 明細

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
