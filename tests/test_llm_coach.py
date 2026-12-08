"""AI 教練（Gemini）：用假的 HTTP 測，不會真的連網、不用金鑰。"""
from __future__ import annotations

import io
import json
import urllib.error

import pytest

from core.llm_coach import CoachError, GeminiCoach, build_prompt, extract_text, find_api_key


def ok(text: str) -> dict:
    return {"candidates": [{"content": {"parts": [{"text": "（思考）", "thought": True}, {"text": text}]}}]}


def http_error(code: int, msg: str = "") -> urllib.error.HTTPError:
    body = io.BytesIO(json.dumps({"error": {"message": msg}}).encode())
    return urllib.error.HTTPError("u", code, "err", {}, body)


def test_extract_text_skips_thoughts():
    assert extract_text(ok("走古典樂")) == "走古典樂"


def test_extract_text_blocked():
    with pytest.raises(CoachError):
        extract_text({"promptFeedback": {"blockReason": "SAFETY"}})


def test_explain_sends_context_and_system_prompt():
    calls = []

    def fake(method, url, key, body=None):
        calls.append((method, url, key, body))
        return ok("第一行建議")

    coach = GeminiCoach("KEY", model="m1", http=fake)
    assert coach.explain({"player": {"augments": ["X"]}}) == "第一行建議"
    method, url, key, body = calls[0]
    assert method == "POST" and url.endswith("/models/m1:generateContent") and key == "KEY"
    assert "TFT" in body["systemInstruction"]["parts"][0]["text"]
    assert '"augments": ["X"]' in body["contents"][0]["parts"][0]["text"]


def test_model_404_falls_back_to_listed_flash():
    def fake(method, url, key, body=None):
        if method == "GET":
            return {"models": [
                {"name": "models/gemini-9-flash-image", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-9-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-9-flash", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-9-pro", "supportedGenerationMethods": ["generateContent"]},
            ]}
        if "/models/old:" in url:
            raise http_error(404)
        return ok("換模型成功")

    coach = GeminiCoach("KEY", model="old", http=fake)
    assert coach.explain({}) == "換模型成功" and coach.model == "gemini-9-flash-lite"


@pytest.mark.parametrize("code,word", [(429, "額度"), (403, "金鑰"), (502, "HTTP 502"), (503, "忙線")])
def test_http_errors_become_readable(code, word):
    def fake(*a, **k):
        raise http_error(code, "detail")

    with pytest.raises(CoachError, match=word):
        GeminiCoach("KEY", model="m", http=fake).explain({})


def test_find_api_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr("core.llm_coach.SECRETS_FILE", __import__("pathlib").Path("no-such-file.toml"))
    assert find_api_key({}) is None
    assert find_api_key({"GEMINI_API_KEY": " abc "}) == "abc"
    monkeypatch.setenv("GEMINI_API_KEY", "env")
    assert find_api_key(None) == "env"


def test_prompt_is_json():
    p = build_prompt({"a": "中文"})
    assert json.loads(p.split("\n", 1)[1]) == {"a": "中文"}


def test_find_api_key_reads_secrets_file(monkeypatch, tmp_path):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    f = tmp_path / "secrets.toml"
    f.write_text('GEMINI_API_KEY = "from-file"\n', encoding="utf-8")
    monkeypatch.setattr("core.llm_coach.SECRETS_FILE", f)
    assert find_api_key(None) == "from-file"


def test_busy_model_retries_then_uses_backup():
    calls = []

    def fake(method, url, key, body=None):
        if method == "GET":
            return {"models": [{"name": "models/gemini-9-flash", "supportedGenerationMethods": ["generateContent"]},
                               {"name": "models/gemini-9-flash-lite", "supportedGenerationMethods": ["generateContent"]}]}
        calls.append(url)
        if "/models/busy:" in url or "/models/gemini-9-flash:" in url:
            raise http_error(503)
        return ok("備用成功")

    coach = GeminiCoach("KEY", model="busy", http=fake, retry_wait=0)
    assert coach.explain({}) == "備用成功"
    assert sum("/models/busy:" in u for u in calls) == 2      # 忙線先重試一次


def test_all_busy_gives_readable_error():
    def fake(method, url, key, body=None):
        if method == "GET":
            return {"models": []}
        raise http_error(503)

    with pytest.raises(CoachError, match="忙線"):
        GeminiCoach("KEY", model="busy", http=fake, retry_wait=0).explain({})
