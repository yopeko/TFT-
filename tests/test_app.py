"""面板整局模擬：用 Streamlit AppTest 實際點按鈕，確認每一步都不報錯、狀態正確。

需要 data/daily_meta.json（python -m etl.metatft_comps 產生）；沒有就跳過。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytest.importorskip("streamlit")
if not (ROOT / "data/daily_meta.json").exists():
    pytest.skip("沒有 data/daily_meta.json", allow_module_level=True)

from streamlit.testing.v1 import AppTest  # noqa: E402
from streamlit.testing.v1 import element_tree as et  # noqa: E402

from core.models import MetaDB, item_kind  # noqa: E402

BF, GLOVES, SPATULA, PAN = ("DA_Component_BFSword", "DA_Component_SparringGloves",
                            "DA_Component_Spatula", "DA_Component_FryingPan")


def _raw_options() -> dict[str, list[str]]:
    """和 app.py 相同的選項順序（AppTest 只看得到 format_func 之後的文字，要自己對回原始 ID）。"""
    db = MetaDB.load(ROOT / "data/daily_meta.json", ROOT / "data/augment_tags.json",
                     ROOT / "data/augment_tiers.json", ROOT / "data/augments/augments_all.json")
    items = sorted(db.item_recipes, key=lambda i: (item_kind(i) != "normal", db.name_of(i)))
    items += sorted((i for i in db.item_names if item_kind(i) != "normal" and i not in db.item_recipes),
                    key=db.name_of)
    return {"augments": sorted(db.augment_names, key=db.augment_name_of), "search_item": items}


@pytest.fixture(autouse=True)
def _not_demo(monkeypatch):
    """預設測一般版；就算在有 DEMO_MODE 檔的 demo 分支跑也一樣。"""
    monkeypatch.setenv("TFT_DEMO", "0")


@pytest.fixture(autouse=True)
def _apptest_format_func_workaround(monkeypatch):
    """Streamlit 1.32 AppTest 的已知限制：有 format_func 的選單，回傳狀態時會用顯示文字找索引而失敗。"""
    raw = _raw_options()
    monkeypatch.setattr(et.Multiselect, "indices",
                        property(lambda self: [raw[self.key].index(v) for v in self.value]))
    monkeypatch.setattr(et.Selectbox, "index", property(
        lambda self: None if self.value is None else raw[self.key].index(self.value)))


def start() -> AppTest:
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()
    assert not at.exception
    return at


def btn(at: AppTest, key: str):
    return next(b for b in at.button if b.key == key)


def btns(at: AppTest, prefix: str):
    return [b for b in at.button if (b.key or "").startswith(prefix)]


def click(at: AppTest, b) -> AppTest:
    b.click()
    at.run()
    assert not at.exception, at.exception
    return at


def test_component_plus_minus():
    at = start()
    click(at, btn(at, f"add_{BF}"))
    click(at, btn(at, f"add_{BF}"))
    click(at, btn(at, f"sub_{BF}"))
    assert at.session_state.loose[BF] == 1
    click(at, btn(at, f"sub_{BF}"))
    assert at.session_state.loose[BF] == 0
    assert btn(at, f"sub_{BF}").disabled          # 0 個時 − 不能按


def _start_with_two_sets() -> AppTest:
    """加兩組能合出推薦陣容主力裝的散件。陣容每天更新，不寫死哪一件（例如無盡之刃可能剛好沒人推薦）。"""
    db = MetaDB.load(ROOT / "data/daily_meta.json", ROOT / "data/augment_tags.json",
                     ROOT / "data/augment_tiers.json", ROOT / "data/augments/augments_all.json")
    tried = []
    for comp in db.comps:
        for u in comp.units:
            for item in u.bis_items:
                pair = db.item_recipes.get(item)
                if not pair or pair in tried or len(tried) >= 8:
                    continue
                tried.append(pair)
                at = start()
                if not all(any(b.key == f"add_{c}" for b in at.button) for c in pair):
                    continue
                for c in pair * 2:
                    click(at, btn(at, f"add_{c}"))
                if btns(at, "slam_"):
                    return at
    pytest.fail(f"試了 {tried} 都沒有出現可合成按鈕")


def test_slam_consumes_and_remove_refunds():
    at = _start_with_two_sets()
    slams = btns(at, "slam_")
    item = slams[0].key.split("_DA_", 1)[1]
    click(at, slams[0])
    ss = at.session_state
    assert ss.completed == ["DA_" + item]
    assert sum(ss.loose.values()) == 2
    click(at, btn(at, f"rm_DA_{item}"))          # 點錯了 → 移除並退回散件
    assert at.session_state.completed == [] and sum(at.session_state.loose.values()) == 4


def test_direct_pickup_does_not_consume_and_duplicates_allowed():
    at = start()
    click(at, btn(at, f"add_{BF}"))
    q = btns(at, "qi_")[0]
    click(at, q)
    click(at, btns(at, "qi_")[0])
    item = q.key[3:]
    assert at.session_state.completed == [item, item]
    assert at.session_state.loose[BF] == 1        # 直接拿到的成裝不扣散件
    click(at, btn(at, f"rm_{item}"))
    assert at.session_state.completed == [item] and at.session_state.loose[BF] == 1


def test_search_box_with_craft_mode_consumes():
    at = start()
    for c in (BF, GLOVES):
        click(at, btn(at, f"add_{c}"))
    at.toggle(key="craft_mode").set_value(True).run()
    at.selectbox(key="search_item").set_value("DA_InfinityEdge").run()
    assert not at.exception
    ss = at.session_state
    assert ss.completed == ["DA_InfinityEdge"] and sum(ss.loose.values()) == 0
    assert ss.search_item is None                 # 搜尋框清空，方便選下一件


def test_three_augments_hide_quick_buttons():
    at = start()
    for _ in range(3):
        click(at, btns(at, "qa_")[0])
    assert len(at.session_state.augments) == 3
    assert btns(at, "qa_") == []


def test_spatula_pan_emblem_flow():
    at = start()
    for c in (SPATULA, PAN):
        click(at, btn(at, f"add_{c}"))
    assert not at.exception
    emb = btns(at, "emb_")
    if emb:                                        # 前三名陣容有推薦這兩個散件合得出的徽章
        click(at, emb[0])
        assert len(at.session_state.completed) == 1


def test_lock_comp_survives_ranking_and_top_k():
    at = start()
    with_lock = btns(at, "lock2_")
    assert with_lock, "其他陣容排名要有鎖定按鈕"
    target = with_lock[-1].key[len("lock2_"):]
    click(at, with_lock[-1])
    assert at.session_state.lock == target
    assert at.tabs[0].label.startswith("📌")
    at.slider[0].set_value(3).run()               # 只看前 3 大，鎖定的仍然顯示
    assert not at.exception and at.tabs[0].label.startswith("📌")
    click(at, btn(at, f"unlock_{target}"))
    assert at.session_state.lock is None


def test_switch_data_source_and_back():
    at = start()
    click(at, btn(at, f"add_{BF}"))
    click(at, btns(at, "qa_")[0])
    at.radio[0].set_value(at.radio[0].options[1]).run()
    assert not at.exception
    at.radio[0].set_value(at.radio[0].options[0]).run()
    assert not at.exception and at.session_state.loose[BF] == 1


def test_new_game_resets_everything():
    at = start()
    click(at, btn(at, f"add_{BF}"))
    click(at, btns(at, "qi_")[0])
    click(at, btns(at, "qa_")[0])
    click(at, btns(at, "lock2_")[0])
    click(at, next(b for b in at.button if b.label == "🔄 新對局"))
    ss = at.session_state
    assert (sum(ss.loose.values()), ss.completed, ss.augments, ss.lock) == (0, [], [], None)


def test_callback_on_fresh_session_does_not_crash():
    """伺服器重啟後在舊分頁點按鈕：callback 會比主程式先跑，不能因為沒初始化就當掉。"""
    at = start()
    b = btns(at, "qi_")[0]
    for k in ("loose", "completed", "consumed", "lock"):   # augments 是元件 key，AppTest 刪了會壞，略過
        del at.session_state[k]
    click(at, b)
    assert at.session_state.completed == [b.key[3:]]


def test_ai_coach_without_key_shows_setup_hint(monkeypatch):
    import core.llm_coach as lc
    monkeypatch.setattr(lc, "find_api_key", lambda *a, **k: None)   # 不受本機 secrets.toml 影響
    at = start()
    assert any("GEMINI_API_KEY" in c.value for c in at.caption)


def _fake_stream(monkeypatch, tmp_path, make_advice):
    """把 Gemini 換成假的串流：make_advice(ctx) 產生建議，切成小段 yield。回傳 (seen, 紀錄檔路徑)。"""
    import json

    import core.coach_output as co
    import core.llm_coach as lc
    seen = {}
    log = tmp_path / "coach_log.jsonl"

    def fake_explain_stream(self, ctx):
        seen["ctx"] = ctx
        s = json.dumps(make_advice(ctx), ensure_ascii=False)
        for i in range(0, len(s), 7):
            yield s[i:i + 7]

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(lc.GeminiCoach, "explain_stream", fake_explain_stream)
    monkeypatch.setattr(co, "LOG_FILE", log)
    return seen, log


def test_ai_coach_button_streams_structured_advice(monkeypatch, tmp_path):
    import json
    first_item = {}

    def advice(ctx):    # 講一件推薦資料裡真的有的裝備（陣容每天變，不寫死哪一件）
        first_item["name"] = next(i for items in ctx["recommendations"][0]["core_items"].values() for i in items)
        return {"pick": ctx["recommendations"][0]["comp"], "why": "裝備最合",
                "actions": [f"先合{first_item['name']}"], "augment": "", "tempo": "3-2 前別把錢花光"}
    seen, log = _fake_stream(monkeypatch, tmp_path, advice)
    at = start()
    click(at, btn(at, f"add_{BF}"))
    at.text_input(key="stage").set_value("3-2").run()
    click(at, btn(at, "ask_ai"))
    md = [x.value for x in at.markdown]
    assert any(first_item["name"] in x and "👉" in x for x in md)
    assert any("✅ 已核對" in x for x in md)
    assert any(c.value.startswith("模型：") and "結構化 JSON" in c.value for c in at.caption)
    assert seen["ctx"]["player"]["stage"] == "3-2" and seen["ctx"]["recommendations"][0]["units"]
    rec = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert rec["parsed"] and rec["pick_rank"] == 1 and rec["ungrounded"] == [] and rec["chunks"] > 1
    click(at, btn(at, f"add_{BF}"))                    # 局勢變了 → 提示更新
    assert any("局勢已經變了" in c.value for c in at.caption)


def test_ai_coach_flags_hallucinated_names(monkeypatch, tmp_path):
    import json
    # 讓 AI 提一件真實存在、但送出的 JSON 裡沒有的裝備（從圖鑑挑）
    lk = json.loads((ROOT / "data/metatft_lookup_zh_tw.json").read_text(encoding="utf-8"))
    names = [x["name"] for x in lk["items"] if len(str(x.get("name") or "")) >= 3]

    def advice(ctx):
        ctx_text = json.dumps(ctx, ensure_ascii=False)
        fake = next(n for n in names if n not in ctx_text)
        advice.fake = fake
        return {"pick": ctx["recommendations"][0]["comp"], "why": "", "actions": [f"合{fake}"],
                "augment": "", "tempo": ""}

    _, log = _fake_stream(monkeypatch, tmp_path, advice)
    at = start()
    click(at, btn(at, "ask_ai"))
    assert any("⚠️" in x.value and advice.fake in x.value for x in at.markdown)
    assert json.loads(log.read_text(encoding="utf-8").splitlines()[-1])["ungrounded"] == [advice.fake]


def _start_with_updated_at(monkeypatch, when: datetime) -> AppTest:
    """把陣容庫的 updated_at 換成指定時間再開面板（load_db 有快取，前後都要清掉）。"""
    import streamlit as st
    from core import models
    orig = models.MetaDB.load.__func__

    def fake_load(cls, *a, **k):
        db = orig(cls, *a, **k)
        db.metadata = {**db.metadata, "updated_at": when.isoformat()}
        return db

    monkeypatch.setattr(models.MetaDB, "load", classmethod(fake_load))
    st.cache_resource.clear()
    try:
        return start()
    finally:
        st.cache_resource.clear()   # 別把改過的資料留給其他測試


def test_stale_data_shows_update_hint(monkeypatch):
    at = _start_with_updated_at(monkeypatch, datetime.now(timezone.utc) - timedelta(days=5))
    assert any("5 天前" in w.value and "更新資料.bat" in w.value for w in at.warning)


def test_fresh_data_has_no_stale_warning(monkeypatch):
    at = _start_with_updated_at(monkeypatch, datetime.now(timezone.utc) - timedelta(hours=3))
    assert not any("更新資料.bat" in w.value for w in at.warning)


def test_demo_mode_shows_snapshot_and_hides_coach(monkeypatch):
    """Demo 版：舊資料不警告、改顯示快照日期；就算環境裡有金鑰也不開放 AI 教練。"""
    monkeypatch.setenv("TFT_DEMO", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    at = _start_with_updated_at(monkeypatch, datetime(2026, 12, 9, 10, tzinfo=timezone.utc))
    assert not any("更新資料.bat" in w.value for w in at.warning)
    assert any("Demo 展示版" in i.value and "2026-12-09" in i.value for i in at.info)
    assert not any(b.key == "ask_ai" for b in at.button)
    assert any("Demo 版未開放" in c.value for c in at.caption)


def test_forecast_inputs_and_unit_counts():
    """等級／金幣／血量／場上戰力／主力張數：沒填顯示「—」，填了就出現三項估計；新對局全部清空。"""
    at = start()
    assert any("到得了 —" in m.value and "撐得到 —" in m.value for m in at.markdown)
    at.text_input(key="stage").set_value("3-5").run()
    at.number_input(key="level").set_value(7).run()
    at.number_input(key="gold").set_value(40).run()
    at.number_input(key="hp").set_value(35).run()
    at.select_slider(key="board").set_value("偏弱").run()
    assert not at.exception
    assert any("到得了 " in m.value and "一般" in m.value and "撐得到（估）" in m.value for m in at.markdown)
    assert any("沒填張數" in m.value for m in at.markdown)

    uid = btns(at, "uadd_")[0].key[len("uadd_"):]
    click(at, btn(at, f"uadd_{uid}"))
    click(at, btn(at, f"uadd_{uid}"))
    assert at.session_state.units[uid] == 2 and " 2/" in btn(at, f"uadd_{uid}").label
    click(at, btn(at, f"usub_{uid}"))
    assert at.session_state.units[uid] == 1

    click(at, next(b for b in at.button if b.label == "🔄 新對局"))
    assert sum(at.session_state.units.values()) == 0
    assert [at.number_input(key=k).value for k in ("level", "gold", "hp")] == [None, None, None]
    assert at.select_slider(key="board").value == "普通"
    assert any("到得了 —" in m.value for m in at.markdown)


def test_unit_count_undo_returns_to_blank():
    """點 +1 再點 − 要回到「沒填」（照一般情況估），不是變成明確的 0 張。"""
    at = start()
    at.text_input(key="stage").set_value("4-2").run()
    at.number_input(key="level").set_value(8).run()
    at.number_input(key="gold").set_value(40).run()
    page = lambda: [m.value for m in at.markdown if "預估" in m.value]
    blank = page()
    for b in btns(at, "uadd_")[:8]:
        uid = b.key[len("uadd_"):]
        click(at, btn(at, f"uadd_{uid}"))
        click(at, btn(at, f"uadd_{uid}"))
        changed = page() != blank
        click(at, btn(at, f"usub_{uid}"))
        click(at, btn(at, f"usub_{uid}"))
        assert page() == blank and not +at.session_state.units
        if changed:
            break
    else:
        raise AssertionError("填張數沒有改變任何預估")


def test_unit_count_capped_at_target():
    at = start()
    uid = btns(at, "uadd_")[0].key[len("uadd_"):]
    for _ in range(12):
        b = btn(at, f"uadd_{uid}")
        if b.disabled:
            break
        click(at, b)
    assert at.session_state.units[uid] in (1, 3, 9)       # 5 費 1 張、2 星 3 張、3 星 9 張
    assert btn(at, f"uadd_{uid}").disabled


def test_ai_coach_notices_forecast_input_change(monkeypatch, tmp_path):
    _fake_stream(monkeypatch, tmp_path, lambda ctx: {
        "pick": ctx["recommendations"][0]["comp"], "why": "ok", "actions": [], "augment": "", "tempo": ""})
    at = start()
    click(at, btn(at, "ask_ai"))
    assert not any("局勢已經變了" in c.value for c in at.caption)
    at.number_input(key="hp").set_value(20).run()
    assert any("局勢已經變了" in c.value for c in at.caption)


def test_ai_coach_retries_when_stream_is_cut(monkeypatch, tmp_path):
    """回到一半斷線：面板要丟掉半截內容重來，最後顯示完整建議，紀錄裡留下重試次數。"""
    import json

    import core.coach_output as co
    import core.llm_coach as lc
    calls = {"n": 0}
    log = tmp_path / "coach_log.jsonl"

    def flaky_stream(self, ctx):
        calls["n"] += 1
        full = json.dumps({"pick": ctx["recommendations"][0]["comp"], "why": "完整的理由",
                           "actions": ["第一步", "第二步"], "augment": "", "tempo": ""}, ensure_ascii=False)
        if calls["n"] == 1:
            yield full[:25]
            raise lc.CoachInterrupted("Gemini 回到一半忙線中斷了，再按一次試試")
        yield full

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(lc.GeminiCoach, "explain_stream", flaky_stream)
    monkeypatch.setattr(co, "LOG_FILE", log)
    at = start()
    click(at, btn(at, "ask_ai"))
    assert calls["n"] == 2
    assert any("第二步" in m.value for m in at.markdown)
    rec = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert rec["parsed"] and rec["retries"] == 1 and not rec.get("error")
