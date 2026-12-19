"""斯米奇 9 羈絆：羈絆計算、陣容碼、推薦搜尋、頁面整局點擊。"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LOOKUP = ROOT / "data/metatft_lookup_zh_tw.json"
if not LOOKUP.exists():
    pytest.skip("沒有 MetaTFT 圖鑑快取", allow_module_level=True)

from core.smeech import (COLLAB, KDA, TARGET, Roster, Team, active_traits, count_traits,  # noqa: E402
                         decode_team_code, encode_team_code, solve)


@pytest.fixture(scope="module")
def R() -> Roster:
    return Roster.load(LOOKUP)


def test_roster_basics(R):
    assert len(R.champs) == 90                      # 94 隻可購買 − 4 隻 7 費
    assert all(1 <= c.cost <= 5 for c in R.champs.values())
    assert "DA_Smeech19" not in R.champs
    assert R.traits["DA_OceanSong19"].thresholds == (3,)
    assert R.traits["DA_Heartsteel19"].thresholds[0] == 1
    assert R.champs["DA_Kobuko19"].needs_unlock and not R.champs["DA_Mel19"].needs_unlock
    names = {c.name for c in R.champs.values()}
    assert "阿卡莉(K/DA)" in names and "阿卡莉(真傷)" in names
    assert R.traits["DA_Jazz19"].emblem and not R.traits["DA_Jazz19"].craftable
    assert R.traits["DA_KDA19"].craftable
    assert all(t.thresholds[0] > 0 for t in R.traits.values())


def test_count_traits_rules(R):
    team = Team(("DA_Taric19", "DA_Zoe19"))
    cnt = count_traits(R, team)
    assert cnt["DA_OceanSong19"] == 2 and "DA_OceanSong19" not in active_traits(R, cnt)
    cnt = count_traits(R, Team(("DA_Taric19", "DA_Zoe19"), emblems=Counter({"DA_OceanSong19": 1})))
    assert "DA_OceanSong19" in active_traits(R, cnt)
    # K/DA 依星等加總：2 星莉莉亞 + 1 星古拉格斯 = 3 → 啟動
    cnt = count_traits(R, Team(("DA_Lillia19", "DA_Gragas19"), stars={"DA_Lillia19": 2}))
    assert cnt[KDA] == 3 and KDA in active_traits(R, cnt)
    # 同一隻英雄不重複計算
    assert count_traits(R, Team(("DA_Mel19", "DA_Mel19")))["DA_Arcanist19"] == 1
    # 合作：設定的英雄才算
    cnt = count_traits(R, Team(("DA_Mel19", "DA_Swain19", "DA_Galio19"),
                               collab=frozenset({"DA_Mel19", "DA_Swain19", "DA_Galio19"})))
    assert cnt[COLLAB] == 3 and COLLAB in active_traits(R, cnt)


def test_team_code_roundtrip(R):
    units = ["DA_Mel19", "DA_Swain19", "DA_Galio19"]
    code = encode_team_code(R, units)
    assert code == "0241942d400000000000000000000000TFTSet19"
    assert decode_team_code(R, f"  {code}\n") == units
    with pytest.raises(ValueError):
        decode_team_code(R, "hello")


def test_solve_empty_reaches_target(R):
    plans = solve(R)
    assert plans and all(p.n_active >= TARGET for p in plans)
    best = plans[0]
    assert len(best.units) <= 9 and not best.keep
    assert not any(R.champs[u].needs_unlock for u in best.units)   # 沒解鎖不推薦
    # 方案的羈絆數要和獨立計算一致
    assert len(active_traits(R, count_traits(R, Team(best.units)))) == best.n_active
    assert [p.effort for p in plans] == sorted(p.effort for p in plans)


def test_solve_prefers_board_and_respects_locks(R):
    board = ["DA_Taric19", "DA_Zoe19"]
    plans = solve(R, board=board, locked=["DA_Taric19"])
    assert plans[0].n_active >= TARGET
    assert all("DA_Taric19" in p.units for p in plans)
    assert set(plans[0].keep) == set(board)
    assert plans[0].effort < solve(R)[0].effort or len(plans[0].buy) <= 7


def test_solve_unlocked_and_bench(R):
    plans = solve(R, bench=["DA_Kobuko19"])          # 在備戰席就視為已解鎖
    assert plans
    plans = solve(R, slots=4)                       # 4 人口湊不到，回傳最接近的
    assert plans and plans[0].n_active < TARGET and len(plans[0].units) <= 4


# ------------------------------------------------------------------ 頁面

st = pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

PAGE = ROOT / "pages/1_斯米奇九羈絆.py"


@pytest.fixture()
def at(tmp_path, monkeypatch):
    monkeypatch.setenv("TFT_DEMO", "0")
    state = ROOT / "data/smeech_state.json"
    backup = state.read_bytes() if state.exists() else None
    if state.exists():
        state.unlink()
    a = AppTest.from_file(str(PAGE), default_timeout=60).run()
    yield a
    if backup is not None:
        state.write_bytes(backup)
    elif state.exists():
        state.unlink()


def btn(at, key):
    return next(b for b in at.button if b.key == key)


def test_page_full_flow(at):
    assert not at.exception
    assert any(b.key == "sm_apply_1" for b in at.button)          # 空場就有開局推薦
    btn(at, "sm_pool_DA_Taric19").click().run()
    btn(at, "sm_pool_DA_Zoe19").click().run()
    assert at.session_state.sm_board == ["DA_Taric19", "DA_Zoe19"]
    btn(at, "sm_lock_DA_Taric19").click().run()
    assert at.session_state.sm_locked == ["DA_Taric19"]
    btn(at, "sm_tobench_DA_Zoe19").click().run()
    assert at.session_state.sm_bench == ["DA_Zoe19"]
    btn(at, "sm_emb_DA_OceanSong19").click().run()
    assert at.session_state.sm_emblems == {"DA_OceanSong19": 1}
    at.text_input(key="sm_code").set_value("0241942d400000000000000000000000TFTSet19").run()
    assert at.session_state.sm_board == ["DA_Mel19", "DA_Swain19", "DA_Galio19"]
    btn(at, "sm_apply_1").click().run()
    assert not at.exception and len(at.session_state.sm_board) >= 3
    btn(at, "sm_next").click().run()
    assert at.session_state.sm_page == 1
    btn(at, "sm_new").click().run()
    assert at.session_state.sm_board == [] and at.session_state.sm_emblems == {}
    assert not at.exception


def test_demo_mode_does_not_touch_save_file(monkeypatch):
    """Demo 版多人共用伺服器：不讀也不寫 smeech_state.json。"""
    monkeypatch.setenv("TFT_DEMO", "1")
    state = ROOT / "data/smeech_state.json"
    backup = state.read_bytes() if state.exists() else None
    state.write_text('{"sm_board": ["DA_Taric19"]}', encoding="utf-8")
    try:
        a = AppTest.from_file(str(PAGE), default_timeout=60).run()
        assert not a.exception
        assert a.session_state.sm_board == []                       # 沒讀別人的存檔
        btn(a, "sm_pool_DA_Zoe19").click().run()
        assert a.session_state.sm_board == ["DA_Zoe19"]
        assert state.read_text(encoding="utf-8") == '{"sm_board": ["DA_Taric19"]}'   # 也沒寫回去
    finally:
        if backup is not None:
            state.write_bytes(backup)
        else:
            state.unlink()
