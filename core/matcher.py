"""加權契合度計分引擎。

Total = w_item * S_item + w_aug * S_augment + w_meta * S_meta   （各分數 0~100，預設 0.70 / 0.20 / 0.10）

S_item（裝備契合）
  1. 取陣容中有指定 bis_items 的英雄，依 priority 排序，最多 max_item_units 位，
     每位依排名給權重（預設 1.0 / 0.8 / 0.5 / 0.3），每個 bis 裝備是一個「欄位」。
  2. 已合成成裝：命中某英雄 bis → 直接填滿該欄位；命中 alt → 填滿該英雄最後一個空欄位
     （計 alt_credit 分，預設 1.0 = 視同滿足）。成裝「不拆回散件」。
     不在本陣容任何白名單 = Bad Slam，不計分；在白名單但欄位已滿 = 多餘成裝，不計分。
  3. 散件依英雄優先順序分配：先分給「兩個散件都湊得齊」的欄位（可立即合成），
     剩下的再補進半成品欄位。每個散件只會用一次，所以同名散件溢位自然被截斷。
  4. 欄位得分：已有成裝 = 1（alt 為 alt_credit），否則 = 已分配散件數 / 2。
     S_item = Σ(權重 × 欄位得分) / Σ(權重 × 欄位數) × 100

S_augment（海克斯契合）：見 AugmentScorer。沒選海克斯時所有陣容同為 neutral 分，不影響排名。

S_meta（版本強度）：固定區間線性正規化到 0~100，跨日可比：
  平均名次 5.0 → 0 分、3.5 → 100 分；前四率 0.40 → 0 分、0.65 → 100 分；兩者 6:4 加權。
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterable, Protocol

from .models import (AugmentTag, Comp, CompMatchResult, MetaDB, PlayerState, SlotPlan, item_kind,
                     UnitItemPlan)


@dataclass
class ScoringConfig:
    w_item: float = 0.70
    w_augment: float = 0.20
    w_meta: float = 0.10
    max_item_units: int = 4
    rank_weights: tuple[float, ...] = (1.0, 0.8, 0.5, 0.3)
    alt_credit: float = 1.0
    neutral_augment: float = 50.0
    placement_range: tuple[float, float] = (3.5, 5.0)   # (100 分, 0 分)
    top4_range: tuple[float, float] = (0.40, 0.65)      # (0 分, 100 分)
    placement_share: float = 0.6
    contest_threshold: float = 1.3                       # pick_rate（每場使用人數）
    stage_penalty_max: float = 30.0                      # 賭陣時機完全過了扣幾分（總分 0~100）
    # 賭陣（playstyle 含 lvl N）開始變晚 → 完全過時的回合（4-1 記成 4.1）
    reroll_windows: dict = field(default_factory=lambda: {5: (3.5, 4.1), 6: (4.1, 4.5), 7: (4.5, 5.1)})


TIER_POINTS = {"OP": 100.0, "S": 90.0, "A": 75.0, "B": 55.0, "C": 35.0, "D": 20.0}   # OP.GG 海克斯評級 → 強度分


def _clip01(x: float) -> float:
    return max(0.0, min(1.0, x))


# ====================================================================== S_meta

def score_meta(comp: Comp, cfg: ScoringConfig) -> float:
    best, worst = cfg.placement_range
    p = _clip01((worst - comp.stats.avg_placement) / (worst - best))
    lo, hi = cfg.top4_range
    t = _clip01((comp.stats.top4_rate - lo) / (hi - lo))
    return round(100 * (cfg.placement_share * p + (1 - cfg.placement_share) * t), 2)


# ====================================================================== S_augment

class AugmentScorer(Protocol):
    def score(self, comp: Comp, augments: list[str]) -> tuple[float, list[str]]: ...


@dataclass
class TagAugmentScorer:
    """依 augment_tags.json 的分類比對陣容。沒有標籤的海克斯給中性分。

    單一海克斯：
      - 在陣容 bis_augments 內 → 100
      - 有標籤時，逐項比對「有表態」的維度並取平均：
          traits    : 與陣容 synergy_traits 有交集 100，否則 0（別家羈絆的強化）
          comp_style: fast8/reroll 與陣容節奏相同 100，否則 20
          carry_type: AD/AP/tank 與陣容主 C 類型相同 100，否則 20
        都是 any（泛用型）→ generic_score
      - 沒標籤 → neutral
      - 有 OP.GG 評級（augment_tiers.json）時，再與強度混合：
          分數 = fit_share × 契合分 + (1 − fit_share) × tier_points[評級]
        bis_augments 仍固定 100。
    陣容分數 = 已選海克斯的平均。
    """
    tags: dict[str, AugmentTag] = field(default_factory=dict)
    neutral: float = 50.0
    generic_score: float = 60.0
    mismatch_score: float = 20.0
    name_of: Any = None   # 可選：id → 中文名
    tiers: dict[str, str] = field(default_factory=dict)   # id → OP.GG 評級
    tier_points: dict[str, float] = field(default_factory=lambda: dict(TIER_POINTS))
    fit_share: float = 0.7

    def _with_tier(self, aid: str, fit: float, note: str) -> tuple[float, str]:
        tier = self.tiers.get(aid)
        if tier is None or tier not in self.tier_points:
            return fit, note
        score = self.fit_share * fit + (1 - self.fit_share) * self.tier_points[tier]
        return round(score, 2), f"{note}（OP.GG {tier} 級）"

    def _n(self, aid: str) -> str:
        return self.name_of(aid) if self.name_of else aid

    def score_one(self, comp: Comp, aid: str) -> tuple[float, str]:
        if aid in comp.bis_augments:
            return 100.0, f"{self._n(aid)}：本陣容推薦海克斯"
        fit, note = self._fit(comp, aid)
        return self._with_tier(aid, fit, note)

    def _fit(self, comp: Comp, aid: str) -> tuple[float, str]:
        tag = self.tags.get(aid)
        if tag is None:
            return self.neutral, f"{self._n(aid)}：尚無分類，給中性分"
        parts, notes = [], []
        if tag.units:
            hit = bool(set(tag.units) & {u.unit_id for u in comp.units})
            parts.append(100.0 if hit else 0.0)
            notes.append("專屬英雄在陣中" if hit else "專屬英雄不在陣中")
        if tag.traits:
            hit = bool(set(tag.traits) & set(comp.synergy_traits))
            parts.append(100.0 if hit else 0.0)
            notes.append("羈絆相符" if hit else "羈絆不相符")
        if tag.comp_style not in ("any", ""):
            hit = tag.comp_style == comp.style
            parts.append(100.0 if hit else self.mismatch_score)
            notes.append(f"節奏{'相符' if hit else '不符'}({tag.comp_style})")
        if tag.carry_type not in ("any", ""):
            hit = tag.carry_type.lower() == comp.carry_type.lower()
            parts.append(100.0 if hit else self.mismatch_score)
            notes.append(f"主C類型{'相符' if hit else '不符'}({tag.carry_type})")
        if not parts:
            return self.generic_score, f"{self._n(aid)}：泛用型"
        return sum(parts) / len(parts), f"{self._n(aid)}：" + "、".join(notes)

    def score(self, comp: Comp, augments: list[str]) -> tuple[float, list[str]]:
        if not augments:
            return self.neutral, []
        res = [self.score_one(comp, a) for a in augments]
        return round(sum(s for s, _ in res) / len(res), 2), [n for _, n in res]


# ====================================================================== S_item

@dataclass
class _Slot:
    unit_idx: int
    item_id: str
    recipe: tuple[str, ...]
    filled_by: str | None = None
    credit: float = 0.0
    have: list[str] = field(default_factory=list)

    def value(self) -> float:
        if self.filled_by:
            return self.credit
        return min(len(self.have), len(self.recipe)) / max(len(self.recipe), 1)


def _need_of(slot: _Slot) -> list[str]:
    left = Counter(slot.recipe)
    left.subtract(slot.have)
    out: list[str] = []
    for c, n in left.items():
        out += [c] * max(n, 0)
    # 保持配方順序
    return sorted(out, key=list(slot.recipe).index)


def score_items(comp: Comp, state: PlayerState, db: MetaDB, cfg: ScoringConfig) -> dict[str, Any]:
    units = comp.item_units()[: cfg.max_item_units]
    weights = [cfg.rank_weights[min(i, len(cfg.rank_weights) - 1)] for i in range(len(units))]
    slots: list[_Slot] = [
        _Slot(i, it, tuple(db.item_recipes.get(it, ())))
        for i, u in enumerate(units) for it in u.bis_items
    ]

    # --- 1. 成裝：bis 精準命中 → alt 命中 → 多餘 / Bad Slam（徽章、神器另外處理，見 special_recs）
    remaining = [i for i in state.completed_items if item_kind(i) == "normal"]
    for pass_alt in (False, True):
        left = []
        for item in remaining:
            target = None
            for s in slots:
                if s.filled_by:
                    continue
                u = units[s.unit_idx]
                if not pass_alt and s.item_id == item:
                    target = s
                    break
                if pass_alt and item in u.alt_items:
                    # 填該英雄最後一個空欄位
                    cands = [x for x in slots if x.unit_idx == s.unit_idx and not x.filled_by]
                    target = cands[-1]
                    break
            if target:
                target.filled_by = item
                target.credit = 1.0 if not pass_alt else cfg.alt_credit
            else:
                left.append(item)
        remaining = left
    whitelist = {it for u in comp.units for it in (*u.bis_items, *u.alt_items)}
    surplus = [i for i in remaining if i in whitelist]
    bad_slams = [i for i in remaining if i not in whitelist]

    # --- 2. 散件分配：先完整可合成，再補半成品
    pool = Counter(state.loose_components)
    open_slots = [s for s in slots if not s.filled_by and s.recipe]
    for s in open_slots:
        need = Counter(s.recipe)
        if all(pool[c] >= n for c, n in need.items()):
            pool.subtract(need)
            s.have = list(s.recipe)
    free = +pool          # 只扣掉「整件可合」後剩下的散件：半成品還沒真的合，徽章可以先拿去用
    for s in open_slots:
        for c in _need_of(s):
            if pool[c] > 0:
                pool[c] -= 1
                s.have.append(c)

    # --- 3. 計分與輸出
    total_w = sum(weights[s.unit_idx] for s in slots)
    got = sum(weights[s.unit_idx] * s.value() for s in slots)
    s_item = round(100 * got / total_w, 2) if total_w else 0.0

    plans, slammable, missing, order = [], [], Counter(), []
    for i, u in enumerate(units):
        sps = []
        for s in (x for x in slots if x.unit_idx == i):
            if s.filled_by:
                st = "done"
            elif not s.recipe:
                st = "missing"
            elif len(s.have) >= len(s.recipe):
                st = "slammable"
                slammable.append({"unit": u.name, "unit_id": u.unit_id, "item_id": s.item_id,
                                  "item_name": db.name_of(s.item_id), "components": list(s.recipe)})
            elif s.have:
                st = "partial"
            else:
                st = "missing"
            need = [] if s.filled_by else (_need_of(s) if s.recipe else [s.item_id])
            for c in need:
                missing[c] += 1
                if c not in order:
                    order.append(c)
            sps.append(SlotPlan(s.item_id, db.name_of(s.item_id), st, s.filled_by,
                                list(s.have) if not s.filled_by else [], need))
        plans.append(UnitItemPlan(u.unit_id, u.name, u.role, u.priority, weights[i], sps))

    return dict(s_item=s_item, unit_plans=plans, slammable=slammable, missing=dict(missing),
                missing_order=order, unused={k: v for k, v in pool.items() if v > 0}, free=dict(free),
                bad_slams=bad_slams, surplus=surplus)


# ====================================================================== 徽章 / 神器（分開推薦）

def special_recs(comp: Comp, state: PlayerState, db: MetaDB, leftover: Counter) -> dict[str, Any]:
    """徽章、神器不佔一般裝備欄位，也不計入 S_item，只列出推薦與目前狀態。

    status：owned（已持有）/ craftable（扣掉一般裝備「整件可合」用掉的散件後，剩下的就能合）/ need（缺散件）/
            wanted（神器，只能靠事件取得）。只分到半成品的散件不算佔用，徽章可以先拿去合。
    """
    owned = Counter(i for i in state.completed_items if item_kind(i) != "normal")
    pool = Counter(leftover)
    out: dict[str, list[dict[str, Any]]] = {"emblem": [], "artifact": []}
    recommended = set()
    for u in comp.special_units():
        for kind, ids in (("emblem", u.emblem_items), ("artifact", u.artifact_items)):
            for it in ids:
                recommended.add(it)
                recipe = list(db.item_recipes.get(it, ()))
                need: list[str] = []
                if owned[it] > 0:
                    owned[it] -= 1
                    status = "owned"
                elif kind == "artifact" or not recipe:
                    status = "wanted"
                elif all(pool[c] >= n for c, n in Counter(recipe).items()):
                    pool.subtract(Counter(recipe))
                    status = "craftable"
                else:
                    status = "need"
                    need = [c for c, n in Counter(recipe).items() for _ in range(max(n - pool[c], 0))]
                out[kind].append({"unit": u.name, "unit_id": u.unit_id, "item_id": it, "item_name": db.name_of(it),
                                  "status": status, "components": recipe, "need": need})
    off_plan = [i for i, n in owned.items() for _ in range(n) if i not in recommended]
    return {"emblem": out["emblem"], "artifact": out["artifact"], "off_plan": off_plan}


# ====================================================================== 回合時機

REROLL_COST = {5: "1 費", 6: "2 費", 7: "3 費"}


def parse_stage(stage: str | None) -> float | None:
    """'4-2' → 4.2；格式不對回 None。"""
    m = re.fullmatch(r"\s*([1-7])\s*[-－.]\s*([1-7])\s*", stage or "")
    return int(m.group(1)) + int(m.group(2)) / 10 if m else None


def stage_penalty(comp: Comp, stage: str | None, cfg: ScoringConfig) -> tuple[float, str]:
    """賭陣在對應回合 D 牌；過了那個時間點還推薦就不合理（除非已經有 2 星主力，系統目前不知道場上英雄）。"""
    st = parse_stage(stage)
    m = re.search(r"lvl\s*(\d)", comp.playstyle.lower())
    if st is None or not m or int(m.group(1)) not in cfg.reroll_windows:
        return 0.0, ""
    lvl = int(m.group(1))
    start, full = cfg.reroll_windows[lvl]
    if st < start:
        return 0.0, ""
    frac = min(1.0, (st - start) / (full - start)) if full > start else 1.0
    pen = round(cfg.stage_penalty_max * max(frac, 0.3), 2)
    return pen, f"{REROLL_COST[lvl]}賭陣時機已過（{stage}），除非場上已有 2 星主力，否則別轉"


# ====================================================================== 總分

def match_comp(comp: Comp, state: PlayerState, db: MetaDB, cfg: ScoringConfig | None = None,
               aug_scorer: AugmentScorer | None = None) -> CompMatchResult:
    cfg = cfg or ScoringConfig()
    aug_scorer = aug_scorer or TagAugmentScorer(db.augment_tags, neutral=cfg.neutral_augment,
                                                tiers=db.augment_tiers, name_of=db.augment_name_of)
    it = score_items(comp, state, db, cfg)
    s_aug, aug_notes = aug_scorer.score(comp, state.augments)
    sp = special_recs(comp, state, db, Counter(it["free"]))
    s_meta = score_meta(comp, cfg)
    pen, stage_note = stage_penalty(comp, state.stage, cfg)
    total = round(cfg.w_item * it["s_item"] + cfg.w_augment * s_aug + cfg.w_meta * s_meta - pen, 2)
    contest = comp.stats.pick_rate > cfg.contest_threshold

    reasons: list[str] = []
    for p in it["unit_plans"]:
        done = [s.item_name if s.via_item in (None, s.item_id) else f"{db.name_of(s.via_item)}（代替{s.item_name}）"
                for s in p.slots if s.status == "done"]
        if done:
            reasons.append(f"{p.name}（{p.role}）已有：{'、'.join(done)}")
    for s in it["slammable"]:
        reasons.append(f"可立即合成：{s['item_name']} 給 {s['unit']}")
    zh = {"owned": "已持有", "craftable": "可立即合成"}
    for kind, label in (("emblem", "徽章"), ("artifact", "神器")):
        for r in sp[kind]:
            if r["status"] in zh:
                reasons.append(f"{label}{zh[r['status']]}：{r['item_name']} 給 {r['unit']}")
    if it["bad_slams"]:
        reasons.append("不在本陣容白名單、不計分的成裝：" + "、".join(db.name_of(x) for x in it["bad_slams"]))
    if stage_note:
        reasons.append(stage_note)
    if contest:
        reasons.append(f"高同行警示：平均每場 {comp.stats.pick_rate} 人使用，建議提前半階段（如 4-1）開始刷牌")

    return CompMatchResult(
        comp_id=comp.comp_id, name=comp.name, playstyle=comp.playstyle, total_score=total,
        s_item=it["s_item"], s_augment=s_aug, s_meta=s_meta,
        stats=dict(pick_rate=comp.stats.pick_rate, avg_placement=comp.stats.avg_placement,
                   top4_rate=comp.stats.top4_rate),
        unit_plans=it["unit_plans"], slammable_now=it["slammable"], missing_components=it["missing"],
        missing_order=it["missing_order"], unused_components=it["unused"], bad_slams=it["bad_slams"],
        surplus_items=it["surplus"], emblem_recs=sp["emblem"], artifact_recs=sp["artifact"],
        off_plan_specials=sp["off_plan"], augment_notes=aug_notes, contest_warning=contest,
        level_timings=dict(comp.level_timings), roll_notes=comp.roll_notes, reasons=reasons,
        stage_penalty=pen, stage_note=stage_note,
    )


def rank_comps(db: MetaDB, state: PlayerState, cfg: ScoringConfig | None = None,
               aug_scorer: AugmentScorer | None = None) -> list[CompMatchResult]:
    res = [match_comp(c, state, db, cfg, aug_scorer) for c in db.comps]
    return sorted(res, key=lambda r: (r.total_score, r.s_meta), reverse=True)


STATUS_ZH = {"owned": "已持有", "craftable": "可立即合成", "need": "缺散件", "wanted": "可遇不可求"}


def to_llm_context(db: MetaDB, state: PlayerState, results: Iterable[CompMatchResult],
                   top_n: int = 3) -> dict[str, Any]:
    """組成給 LLM 教練的精簡結構（之後可直接 json.dumps 放進提示詞）。

    陣容英雄（units）與主力出裝（core_items）也放進來：AI 講到這些時才有依據，幻覺檢查也不會誤判。
    """
    name = db.name_of
    top = list(results)[:top_n]
    comps = {c.comp_id: c for c in db.comps}
    role_zh = {"carry": "主C", "secondary_carry": "副C", "tank": "坦", "flex": "掛件"}

    def units_of(r: CompMatchResult) -> list[str]:
        c = comps.get(r.comp_id)
        return [f"{u.name}（{role_zh.get(u.role, u.role)}）" for u in c.units] if c else []

    return {
        "player": {**state.to_dict(),
                   "loose_components_zh": {name(k): v for k, v in state.loose_components.items() if v},
                   "completed_items_zh": [name(i) for i in state.completed_items],
                   "augments_zh": [db.augment_name_of(a) for a in state.augments]},
        "recommendations": [{
            "rank": i + 1, "comp": r.name, "playstyle": r.playstyle, "score": r.total_score,
            "units": units_of(r),
            "core_items": {p.name: [s.item_name for s in p.slots] for p in r.unit_plans},
            "breakdown": {"item": r.s_item, "augment": r.s_augment, "meta": r.s_meta},
            "slammable_now": [f"{s['item_name']}→{s['unit']}" for s in r.slammable_now],
            "missing_components": {name(k): v for k, v in r.missing_components.items()},
            "bad_slams": [name(x) for x in r.bad_slams],
            "emblems": [f"{x['item_name']}→{x['unit']}（{STATUS_ZH[x['status']]}）" for x in r.emblem_recs],
            "artifacts": [f"{x['item_name']}→{x['unit']}（{STATUS_ZH[x['status']]}）" for x in r.artifact_recs],
            "level_timings": r.level_timings, "roll_notes": r.roll_notes,
            "contest_warning": r.contest_warning, "stage_note": r.stage_note, "reasons": r.reasons,
            "augment_notes": r.augment_notes,
        } for i, r in enumerate(top)],
    }
