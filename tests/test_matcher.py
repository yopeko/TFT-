"""core/matcher.py 單元測試：python -m pytest -q"""
import json
from collections import Counter
from pathlib import Path

import pytest

from core.matcher import ScoringConfig, TagAugmentScorer, match_comp, rank_comps, score_meta, to_llm_context
from core.models import MetaDB, PlayerState

ROOT = Path(__file__).resolve().parents[1]
I = lambda s: "DA_" + s                 # Set 19 成裝 ID（MetaTFT 圖鑑格式）
C = lambda s: "DA_Component_" + s       # Set 19 散件 ID
BF, BOW, ROD, TEAR = C("BFSword"), C("RecurveBow"), C("NeedlesslyLargeRod"), C("TearOfTheGoddess")
VEST, CLOAK, BELT, GLOVES = C("ChainVest"), C("NegatronCloak"), C("GiantsBelt"), C("SparringGloves")
SPAT, PAN = C("Spatula"), C("FryingPan")


def mini_db(**comp_over):
    """一套最小陣容：主 C 要 IE + LW（各 2 散件），主坦要 石像鬼。"""
    comp = {
        "comp_id": "t1", "name": "測試", "playstyle": "Fast 8", "carry_type": "AD",
        "stats": {"pick_rate": 0.5, "avg_placement": 4.25, "top4_rate": 0.525},
        "units": [
            {"unit_id": "C", "name": "主C", "cost": 4, "role": "carry", "priority": 1,
             "bis_items": [I("InfinityEdge"), I("LastWhisper")], "alt_items": [I("GuardianAngel")]},
            {"unit_id": "T", "name": "主坦", "cost": 4, "role": "tank", "priority": 2,
             "bis_items": [I("GargoyleStoneplate")], "alt_items": [I("WarmogsArmor")]},
        ],
        "augments": {"bis_augments": ["AUG_BIS"], "synergy_traits": ["TRAIT_A"]},
    }
    comp.update(comp_over)
    return MetaDB.from_dict({
        "item_recipes": {
            I("InfinityEdge"): [BF, GLOVES], I("LastWhisper"): [BOW, GLOVES], I("GuardianAngel"): [BF, VEST],
            I("GargoyleStoneplate"): [VEST, CLOAK], I("WarmogsArmor"): [BELT, BELT], I("Deathblade"): [BF, BF],
        },
        "comps": [comp],
    })


CFG = ScoringConfig(rank_weights=(1.0, 1.0))   # 等權重，方便手算


def run(state, db=None, cfg=CFG, **kw):
    db = db or mini_db()
    return match_comp(db.comps[0], state, db, cfg, **kw)


# ------------------------------------------------------------ 散件與截斷

def test_empty_state_scores_zero_items():
    r = run(PlayerState())
    assert r.s_item == 0
    assert r.missing_components == {BF: 1, GLOVES: 2, BOW: 1, VEST: 1, CLOAK: 1}


def test_full_components_scores_100_and_all_slammable():
    st = PlayerState(Counter({BF: 1, GLOVES: 2, BOW: 1, VEST: 1, CLOAK: 1}))
    r = run(st)
    assert r.s_item == 100
    assert {s["item_id"] for s in r.slammable_now} == {I("InfinityEdge"), I("LastWhisper"), I("GargoyleStoneplate")}
    assert r.missing_components == {}


def test_duplicate_component_overflow_is_truncated():
    """5 把大劍只有 1 把有用，不能灌水。"""
    r = run(PlayerState(Counter({BF: 5})))
    assert r.s_item == pytest.approx(100 * 0.5 / 3, abs=0.01)
    assert r.unused_components == {BF: 4}


def test_complete_items_preferred_over_partials():
    """1 拳套 + 1 大劍 + 1 弓：先湊滿 IE，而不是 IE/LW 各分一半。"""
    r = run(PlayerState(Counter({BF: 1, GLOVES: 1, BOW: 1})))
    assert [s["item_id"] for s in r.slammable_now] == [I("InfinityEdge")]
    lw = r.unit_plans[0].slots[1]
    assert lw.status == "partial" and lw.have == [BOW] and lw.need == [GLOVES]


def test_priority_carry_gets_components_first():
    """散件不夠兩邊時，主 C 先拿。"""
    db = mini_db(units=[
        {"unit_id": "C", "name": "主C", "role": "carry", "priority": 1, "bis_items": [I("Deathblade")]},
        {"unit_id": "T", "name": "副C", "role": "carry", "priority": 2, "bis_items": [I("Deathblade")]},
    ])
    r = run(PlayerState(Counter({BF: 2})), db=db)
    assert r.unit_plans[0].slots[0].status == "slammable"
    assert r.unit_plans[1].slots[0].status == "missing"


# ------------------------------------------------------------ 成裝 / Bad Slam

def test_bis_completed_item_fills_slot_without_decomposing():
    r = run(PlayerState(completed_items=[I("InfinityEdge")]))
    slot = r.unit_plans[0].slots[0]
    assert slot.status == "done" and slot.via_item == I("InfinityEdge")
    assert r.s_item == pytest.approx(100 / 3, abs=0.01)
    assert BF not in r.missing_components   # IE 已滿足，不再缺大劍


def test_alt_completed_item_counts_as_satisfied():
    r = run(PlayerState(completed_items=[I("GuardianAngel")]))
    plan = r.unit_plans[0]
    assert [s.status for s in plan.slots] == ["missing", "done"]   # 填最後一個空欄位
    assert plan.slots[1].via_item == I("GuardianAngel")
    assert r.s_item == pytest.approx(100 / 3, abs=0.01)


def test_alt_credit_configurable():
    cfg = ScoringConfig(rank_weights=(1.0, 1.0), alt_credit=0.5)
    r = run(PlayerState(completed_items=[I("WarmogsArmor")]), cfg=cfg)
    assert r.s_item == pytest.approx(100 * 0.5 / 3, abs=0.01)


def test_bad_slam_is_isolated_and_not_counted():
    r = run(PlayerState(completed_items=[I("Deathblade")]))
    assert r.bad_slams == [I("Deathblade")]
    assert r.s_item == 0
    assert BF in r.missing_components        # 沒有被拆回散件抵充


def test_surplus_whitelisted_item_not_double_counted():
    r = run(PlayerState(completed_items=[I("InfinityEdge"), I("InfinityEdge")]))
    assert r.surplus_items == [I("InfinityEdge")]
    assert r.s_item == pytest.approx(100 / 3, abs=0.01)


def test_spatula_and_pan_are_valid_components():
    db = mini_db(units=[{"unit_id": "C", "name": "主C", "role": "carry", "priority": 1,
                         "bis_items": [I("TacticiansRing")]}])
    db.item_recipes[I("TacticiansRing")] = (SPAT, PAN)
    r = run(PlayerState(Counter({SPAT: 1, PAN: 1})), db=db)
    assert r.s_item == 100 and r.slammable_now[0]["item_id"] == I("TacticiansRing")


def test_priority_weighting():
    """預設權重 1.0/0.8：主 C 的一件裝備比主坦的一件值錢。"""
    cfg = ScoringConfig()
    carry = run(PlayerState(completed_items=[I("InfinityEdge")]), cfg=cfg).s_item
    tank = run(PlayerState(completed_items=[I("GargoyleStoneplate")]), cfg=cfg).s_item
    assert carry > tank
    assert carry == pytest.approx(100 * 1.0 / 2.8, abs=0.01)


def test_max_item_units_limits_slots():
    cfg = ScoringConfig(max_item_units=1)
    r = run(PlayerState(completed_items=[I("InfinityEdge")]), cfg=cfg)
    assert len(r.unit_plans) == 1 and r.s_item == 50
    # 不在計分範圍但在白名單的成裝算多餘，不算 Bad Slam
    r2 = run(PlayerState(completed_items=[I("GargoyleStoneplate")]), cfg=cfg)
    assert r2.bad_slams == [] and r2.surplus_items == [I("GargoyleStoneplate")]


# ------------------------------------------------------------ 海克斯

def test_no_augments_gives_neutral():
    assert run(PlayerState()).s_augment == 50


def test_bis_augment_scores_100():
    assert run(PlayerState(augments=["AUG_BIS"])).s_augment == 100


def test_tag_scoring_trait_style_carry():
    db = MetaDB.from_dict({**{"comps": []}}, augment_tags=[
        {"id": "A_TRAIT", "category": "trait", "traits": ["TRAIT_A"]},
        {"id": "B_TRAIT", "category": "trait", "traits": ["TRAIT_B"]},
        {"id": "REROLL", "category": "tempo", "comp_style": "reroll"},
        {"id": "AD", "category": "combat", "carry_type": "AD"},
        {"id": "GENERIC", "category": "item"},
    ])
    scorer = TagAugmentScorer(db.augment_tags)
    comp = mini_db().comps[0]   # Fast 8, AD, TRAIT_A
    assert scorer.score_one(comp, "A_TRAIT")[0] == 100
    assert scorer.score_one(comp, "B_TRAIT")[0] == 0
    assert scorer.score_one(comp, "REROLL")[0] == 20
    assert scorer.score_one(comp, "AD")[0] == 100
    assert scorer.score_one(comp, "GENERIC")[0] == 60
    assert scorer.score_one(comp, "UNKNOWN")[0] == 50
    assert scorer.score(comp, ["A_TRAIT", "REROLL"])[0] == 60


def test_opgg_tier_blends_with_fit():
    comp = mini_db().comps[0]
    scorer = TagAugmentScorer({}, tiers={"STRONG": "S", "WEAK": "C", "AUG_BIS": "C"})
    assert scorer.score_one(comp, "STRONG")[0] == pytest.approx(0.7 * 50 + 0.3 * 90)
    assert scorer.score_one(comp, "WEAK")[0] == pytest.approx(0.7 * 50 + 0.3 * 35)
    assert "OP.GG S 級" in scorer.score_one(comp, "STRONG")[1]
    assert scorer.score_one(comp, "AUG_BIS")[0] == 100          # 推薦海克斯不受評級影響
    assert scorer.score_one(comp, "NO_TIER")[0] == 50


def test_too_many_augments_rejected():
    with pytest.raises(ValueError):
        PlayerState(augments=["a", "b", "c", "d"])


# ------------------------------------------------------------ S_meta / 總分 / 警示

def test_meta_normalized_0_100():
    cfg = ScoringConfig()
    c = mini_db().comps[0]       # 4.25 / 0.525 → 正好中間
    assert score_meta(c, cfg) == 50
    best = mini_db(stats={"pick_rate": 0, "avg_placement": 3.0, "top4_rate": 0.9}).comps[0]
    worst = mini_db(stats={"pick_rate": 0, "avg_placement": 6.0, "top4_rate": 0.1}).comps[0]
    assert score_meta(best, cfg) == 100 and score_meta(worst, cfg) == 0


def test_total_is_weighted_sum():
    r = run(PlayerState(Counter({BF: 1, GLOVES: 2, BOW: 1, VEST: 1, CLOAK: 1})))
    assert r.total_score == pytest.approx(0.7 * 100 + 0.2 * 50 + 0.1 * 50)


def test_contest_warning():
    assert not run(PlayerState()).contest_warning
    db = mini_db(stats={"pick_rate": 1.35, "avg_placement": 4.0, "top4_rate": 0.55})
    r = run(PlayerState(), db=db)
    assert r.contest_warning and any("高同行" in x for x in r.reasons)


# ------------------------------------------------------------ 真實 Mock 檔

@pytest.fixture(scope="module")
def real_db():
    return MetaDB.load(ROOT / "data/mock_meta.json")   # 固定的 Mock；daily_meta.json 是每天變動的真實資料


def test_mock_meta_integrity(real_db):
    assert len(real_db.comps) == 5
    comps_set = set(json.loads((ROOT / "data/mock_meta.json").read_text(encoding="utf-8"))["components"])
    assert {BF, BOW, ROD, TEAR, VEST, CLOAK, BELT, GLOVES, SPAT, PAN} <= comps_set
    for c in real_db.comps:
        for u in c.units:
            for it in (*u.bis_items, *u.alt_items):
                assert it in real_db.item_recipes, it
    for rec in real_db.item_recipes.values():
        assert len(rec) == 2 and set(rec) <= comps_set


def test_rank_prefers_comp_matching_items(real_db):
    """拿著 AP 裝（鬼索 + 珠光散件）時，AP 主 C 的希格斯應排第一。"""
    st = PlayerState(Counter({ROD: 1, GLOVES: 1}), completed_items=[I("GuinsoosRageblade")])
    res = rank_comps(real_db, st)
    assert res[0].comp_id == "comp_02"
    assert res == sorted(res, key=lambda r: r.total_score, reverse=True)


def test_llm_context_is_json_serializable(real_db):
    st = PlayerState(Counter({BF: 1, GLOVES: 1}), stage="3-2", level=6)
    ctx = to_llm_context(real_db, st, rank_comps(real_db, st), top_n=3)
    s = json.dumps(ctx, ensure_ascii=False)
    assert len(ctx["recommendations"]) == 3 and "無盡之刃" in s


# ------------------------------------------------------------ 徽章 / 神器分開推薦

def special_db():
    comp = {
        "comp_id": "t2", "name": "徽章測試", "playstyle": "Fast 8", "carry_type": "AD",
        "stats": {"pick_rate": 0.5, "avg_placement": 4.25, "top4_rate": 0.525},
        "units": [{"unit_id": "C", "name": "主C", "cost": 4, "role": "carry", "priority": 1,
                   "bis_items": [I("InfinityEdge")], "emblem_items": [I("Mosher19_Emblem")],
                   "artifact_items": [I("Artifact_GoldCollector")]}],
        "augments": {},
    }
    return MetaDB.from_dict({"item_recipes": {I("InfinityEdge"): [BF, GLOVES], I("Mosher19_Emblem"): [PAN, CLOAK]},
                             "comps": [comp]})


def test_emblem_and_artifact_recommended_separately():
    db = special_db()
    r = match_comp(db.comps[0], PlayerState(Counter({BF: 1, GLOVES: 1, PAN: 1, CLOAK: 1})), db, CFG)
    assert r.s_item == 100                                  # 徽章／神器不佔一般裝備欄位
    assert [(x["item_id"], x["status"]) for x in r.emblem_recs] == [(I("Mosher19_Emblem"), "craftable")]
    assert [(x["item_id"], x["status"]) for x in r.artifact_recs] == [(I("Artifact_GoldCollector"), "wanted")]


def test_emblem_uses_only_leftover_components():
    db = special_db()
    r = match_comp(db.comps[0], PlayerState(Counter({BF: 1, GLOVES: 1, PAN: 1})), db, CFG)
    assert r.emblem_recs[0]["status"] == "need" and r.emblem_recs[0]["need"] == [CLOAK]


def test_owned_specials_not_bad_slams():
    db = special_db()
    st = PlayerState(completed_items=[I("Artifact_GoldCollector"), I("Pentakill19_Emblem")])
    r = match_comp(db.comps[0], st, db, CFG)
    assert r.artifact_recs[0]["status"] == "owned"
    assert r.bad_slams == [] and r.off_plan_specials == [I("Pentakill19_Emblem")]
    assert any("神器已持有" in x for x in r.reasons)
    ctx = to_llm_context(db, st, [r])
    assert ctx["recommendations"][0]["artifacts"] == [f"{I('Artifact_GoldCollector')}→主C（已持有）"]


def test_auto_tags_from_lookup(tmp_path):
    """沒有 LLM 分類時，用圖鑑的關聯羈絆／英雄專屬／節奏線索自動比對。"""
    meta = tmp_path / "meta.json"
    meta.write_text(json.dumps({"comps": [{
        "comp_id": "t", "name": "t", "playstyle": "Reroll (lvl 6)", "carry_type": "AD",
        "units": [{"unit_id": "DA_Sett19", "name": "瑟特"}], "augments": {"synergy_traits": ["DA_Jazz19"]}}]}),
        encoding="utf-8")
    augs = tmp_path / "augs.json"
    augs.write_text(json.dumps([
        {"id": "HERO", "name": "h", "trait_ids": [], "auto": {"comp_style": "any", "units": ["DA_Sett19"]}},
        {"id": "HERO_X", "name": "x", "trait_ids": [], "auto": {"comp_style": "any", "units": ["DA_Annie19"]}},
        {"id": "JAZZ", "name": "j", "trait_ids": ["DA_Jazz19"], "auto": {"comp_style": "any", "units": []}},
        {"id": "XP", "name": "xp", "trait_ids": [], "auto": {"comp_style": "fast8", "units": []}},
        {"id": "PLAIN", "name": "p", "trait_ids": [], "auto": {"comp_style": "any", "units": []}},
    ]), encoding="utf-8")
    db = MetaDB.load(meta, None, None, augs)
    assert set(db.augment_tags) == {"HERO", "HERO_X", "JAZZ", "XP"}
    sc = TagAugmentScorer(db.augment_tags)
    comp = db.comps[0]
    assert sc.score_one(comp, "HERO")[0] == 100 and sc.score_one(comp, "HERO_X")[0] == 0
    assert sc.score_one(comp, "JAZZ")[0] == 100 and sc.score_one(comp, "XP")[0] == 20
    assert sc.score_one(comp, "PLAIN")[0] == 50


def test_alt_item_reason_names_actual_item():
    """拿替代裝時，說明要寫實際那件（代替 BiS），不能寫成 BiS 本身。"""
    r = run(PlayerState(completed_items=[I("GuardianAngel")]))
    assert any("GuardianAngel" in x and "代替" in x for x in r.reasons)
    assert not any(x.endswith(f"已有：{I('LastWhisper')}") for x in r.reasons)


def test_emblem_can_use_components_only_assigned_to_partials():
    """半成品還沒真的合，散件可以先拿去合徽章。"""
    comp = {"comp_id": "t3", "name": "徽章半成品", "playstyle": "Fast 8", "carry_type": "AD",
            "stats": {"pick_rate": 0.5, "avg_placement": 4.25, "top4_rate": 0.525},
            "units": [{"unit_id": "C", "name": "主C", "cost": 4, "role": "carry", "priority": 1,
                       "bis_items": [I("DragonsClaw")], "emblem_items": [I("Mosher19_Emblem")]}],
            "augments": {}}
    db = MetaDB.from_dict({"item_recipes": {I("DragonsClaw"): [CLOAK, CLOAK], I("Mosher19_Emblem"): [PAN, CLOAK]},
                           "comps": [comp]})
    r = match_comp(db.comps[0], PlayerState(Counter({PAN: 1, CLOAK: 1})), db, CFG)
    assert r.emblem_recs[0]["status"] == "craftable"


def test_llm_tags_keep_auto_hero_and_traits(tmp_path):
    """有 LLM 分類時，仍保留圖鑑的英雄專屬、關聯羈絆；LLM 給 any 的節奏改用遊戲內標籤。"""
    meta = tmp_path / "meta.json"
    meta.write_text(json.dumps({"comps": []}), encoding="utf-8")
    augs = tmp_path / "augs.json"
    augs.write_text(json.dumps([
        {"id": "HERO", "name": "h", "trait_ids": ["DA_Jazz19"], "auto": {"comp_style": "reroll", "units": ["DA_Sett19"]}},
    ]), encoding="utf-8")
    tags = tmp_path / "tags.json"
    tags.write_text(json.dumps([{"id": "HERO", "category": "combat", "comp_style": "any", "carry_type": "AD",
                                 "traits": []}]), encoding="utf-8")
    t = MetaDB.load(meta, tags, None, augs).augment_tags["HERO"]
    assert (t.source, t.carry_type, t.units, t.traits, t.comp_style) == \
        ("llm", "AD", ("DA_Sett19",), ("DA_Jazz19",), "reroll")


def test_stage_penalizes_late_reroll():
    from core.matcher import parse_stage, stage_penalty
    from core.models import Comp
    assert parse_stage("4-2") == 4.2 and parse_stage("abc") is None and parse_stage(None) is None
    mk = lambda ps: Comp.from_dict({"comp_id": "x", "name": "x", "playstyle": ps, "units": []})
    assert stage_penalty(mk("Reroll (lvl 5)"), "3-2", CFG)[0] == 0
    pen, note = stage_penalty(mk("Reroll (lvl 5)"), "4-1", CFG)
    assert pen == CFG.stage_penalty_max and "1 費" in note
    assert stage_penalty(mk("Reroll (lvl 6)"), "4-1", CFG)[0] > 0
    assert stage_penalty(mk("Fast 8"), "5-1", CFG)[0] == 0
    assert stage_penalty(mk("Reroll (lvl 5)"), None, CFG)[0] == 0
