"""AI 教練結構化輸出：半成品 JSON 解析、幻覺檢查、紀錄統計。"""
from __future__ import annotations

import json

from core.coach_output import (check_grounding, find_mentions, game_vocab, load_log, log_run, normalize_advice,
                               parse_partial_json, summarize)

FULL = {"pick": "編舞者 阿璃 梅爾", "why": "裝備最合", "actions": ["合無盡之刃給梅爾", "選秀拿暴風之劍"],
        "augment": "", "tempo": "4-1 升 8"}


def test_parse_complete_json():
    assert parse_partial_json(json.dumps(FULL, ensure_ascii=False)) == FULL


def test_parse_every_prefix_never_crashes_and_keeps_order():
    """串流每收到一個字都解析一次：不會出錯，而且已經完整的欄位都保留。"""
    s = json.dumps(FULL, ensure_ascii=False)
    for i in range(len(s) + 1):
        d = parse_partial_json(s[:i])
        assert d is None or list(d) == list(FULL)[:len(d)]
    assert parse_partial_json(s[: s.index("合無盡") + 3])["actions"] == ["合無盡"]


def test_parse_cut_after_key_or_colon():
    assert parse_partial_json('{"pick": "A", "why"') == {"pick": "A"}
    assert parse_partial_json('{"pick": "A", "why": ') == {"pick": "A"}
    assert parse_partial_json('{"pick": "A\\') == {"pick": "A"}       # 斷在跳脫字元


def test_parse_code_fence_and_garbage():
    assert parse_partial_json('```json\n{"pick": "A"}\n```') == {"pick": "A"}
    assert parse_partial_json("走第一名") is None


def test_normalize_fills_missing_fields():
    a = normalize_advice({"pick": " A ", "actions": "只有一條"})
    assert a == {"pick": "A", "why": "", "augment": "", "tempo": "", "actions": ["只有一條"]}
    assert normalize_advice(None)["actions"] == []


def test_game_vocab_skips_short_and_none():
    lk = {"units": [{"name": "梅爾"}, {"name": "瑞"}], "items": [{"name": "None"}, {"name": "無盡之刃"}]}
    assert game_vocab(lk) == {"梅爾", "無盡之刃"}


def test_find_mentions_prefers_longest():
    vocab = {"無盡之刃", "無盡", "暴風之劍", "梅爾"}
    assert find_mentions("先合無盡之刃給梅爾，再拿暴風之劍", vocab) == ["無盡之刃", "梅爾", "暴風之劍"]


CTX = {"player": {"completed_items_zh": ["無盡之刃"]},
       "recommendations": [{"comp": "編舞者 阿璃 梅爾", "units": ["梅爾（主C）"]}, {"comp": "K/DA 古拉格斯"}]}
VOCAB = {"無盡之刃", "梅爾", "暴風之劍", "古拉格斯", "鬼索的狂暴之刃"}


def test_grounded_advice_passes():
    chk = check_grounding({**FULL, "actions": ["合無盡之刃給梅爾"]}, CTX, VOCAB)
    assert chk["pick_ok"] and chk["pick_rank"] == 1 and chk["ungrounded"] == []
    assert set(chk["mentions"]) == {"梅爾", "無盡之刃"}


def test_ungrounded_names_are_flagged():
    a = {**FULL, "pick": "亂編的陣容", "actions": ["合鬼索的狂暴之刃給梅爾", "拿暴風之劍"]}
    chk = check_grounding(a, CTX, VOCAB)
    assert not chk["pick_ok"] and chk["pick_rank"] is None
    assert chk["ungrounded"] == ["鬼索的狂暴之刃", "暴風之劍"]


def test_log_and_summarize(tmp_path):
    p = tmp_path / "log.jsonl"
    log_run({"model": "m", "parsed": True, "pick_ok": True, "pick_rank": 1, "ungrounded": [],
             "first_token_s": 1.0, "total_s": 3.0}, p)
    log_run({"model": "m", "parsed": True, "pick_ok": True, "pick_rank": 2, "ungrounded": ["暴風之劍"],
             "first_token_s": 2.0, "total_s": 5.0}, p)
    log_run({"model": "m", "error": "忙線"}, p)
    s = summarize(load_log(p))
    assert s["runs"] == 3 and s["errors"] == 1
    assert s["hallucination_rate"] == 0.5 and s["parsed_rate"] == 1.0
    assert s["pick_rank"] == {"1": 1, "2": 1} and s["avg_total_s"] == 4.0
    assert s["top_ungrounded"] == [("暴風之劍", 1)]


def test_summarize_empty():
    assert summarize([])["runs"] == 0
