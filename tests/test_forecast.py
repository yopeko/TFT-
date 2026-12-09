"""core/forecast.py：三段式預估（到得了嗎／到了多強／撐得到嗎）。只用手寫的小陣容，不依賴每天變動的資料。"""
import json
from collections import Counter
from dataclasses import replace

import pytest

from core.forecast import (ForecastConfig, base_placement, expected_placement, fight_damages, hit_prob, key_targets,
                           level_up, plan, project_gold, reach, roll_plan, rounds_until, stage_label, stage_round,
                           survive, survive_prob)
from core.matcher import match_comp, rank_comps, reach_note, survive_note, to_llm_context
from core.models import MetaDB, PlayerState

CFG = ForecastConfig()


def unit(uid, cost, role="carry", prio=1, **kw):
    return {"unit_id": uid, "name": uid, "cost": cost, "role": role, "priority": prio, "bis_items": ["IT"], **kw}


def comp(cid, playstyle, units, avg=4.25, games=0, pick=0.0):
    return {"comp_id": cid, "name": cid, "playstyle": playstyle, "carry_type": "AD",
            "stats": {"pick_rate": pick, "avg_placement": avg, "top4_rate": 0.5, "games": games},
            "units": units, "augments": {}}


def db_of(*comps, **extra):
    return MetaDB.from_dict({"item_recipes": {"IT": ["A", "B"]}, "comps": list(comps), **extra})


FAST8 = comp("f8", "Fast 8", [unit("C4", 4), unit("T4", 4, "tank", 2)])


# ------------------------------------------------------------ 回合

def test_stage_round_and_rounds_until():
    assert stage_round("1-4") == 4 and stage_round("2-1") == 5 and stage_round("abc") is None
    assert rounds_until("4-1", "4-2") == 1 and rounds_until("3-7", "4-1") == 1
    assert rounds_until("3-2", "4-2") == 7
    assert rounds_until("5-1", "4-2") == 0          # 已經過了
    assert rounds_until(None, "4-2") == 0           # 沒填回合：當作現在就刷


def test_fight_damages_skip_carousel_and_pve():
    r = stage_round
    # 3-5、3-6 對戰，3-7 野怪，4-1 對戰；4-2 是刷牌回合，不含
    assert fight_damages(r("3-5"), r("4-2"), CFG) == [9, 9, 11]
    assert fight_damages(r("3-4"), r("3-5"), CFG) == []     # 3-4 是選秀
    assert fight_damages(r("4-2"), r("4-2"), CFG) == []
    assert [stage_label(r(s)) for s in ("1-4", "2-1", "3-7", "4-1", "5-6")] == ["1-4", "2-1", "3-7", "4-1", "5-6"]


# ------------------------------------------------------------ 經濟

def test_project_gold_adds_income_and_interest():
    assert project_gold(50, 1, CFG) == 50 + 5 + 5 + 1
    assert project_gold(0, 2, CFG) == 12            # 沒有利息
    assert project_gold(30, 0, CFG) == 30


def test_level_up_spends_gold_for_xp():
    # 7 → 8 要 60 經驗，假設已走四成（24），還差 36
    assert level_up(7, 8, 40, 0, CFG) == (8, 4)
    assert level_up(7, 8, 30, 0, CFG) == (7, 30)    # 錢不夠就不升
    assert level_up(8, 8, 30, 0, CFG) == (8, 30)
    lvl, gold = level_up(7, 8, 40, 5, CFG)          # 多等 5 回合自動拿 10 經驗 → 少花錢
    assert lvl == 8 and gold > 4


# ------------------------------------------------------------ 到得了嗎：抽牌機率

def brute(need, slots, odds, u, t, j=0):
    """獨立的遞迴版本，用來核對動態規劃。"""
    if j >= need:
        return 1.0
    if slots == 0:
        return 0.0
    p = odds * (u - j) / (t - j)
    return p * brute(need, slots - 1, odds, u, t, j + 1) + (1 - p) * brute(need, slots - 1, odds, u, t, j)


def test_hit_prob_closed_forms():
    p = 0.3 * 10 / 140
    assert hit_prob(1, 50, 0.3, 10, 140) == pytest.approx(1 - (1 - p) ** 50)
    assert hit_prob(0, 0, 0.3, 10, 140) == 1.0      # 已經到位
    assert hit_prob(1, 0, 0.3, 10, 140) == 0.0      # 沒錢刷
    assert hit_prob(3, 500, 0.3, 2, 140) == 0.0     # 牌池剩不到需要的張數
    assert hit_prob(1, 50, 0.0, 10, 140) == 0.0     # 這個等級抽不到這個費用


@pytest.mark.parametrize("need,slots", [(2, 10), (3, 12), (5, 12)])
def test_hit_prob_matches_brute_force(need, slots):
    assert hit_prob(need, slots, 0.4, 20, 300) == pytest.approx(brute(need, slots, 0.4, 20, 300))


def test_hit_prob_monotone_in_slots():
    ps = [hit_prob(3, n, 0.3, 9, 140) for n in (0, 25, 50, 100, 200)]
    assert ps == sorted(ps) and ps[0] == 0 and ps[-1] > 0.5


def test_roll_plan_by_playstyle():
    mk = lambda ps, cost=4: MetaDB.from_dict({"comps": [comp("x", ps, [unit("C", cost)])]}).comps[0]
    assert roll_plan(mk("Fast 8"), CFG) == (8, "4-2", 0)
    assert roll_plan(mk("Standard"), CFG) == (8, "4-2", 0)
    assert roll_plan(mk("Fast 9"), CFG) == (9, "5-1", 0)
    assert roll_plan(mk("Reroll (lvl 6)", 2), CFG) == (6, "4-1", 2)
    assert roll_plan(mk("Reroll", 3), CFG) == (7, "4-5", 3)      # 沒寫等級：依主 C 費用推


def test_key_targets_star_levels():
    c = MetaDB.from_dict({"comps": [comp("x", "Reroll (lvl 6)", [
        unit("C2", 2), unit("S3", 3, "secondary_carry", 2), unit("T2", 2, "tank", 3), unit("X", 1, "flex", 4)])]}).comps[0]
    assert [(u.unit_id, star, total) for u, _, star, total in key_targets(c, CFG)] == \
        [("C2", 3, 9), ("S3", 2, 3), ("T2", 2, 3)]               # 賭注內的輸出位 3 星，其餘 2 星；只看前 3 位
    f = MetaDB.from_dict({"comps": [comp("y", "Fast 9", [unit("C5", 5), unit("C7", 7, "tank", 2)])]}).comps[0]
    assert [(star, total) for _, _, star, total in key_targets(f, CFG)] == [(1, 1), (1, 1)]   # 5 費 1 星就算


def test_reach_needs_level_and_gold():
    db = db_of(FAST8)
    assert reach(db.comps[0], PlayerState(stage="4-2", gold=50), db, CFG) is None
    assert reach(db.comps[0], PlayerState(stage="4-2", level=8), db, CFG) is None
    assert reach(db.comps[0], PlayerState(stage="4-2", level=8, gold=50), db, CFG) is not None


def test_reach_monotone_in_gold_and_copies():
    db = db_of(FAST8)
    c = db.comps[0]
    p = lambda **kw: reach(c, PlayerState(stage="4-2", level=8, **kw), db, CFG)["p"]
    golds = [p(gold=g, units={"C4": 1}) for g in (0, 20, 50, 100)]
    assert golds == sorted(golds) and golds[0] == 0 and golds[-1] > golds[1]
    held = [p(gold=40, units={"C4": n, "T4": n}) for n in (1, 2, 3)]
    assert held == sorted(held) and held[-1] == 1.0              # 兩隻都 3 張 = 都已 2 星


def test_reach_blank_units_use_typical_not_zero():
    db = db_of(FAST8)
    c = db.comps[0]
    blank = reach(c, PlayerState(stage="4-2", level=8, gold=40), db, CFG)
    assert not blank["units_entered"] and [u["held"] for u in blank["units"]] == [1, 1]
    assert blank["p"] == blank["ref"]                            # 金幣等級都和一般情況相同 → 沒有差距
    # 逐隻判斷：只填了 C4，T4 仍照一般情況（1 張），不會因為填了別隻就被當成 0
    one = reach(c, PlayerState(stage="4-2", level=8, gold=40, units={"C4": 2, "OTHER": 2}), db, CFG)
    assert [u["held"] for u in one["units"]] == [2, 1] and [u["entered"] for u in one["units"]] == [True, False]
    assert one["p"] > blank["p"] and not one["units_entered"]
    zero = reach(c, PlayerState(stage="4-2", level=8, gold=40, units={"C4": 0}), db, CFG)
    assert zero["units"][0]["held"] == 0 and zero["p"] < blank["p"]      # 明確填 0 才算 0 張


def test_reach_saves_gold_until_spike_and_levels():
    db = db_of(FAST8)
    r = reach(db.comps[0], PlayerState(stage="3-2", level=6, gold=30), db, CFG)
    assert r["rounds"] == 7 and r["level"] == 8 and r["spike"] == "4-2"
    late = reach(db.comps[0], PlayerState(stage="4-2", level=6, gold=30), db, CFG)
    assert late["level"] < 8 and late["p"] < r["p"]              # 到了 4-2 還在 6 等又沒錢


def test_reach_contest_and_unlock_lower_odds():
    quiet, busy = db_of(FAST8), db_of(comp("f8", "Fast 8", FAST8["units"], pick=2.0))
    st = PlayerState(stage="4-2", level=8, gold=50, units={"C4": 1})
    assert reach(busy.comps[0], st, busy, CFG)["p"] < reach(quiet.comps[0], st, quiet, CFG)["p"]
    locked = db_of(comp("f8", "Fast 8", [unit("C4", 4, unlock=True)]))
    assert reach(locked.comps[0], st, locked, CFG)["p"] < reach(db_of(comp("f8", "Fast 8", [unit("C4", 4)])).comps[0],
                                                               st, quiet, CFG)["p"]


def test_reroll_too_late_at_high_level():
    db = db_of(comp("rr", "Reroll (lvl 6)", [unit("C2", 2)]))
    c = db.comps[0]
    on_time = reach(c, PlayerState(stage="3-2", level=6, gold=50, units={"C2": 4}), db, CFG)
    late = reach(c, PlayerState(stage="5-1", level=8, gold=50, units={"C2": 4}), db, CFG)
    assert on_time["level"] == 6 and late["level"] == 8          # 不會降等；8 等抽 2 費的機率低
    assert late["p"] < on_time["p"]


def test_pool_from_meta_overrides_default():
    small = db_of(FAST8, pool={"4": {"copies": 10, "base_units": 5}})
    assert small.unit_pool == {4: (10, 5)}
    st = PlayerState(stage="4-2", level=8, gold=50, units={"C4": 1})
    assert reach(small.comps[0], st, small, CFG)["p"] > reach(db_of(FAST8).comps[0], st, db_of(FAST8), CFG)["p"]


# ------------------------------------------------------------ 撐得到嗎

def test_survive_prob_basics():
    assert survive_prob(50, [], 0.7) == (1.0, 50)
    assert survive_prob(10, [10], 0.5)[0] == 0.5                 # 輸一場就歸零
    assert survive_prob(11, [10], 0.5) == (1.0, 6.0)
    assert survive_prob(30, [10, 10, 10], 1.0)[0] == 0.0
    assert survive_prob(30, [10, 10, 10], 0.0) == (1.0, 30)


def test_survive_needs_hp_and_stage():
    c = db_of(FAST8).comps[0]
    assert survive(c, PlayerState(stage="3-5"), CFG) is None
    assert survive(c, PlayerState(hp=40), CFG) is None
    s = survive(c, PlayerState(stage="3-5", hp=40), CFG)
    assert s["fights"] == 3 and s["board"] == "even" and s["when"] == "4-2" and 0 < s["p"] <= 1


def test_survive_monotone_in_hp_and_board():
    c = db_of(comp("f9", "Fast 9", [unit("C5", 5)])).comps[0]
    p = lambda hp, board: survive(c, PlayerState(stage="3-5", hp=hp, board=board), CFG)["p"]
    by_hp = [p(h, "weak") for h in (10, 30, 50, 70, 100)]
    assert by_hp == sorted(by_hp) and by_hp[0] < 0.1 and by_hp[-1] > 0.9
    assert p(40, "weak") < p(40, "even") < p(40, "strong")


def test_survive_counts_fights_after_rolling():
    """刷完還要再撐 3 場（輸贏各半）：5-1 輸一場扣 15 血，剩 5 血就一場都輸不得。"""
    c = db_of(comp("f9", "Fast 9", [unit("C5", 5)])).comps[0]
    at = lambda hp: survive(c, PlayerState(stage="5-1", hp=hp, board="weak"), CFG)
    assert at(5)["p"] == pytest.approx(0.125) and at(5)["fights"] == 0
    assert at(16)["p"] == pytest.approx(0.5)        # 最多輸一場
    assert at(46)["p"] == 1.0                       # 三場全輸還活著
    assert survive(c, PlayerState(stage="4-1", hp=46), CFG, rounds=0)["p"] == 1.0    # 可以指定現在就刷


# ------------------------------------------------------------ 合成

def test_base_placement_shrinks_small_samples():
    mk = lambda avg, games: MetaDB.from_dict({"comps": [comp("x", "Fast 8", [], avg=avg, games=games)]}).comps[0]
    assert base_placement(mk(4.0, 0), CFG) == 4.0                # 不知道樣本數：不動
    assert base_placement(mk(4.0, 250), CFG) == pytest.approx(4.25)   # k = 250 → 拉回一半
    assert abs(base_placement(mk(4.0, 5000), CFG) - 4.0) < 0.03


def test_expected_placement_formula():
    e = lambda **kw: expected_placement(**{**dict(base=4.2, s_item=50, s_aug=50, ref_item=50, ref_aug=50,
                                                  reach_places=None, p_survive=None, late_places=0.0,
                                                  cfg=CFG), **kw})
    assert e() == (4.2, 4.2)                                     # 什麼都沒填 = 到了多強
    assert e(s_item=70) == (pytest.approx(4.2 - 1.5 * 0.2), pytest.approx(4.2 - 1.5 * 0.2))
    assert e(s_aug=100)[0] == pytest.approx(4.2 - 0.5 * 0.5)
    assert e(reach_places=0.8)[1] == pytest.approx(4.2 + 0.8)         # 到位率比一般差，換算成 0.8 名
    assert e(reach_places=-0.6)[1] == pytest.approx(4.2 - 0.6)
    assert e(p_survive=0.5)[1] == pytest.approx(0.5 * 4.2 + 0.5 * 7.5)
    assert e(late_places=1.5)[1] == pytest.approx(5.7)
    assert e(late_places=0.3, reach_places=0.2)[1] == pytest.approx(4.7)     # 晚刷的代價與到位率相加
    assert e(base=1.2, s_item=100, ref_item=0)[1] == 1.0         # 夾在 1～8


def test_no_new_inputs_ranks_by_strength_only():
    db = db_of(comp("weak", "Fast 8", [unit("C4", 4)], avg=4.6), comp("strong", "Fast 8", [unit("D4", 4)], avg=4.1))
    res = rank_comps(db, PlayerState())
    assert [r.comp_id for r in res] == ["strong", "weak"]
    for r in res:
        assert r.p_reach is None and r.p_survive is None and r.forecast == {}
        assert r.expected_placement == r.strength == r.base_placement


def test_item_fit_moves_comps_relative_to_each_other():
    """手上的裝備只會讓陣容互相消長：平均起來不變，適合的那套往前。"""
    a = comp("a", "Fast 8", [unit("C4", 4)], avg=4.3)
    b = comp("b", "Fast 8", [{**unit("D4", 4), "bis_items": ["OTHER"]}], avg=4.2)
    db = db_of(a, b)
    res = rank_comps(db, PlayerState(completed_items=["IT"]))
    fit = 100 / (3 * 2.6)                                   # 一格主 C 的裝備：1.0 ÷ 滿編權重（4 位 × 3 件）
    assert res[0].comp_id == "a" and res[0].s_item == pytest.approx(fit, abs=0.01)
    assert sum(r.strength for r in res) == pytest.approx(4.3 + 4.2, abs=0.002)
    assert res[0].strength == pytest.approx(4.3 - 1.5 * (fit / 2) / 100, abs=0.002)
    assert match_comp(db.comps[0], PlayerState(completed_items=["IT"]), db).strength == 4.3   # 單獨算沒有比較對象


def test_low_hp_prefers_comp_that_comes_online_sooner():
    """同樣的手牌：血多就走上限高的 Fast 9，血少又打不贏就走馬上能成形的賭陣。"""
    db = db_of(comp("late", "Fast 9", [unit("C5", 5)], avg=4.0),
               comp("soon", "Reroll (lvl 6)", [unit("C2", 2)], avg=4.4))
    healthy = rank_comps(db, PlayerState(stage="3-5", hp=80, board="strong"))
    dying = rank_comps(db, PlayerState(stage="3-5", hp=30, board="weak"))
    assert healthy[0].comp_id == "late" and dying[0].comp_id == "soon"
    late = next(r for r in dying if r.comp_id == "late")
    assert late.p_survive < 0.3 and late.expected_placement > 6
    assert "還有 7 場" in survive_note(late)


def test_hp_alone_changes_the_pick():
    """場上戰力、回合都一樣，只改血量：血多走上限高的 Fast 9，血少走早成形的賭陣。"""
    db = db_of(comp("late", "Fast 9", [unit("C5", 5)], avg=4.0),
               comp("soon", "Reroll (lvl 6)", [unit("C2", 2)], avg=4.4))
    top = lambda hp: rank_comps(db, PlayerState(stage="3-5", hp=hp, board="even"))
    assert top(100)[0].comp_id == "late" and top(20)[0].comp_id == "soon"
    by_hp = [next(r for r in top(hp) if r.comp_id == "late").expected_placement for hp in (20, 40, 60, 80, 100)]
    assert by_hp == sorted(by_hp, reverse=True)              # 血越多，預估名次只會更好


def test_gold_and_copies_change_ranking():
    """同一套強度：手上已經有主 C 的那套排前面。"""
    db = db_of(comp("a", "Fast 8", [unit("A4", 4)], avg=4.2), comp("b", "Fast 8", [unit("B4", 4)], avg=4.2))
    res = rank_comps(db, PlayerState(stage="4-2", level=8, gold=30, units=Counter({"B4": 2})))
    assert res[0].comp_id == "b" and res[0].expected_placement < res[1].expected_placement
    assert res[0].forecast["reach"]["delay"] == 0 < res[1].forecast["reach"]["delay"]   # 快到位的現在刷，另一套還得存
    assert res[0].p_reach_ref == res[1].p_reach_ref
    assert "差 1 張" in reach_note(res[0]) and "差 2 張" in reach_note(res[1])     # 沒填的那隻照一般情況
    assert "沒填張數的以一般情況估" in reach_note(res[1]) and "一般情況" not in reach_note(res[0])


def test_plan_picks_roll_timing_by_hp():
    """錢不夠在 4-2 升 8：血多就晚一點刷（等級和錢都到位），血少就不能等。"""
    db = db_of(FAST8)
    c = db.comps[0]
    behind = dict(stage="3-5", level=6, gold=20, units={"C4": 1, "T4": 1})
    rich_hp, _ = plan(c, PlayerState(hp=100, board="strong", **behind), db, CFG, 4.25)
    low_hp, sv = plan(c, PlayerState(hp=25, board="weak", **behind), db, CFG, 4.25)
    assert rich_hp["rounds"] > rounds_until("3-5", "4-2") and rich_hp["level"] == 8      # 比表定的 4-2 晚
    assert low_hp["rounds"] < rich_hp["rounds"] and low_hp["p"] < rich_hp["p"]
    assert sv["when"] == (low_hp["when"] or "3-5")                                      # 兩項用同一個時間點
    no_hp, none = plan(c, PlayerState(board="strong", **behind), db, CFG, 4.25)
    assert none is None and no_hp["rounds"] == rich_hp["rounds"]                        # 沒填血量 ≈ 血很多
    assert rich_hp["delay"] == rich_hp["rounds"] - rounds_until("3-5", "4-2") and rich_hp["late_places"] > 0
    no_stage, _ = plan(c, PlayerState(level=8, gold=40, hp=50), db, CFG, 4.25)
    assert no_stage["rounds"] == 0 and no_stage["when"] is None                         # 沒填回合：當作現在刷
    assert plan(c, PlayerState(stage="3-5", hp=50), db, CFG, 4.25)[0] is None           # 沒填等級金幣


def test_rolling_late_has_a_price():
    """8 等 50 金站在 4-2：錢已經夠，不該再拖；晚刷的代價隨場上戰力變貴。"""
    db = db_of(FAST8)
    c = db.comps[0]
    on_time = dict(stage="4-2", level=8, gold=50)
    wait = {}
    for board in ("weak", "even", "strong"):
        wait[board] = plan(c, PlayerState(hp=90, board=board, **on_time), db, CFG, 4.25)[0]["delay"]
    assert wait["weak"] == wait["even"] == 0 and wait["strong"] <= 3         # 偏強才有本錢多存
    behind = dict(stage="3-5", level=6, gold=20, hp=100, units={"C4": 1, "T4": 1})
    cost = {b: plan(c, PlayerState(board=b, **behind), db, replace(CFG, max_delay=3), 4.25)[0] for b in ("weak", "strong")}
    per_round = lambda rc: rc["late_places"] / rc["delay"] if rc["delay"] else 0
    assert per_round(cost["strong"]) < per_round(cost["weak"]) or cost["weak"]["delay"] == 0
    free = plan(c, PlayerState(board="strong", **behind), db, replace(CFG, hp_place=0.0), 4.25)[0]
    assert free["delay"] == CFG.max_delay                        # 不用付代價就會一路拖到上限


def test_more_copies_never_hurts():
    """任何一隻主力多 1 張，該陣容的預估名次不會變差（3 星目標的第一張除外：一般情況算已有 3 張）。"""
    db = db_of(FAST8, comp("rr", "Reroll (lvl 6)", [unit("C2", 2), unit("T2", 2, role="tank")], avg=4.3))
    for base in (dict(stage="3-5", level=6, gold=30, hp=70), dict(stage="4-2", level=8, gold=40)):
        for cid, uid, top in (("f8", "C4", 3), ("f8", "T4", 3), ("rr", "T2", 3), ("rr", "C2", 9)):
            got = lambda n: next(r for r in rank_comps(db, PlayerState(units=Counter({uid: n} if n else {}), **base))
                                 if r.comp_id == cid).expected_placement
            seq = [got(n) for n in range(top + 1)]
            start = 3 if top == 9 else 0                          # C2 是 3 星目標：填 1、2 張是明講「比一般少」
            assert all(a >= b for a, b in zip(seq[start:], seq[start + 1:])), (cid, uid, seq)
            if top == 9:
                assert seq[1] >= seq[0] and seq[3] == seq[0]


def test_late_reroll_charged_once():
    """沒填等級金幣：沿用舊回合規則。有填：改由到位率反映，不重複扣。"""
    db = db_of(comp("rr", "Reroll (lvl 5)", [unit("C1", 1)], avg=4.2))
    old = rank_comps(db, PlayerState(stage="4-5"))[0]
    assert old.p_reach is None and old.late_places == CFG.late_reroll_places
    assert old.expected_placement == pytest.approx(4.2 + 1.5)
    new = rank_comps(db, PlayerState(stage="4-5", level=8, gold=20))[0]
    assert new.p_reach is not None
    assert new.expected_placement == pytest.approx(4.2 + (new.p_reach_ref - new.p_reach) * CFG.hit_gap, abs=0.002)


def test_llm_context_carries_forecast():
    db = db_of(FAST8)
    st = PlayerState(stage="3-5", level=7, gold=40, hp=55, board="weak", units=Counter({"C4": 2}))
    ctx = to_llm_context(db, st, rank_comps(db, st))
    rec = ctx["recommendations"][0]
    assert rec["expected_placement"] == round(rec["expected_placement"], 1)
    assert 0 <= rec["forecast"]["reach"]["p"] <= 1 and "C4" in rec["forecast"]["reach"]["note"]
    assert 0 <= rec["forecast"]["survive"]["p"] <= 1 and rec["forecast"]["survive"]["note"]
    assert ctx["player"]["units"] == {"C4": 2} and ctx["player"]["board"] == "weak"
    json.dumps(ctx, ensure_ascii=False)
    blank = to_llm_context(db, PlayerState(), rank_comps(db, PlayerState()))["recommendations"][0]["forecast"]
    assert blank["reach"] is None and blank["survive"] is None


# ------------------------------------------------------------ 用對局資料校準（陣容帶 calib）

def U(star=2, gap=2.0, on=0.95, hit=0.8):
    return {"on": on, "stars": [0.1, 0.8, 0.0], "star": star, "hit": hit, "gap": gap}


def calibrated(c, units, rolls=None, level_at=None):
    """一般打法：8 等刷 20 次、9 等再刷 6 次；4-2 升 8、5-5 升 9。"""
    return {**c, "calib": {"games": 50000, "rolls": rolls or {"8": 20, "9": 6}, "units": units,
                           "level_at": level_at or {"5": "2-5", "6": "3-2", "7": "3-5", "8": "4-2", "9": "5-5"}}}


CAL8 = calibrated(comp("c8", "Fast 8", [unit("C4", 4), unit("T4", 4, "tank", 2), unit("V4", 4, "flex", 3)]),
                  {"C4": U(gap=2.4), "T4": U(gap=1.2), "V4": U(on=0.4)})
TYPICAL = dict(stage="4-2", level=8, gold=40)        # 表定回合、表定等級、剛好夠刷一般玩家的 20 次


def test_calibrated_targets_come_from_data():
    ids = lambda c, cfg=CFG: [(u.unit_id, star, total) for u, _, star, total in key_targets(db_of(c).comps[0], cfg)]
    assert ids(CAL8) == [("C4", 2, 3), ("T4", 2, 3)]             # V4 出場不到一半：變體，不算主力
    rr = comp("rr", "Reroll (lvl 6)", [unit("C2", 2), unit("T2", 2, "tank", 2), unit("X5", 5, "flex", 3)])
    assert ids(rr) == [("C2", 3, 9), ("T2", 2, 3), ("X5", 1, 1)]                 # 沒資料：照規則
    data = calibrated(rr, {"C2": U(3), "T2": U(3), "X5": U(2)})
    assert ids(data) == [("C2", 3, 9), ("T2", 3, 9), ("X5", 2, 3)]               # 資料說坦克也追 3 星、5 費追 2 星
    assert ids(data, replace(CFG, use_calib=False)) == ids(rr)
    for bad in (U(gap=0), U(gap=-0.5), U(gap=None), U(star=0), None):            # 看不出名次差的不算主力
        units = {"C2": U(3), "T2": bad, "X5": U(1)} if bad else {"C2": U(3), "X5": U(1)}
        assert [i for i, _, _ in ids(calibrated(rr, units))] == ["C2", "X5"]
    assert ids(calibrated(rr, {"C2": U(on=0.2)})) == ids(rr)                     # 全部被排除 → 整套退回規則
    assert ids({**rr, "calib": {"units": {"C2": U(3)}}}) == ids(rr)              # 資料不完整（沒有刷牌數）也退回


def test_typical_player_is_the_reference_on_both_paths():
    """輸入和一般玩家一樣 → 到位率等於一般到位率，名次不加不減。有沒有校準資料都要成立。"""
    for c, is_cal in ((CAL8, True), (FAST8, False)):
        db = db_of(c)
        rc = reach(db.comps[0], PlayerState(**TYPICAL), db, CFG)
        assert rc["calibrated"] is is_cal
        assert rc["p"] == rc["ref"] and rc["places"] == 0
        rich = reach(db.comps[0], PlayerState(**{**TYPICAL, "gold": 80}), db, CFG)
        assert rich["p"] > rich["ref"] and rich["places"] < 0
    cal = reach(db_of(CAL8).comps[0], PlayerState(**TYPICAL), db_of(CAL8), CFG)
    assert all(u["p"] == u["ref"] for u in cal["units"])


def test_calibrated_reach_counts_the_whole_game():
    """有資料時問的是「打到最後湊不湊得齊」：沒錢也還有免費商店和之後的刷牌，但比一般玩家差。"""
    db, plain = db_of(CAL8), db_of(FAST8)
    c = db.comps[0]
    p = lambda **kw: reach(c, PlayerState(**{**TYPICAL, **kw}), db, CFG)
    golds = [p(gold=g)["p"] for g in (0, 20, 40, 80)]
    assert golds == sorted(golds) and len(set(golds)) == 4
    assert 0 < golds[0] < p()["ref"]
    assert reach(plain.comps[0], PlayerState(**{**TYPICAL, "gold": 0, "units": {"C4": 1}}), plain, CFG)["p"] == 0   # 規則版只算刷牌那回合
    held = [p(units={"C4": n, "T4": n})["p"] for n in (0, 1, 2, 3)]
    assert held == sorted(held) and held[-1] == 1.0
    assert p(level=7)["p"] < p()["p"]                           # 7 等刷 4 費比 8 等難
    late = p(stage="5-5", units={"C4": 0})["units"][0]          # 越晚才開始湊，剩下的免費商店越少
    assert late["p"] < p(units={"C4": 0})["units"][0]["p"]


def test_later_rolls_and_free_shops_are_shared_with_the_reference():
    """一般玩家升 9 之後還會再刷：這段你也算有，所以它拉高兩邊，不改變你和一般情況的差距方向。"""
    more = calibrated(CAL8, CAL8["calib"]["units"], rolls={"8": 20, "9": 30})
    a, b = (reach(db_of(c).comps[0], PlayerState(**{**TYPICAL, "gold": 10}), db_of(c), CFG) for c in (CAL8, more))
    assert b["p"] > a["p"] and b["ref"] > a["ref"]
    assert a["places"] > 0 and b["places"] > 0


def test_hit_gap_is_measured_per_unit():
    db = db_of(CAL8)
    c = db.comps[0]
    st = PlayerState(**{**TYPICAL, "gold": 10, "units": {"C4": 0}})
    rc = reach(c, st, db, CFG)
    (pc, rc_c), (pt, rc_t) = ((u["p"], u["ref"]) for u in rc["units"])
    assert rc["places"] == pytest.approx((1.0 * (rc_c - pc) * 2.4 + 0.6 * (rc_t - pt) * 1.2) / 1.6, abs=0.005)
    assert reach(c, st, db, replace(CFG, gap_scale=0.5))["places"] == pytest.approx(rc["places"] / 2, abs=0.002)
    swapped = db_of(calibrated(CAL8, {"C4": U(gap=1.2), "T4": U(gap=2.4)}))
    assert reach(swapped.comps[0], st, swapped, CFG)["places"] < rc["places"]   # 落後的是主 C：主 C 的落差大才痛
    r = rank_comps(db, st)[0]
    assert r.reach_places == r.forecast["reach"]["places"]
    assert r.expected_placement == pytest.approx(r.strength + r.reach_places + r.late_places, abs=0.002)


def test_use_calib_off_is_the_rule_based_model():
    cal, rule = db_of(CAL8), db_of({k: v for k, v in CAL8.items() if k != "calib"})
    off = replace(CFG, use_calib=False)
    for st in (PlayerState(**TYPICAL), PlayerState(stage="3-5", level=6, gold=30, units={"C4": 2})):
        a, b = reach(cal.comps[0], st, cal, off), reach(rule.comps[0], st, rule, CFG)
        assert not a["calibrated"] and a == b
        assert a["places"] == pytest.approx((a["ref"] - a["p"]) * CFG.hit_gap, abs=0.002)


def test_forecast_config_reads_db_calib():
    from core.forecast import forecast_config
    c = comp("x", "Fast 8", [unit("C4", 4)], avg=4.0, games=180)
    db = db_of(c, calib={"shrink_k": 180, "prior_place": 4.4, "source": "test"})
    cfg = forecast_config(db)
    assert (cfg.shrink_k, cfg.prior_place) == (180, 4.4)
    assert rank_comps(db, PlayerState())[0].base_placement == pytest.approx(4.2)     # 樣本 = k：平均名次只信一半
    assert forecast_config(db, replace(CFG, use_calib=False)).shrink_k == CFG.shrink_k
    for bad in ({}, {"shrink_k": 0, "prior_place": "4.4"}, {"shrink_k": None}):
        got = forecast_config(db_of(c, calib=bad))
        assert (got.shrink_k, got.prior_place) == (CFG.shrink_k, CFG.prior_place)


def test_low_hp_discounts_cards_that_come_later():
    """血比一般少：站穩之後才拿得到的牌（免費商店、升 9 再刷）要打折；血夠就和沒填一樣。規則版不受影響。"""
    from core.forecast import _alive_curve
    db, plain = db_of(CAL8), db_of(FAST8)
    c = db.comps[0]
    p = lambda **kw: reach(c, PlayerState(**{**TYPICAL, **kw}), db, CFG)["p"]
    assert p(hp=100) == p() == reach(c, PlayerState(**TYPICAL), db, CFG)["ref"]
    by_hp = [p(hp=h) for h in (10, 25, 45, 70, 100)]
    assert by_hp == sorted(by_hp) and by_hp[0] < by_hp[-1] - 0.1
    assert p(hp=25, board="weak") == p(hp=25, board="strong")     # 已經在刷牌回合：之前的場次才看場上戰力
    early = lambda board: reach(c, PlayerState(stage="3-5", level=6, gold=30, hp=45, board=board), db, CFG, 4)["p"]
    assert early("weak") < early("strong")                       # 還要撐 4 回合才刷：場上弱，到時血更少
    assert p(hp=10, units={"C4": 3, "T4": 3}) == 1.0             # 已經到位的不受影響
    rule = lambda **kw: reach(plain.comps[0], PlayerState(**{**TYPICAL, **kw}), plain, CFG)["p"]
    assert rule(hp=10) == rule(hp=100) == rule()
    curve = _alive_curve(100, stage_round("2-1"), stage_round("6-1"), lambda i: 0.5, CFG)
    assert curve[0] == 1.0 and curve == sorted(curve, reverse=True) and 0.3 < curve[-1] < 0.8   # 一般玩家約一半活到 6-1
    assert set(_alive_curve(1, 5, 30, lambda i: 0.0, CFG)) == {1.0}


def test_early_roll_needs_the_roll_level():
    """還升不到刷牌等級就不考慮提早刷：血少時推薦現在刷得動的陣容，不是把慢速陣容提前亂刷。"""
    f9 = comp("f9", "Fast 9", [unit("C5", 5)], avg=4.0)
    rr = comp("rr", "Reroll (lvl 6)", [unit("C2", 2)], avg=4.4)
    db = db_of(f9, rr)
    dying = PlayerState(stage="3-5", level=6, gold=30, hp=30, board="weak")
    res = rank_comps(db, dying)
    by = {r.comp_id: r.forecast["reach"] for r in res}
    assert by["f9"]["rounds"] >= rounds_until("3-5", "5-1") and by["f9"]["level"] >= 7     # 升不到 9：只能等表定回合
    assert by["rr"]["rounds"] < rounds_until("3-5", "4-1") and by["rr"]["level"] == 6      # 6 等就能刷：可以提早
    assert res[0].comp_id == "rr"
    rich = PlayerState(stage="4-5", level=8, gold=120, hp=30, board="weak")                # 升得到 9：提早刷照常比較
    assert plan(db.comps[0], rich, db, CFG, 4.0)[0]["rounds"] < rounds_until("4-5", "5-1")
