"""LLM 局內解說：把推薦結果（matcher.to_llm_context）交給 Google AI Studio 的 Gemini API，產生白話建議。

金鑰（到 https://aistudio.google.com/apikey 免費申請），擇一：
  1. 專案根目錄建 .streamlit/secrets.toml，內容：GEMINI_API_KEY = "你的金鑰"
  2. 環境變數 GEMINI_API_KEY
  （命令列工具 etl.gemini_classify_augments 也會讀 secrets.toml）
模型預設 gemini-flash-lite-latest（Google 維護的最新 Flash-Lite 別名，回應最快）；可用 GEMINI_MODEL 換掉。
模型名失效或忙線時會自動查可用模型清單，改用其他 Flash（lite 優先）。

只用 Python 標準庫（urllib），不需要另外安裝套件。
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, TypeVar

T = TypeVar("T")

API = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_MODEL = "gemini-flash-lite-latest"   # 實測約 4 秒；flash 版常忙線或思考 40 秒以上
SECRETS_FILE = Path(__file__).resolve().parents[1] / ".streamlit" / "secrets.toml"

_RULES = """你是《聯盟戰棋》（TFT）高端教練，在玩家打牌時用副螢幕給「馬上能照做」的建議。
你會收到 JSON：player 是玩家目前的散件、成裝、海克斯，以及有填的話：回合、等級、金幣、血量、主力英雄張數（units）、
場上戰力自評（board：weak／even／strong）。recommendations 是推薦系統依「預估名次」（expected_placement，越小越好）
排好的前幾名陣容，含陣容英雄、主力出裝、立即可合的裝備、缺的散件、徽章／神器、高同行警示、海克斯契合說明，以及 forecast 三項估計：
strength_placement（到位後大概第幾名）、reach（主力到位率 p、一般玩家的 typical_p、說明 note）、
survive（撐到刷牌回合、刷完再站穩幾場的機率 p、說明 note）。reach 或 survive 是 null 代表玩家沒填對應資料，不要談它。

規則：
- 只根據 JSON 裡的資料講，不要編造英雄、裝備或數據；JSON 沒有的就不要提。提到英雄、裝備、海克斯時用 JSON 裡的中文名稱。
- 用繁體中文，不要開場白和結語。
- 選陣容：通常是第 1 名；如果第 1 名有高同行警示、第 2 名預估名次差不到 0.2，可以建議第 2 名並說原因。
- forecast 都是估計值，講的時候用「大約」。reach.note 開頭的刷牌時機（「現在刷」或「存到 X 再刷」）已經把金幣、等級、
  血量一起算過，節奏建議照它講，不要給相反的時機；reach.p 明顯低於 typical_p 時說出缺的是錢、等級、張數，還是血太少等不到後期的牌，
  survive.p 低於 0.6 時提醒血量危險、不能比 note 的時機更晚。
- 回合時機（很重要）：playstyle「Reroll (lvl 5)」= 1 費賭（2-5～3-2 D 牌）、「lvl 6」= 2 費賭（3-1～3-5）、
  「lvl 7」= 3 費賭（4-1 左右）、Fast 8 / Fast 9 = 存錢上高等搜高費卡。過了賭牌時間就不要建議轉那套賭陣；
  有 stage_note 的陣容代表時機已過，只有在 player 明確有該陣容 2 星主力時才可以提。沒有回合資訊就不要談時機。"""

SYSTEM_PROMPT = _RULES + """

輸出格式：總共 4～6 行純文字，每行一個重點。
- 第 1 行：建議走哪套。
- 接著：現在該合什麼裝備給誰、選秀或野怪優先拿哪個散件、手上用不到的成裝怎麼處理。
- 有海克斯時，一句話說它跟這套合不合。
- 有回合資訊時，依回合給一句節奏建議（例：3-2 前別把錢花光、4-1 升 8 搜卡）。"""

STRUCTURED_PROMPT = _RULES + """

輸出格式：只輸出一個 JSON 物件，欄位依序如下，每個字串都要短（一句話）：
- pick：建議走的陣容，必須和 recommendations 裡某個 comp 一字不差。
- why：為什麼選這套。
- actions：2～4 條馬上能做的事（現在該合什麼給誰、選秀或野怪優先拿哪個散件、手上用不到的成裝怎麼處理）。
- augment：有海克斯時說它跟這套合不合；沒有海克斯就給空字串。
- tempo：有回合資訊時給一句節奏建議（例：3-2 前別把錢花光、4-1 升 8 搜卡）；沒有回合資訊就給空字串。"""

ADVICE_FIELDS = ("pick", "why", "actions", "augment", "tempo")


def coach_schema(comp_names: list[str]) -> dict[str, Any]:
    """Gemini responseSchema（OpenAPI 子集）。pick 限定為推薦清單裡的陣容名，從源頭擋掉亂編的陣容。"""
    pick: dict[str, Any] = {"type": "STRING", "description": "建議走的陣容（recommendations 的 comp）"}
    names = list(dict.fromkeys(n for n in comp_names if n))
    if names:
        pick.update(format="enum", enum=names)
    s = {"type": "STRING"}
    return {
        "type": "OBJECT",
        "properties": {
            "pick": pick,
            "why": {**s, "description": "為什麼選這套，一句話"},
            "actions": {"type": "ARRAY", "items": s, "description": "2～4 條馬上能做的事"},
            "augment": {**s, "description": "海克斯跟這套合不合；沒有海克斯就空字串"},
            "tempo": {**s, "description": "依回合的節奏建議；沒有回合資訊就空字串"},
        },
        "required": list(ADVICE_FIELDS),
        "propertyOrdering": list(ADVICE_FIELDS),   # 串流時依這個順序出現，面板可以邊收邊排版
    }


class CoachError(RuntimeError):
    """給面板顯示的錯誤（已經是使用者看得懂的中文）。"""


class CoachInterrupted(CoachError):
    """串流回到一半就斷了：Gemini 忙線時會先回 HTTP 200、送出幾段文字，之後才在串流裡塞一個 error 事件。
    這時已經收到的 JSON 只有半截，呼叫端應該丟掉、整段重來（面板最多重試 2 次）。"""


def build_prompt(context: dict[str, Any]) -> str:
    return "目前局勢（JSON）：\n" + json.dumps(context, ensure_ascii=False)


def extract_text(resp: dict[str, Any]) -> str:
    """從 generateContent 回應取出文字；被擋下或沒有內容時丟 CoachError。"""
    for cand in resp.get("candidates") or []:
        parts = (cand.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        if text.strip():
            return text.strip()
    reason = (resp.get("promptFeedback") or {}).get("blockReason") or \
        ((resp.get("candidates") or [{}])[0].get("finishReason"))
    raise CoachError(f"Gemini 沒有回傳內容（{reason or '原因不明'}），再按一次試試")


def chunk_text(resp: dict[str, Any]) -> str:
    """串流的一個片段 → 文字（略過思考內容；沒有文字回空字串）。"""
    cands = resp.get("candidates") or []
    parts = ((cands[0] if cands else {}).get("content") or {}).get("parts") or []
    return "".join(p.get("text", "") for p in parts if not p.get("thought"))


def _http(method: str, url: str, key: str, body: dict | None = None, timeout: float = 30) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"x-goog-api-key": key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def read_events(lines: Iterable[bytes]) -> Iterator[dict[str, Any]]:
    """streamGenerateContent 的回應 → 一個個 GenerateContentResponse 片段。

    alt=sse 時每個片段是一行 `data: {...}`；若伺服器回的不是 SSE（整包 JSON 或 JSON 陣列），收完再整包解析。
    """
    other: list[str] = []
    seen = False
    for raw in lines:
        line = raw.decode("utf-8").rstrip("\r\n")
        if line.startswith("data:"):
            payload = line[5:].strip()
            if payload and payload != "[DONE]":
                seen = True
                yield json.loads(payload)
        elif line.strip():
            other.append(line)
    if not seen and other:
        data = json.loads("\n".join(other))
        yield from (data if isinstance(data, list) else [data])


def _http_stream(url: str, key: str, body: dict, timeout: float = 60) -> Iterator[dict[str, Any]]:
    """送出請求並回傳片段迭代器。連線就失敗（404、503…）會在這裡直接丟出，呼叫端才能換模型。"""
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"x-goog-api-key": key, "Content-Type": "application/json"})
    resp = urllib.request.urlopen(req, timeout=timeout)

    def events() -> Iterator[dict[str, Any]]:
        with resp:
            yield from read_events(resp)
    return events()


def readable_error(e: Exception) -> CoachError:
    """網路／HTTP 錯誤 → 面板看得懂的中文。"""
    if isinstance(e, urllib.error.HTTPError):
        detail = ""
        try:
            detail = json.loads(e.read().decode("utf-8")).get("error", {}).get("message", "")
        except Exception:  # noqa: BLE001
            pass
        if e.code == 429:
            return CoachError("已用完 AI Studio 免費額度（每分鐘或每天上限），等一下再按")
        if e.code in (500, 503):
            return CoachError("Gemini 目前太多人用（忙線），換了備用模型也一樣，過一下再按")
        if e.code in (400, 401, 403):
            return CoachError(f"API 金鑰或請求有問題（HTTP {e.code}）：{detail[:150]}")
        return CoachError(f"Gemini 回傳錯誤 HTTP {e.code}：{detail[:150]}")
    if isinstance(e, urllib.error.URLError):
        return CoachError(f"連不到 Gemini（{e.reason}），檢查網路")
    if isinstance(e, TimeoutError):
        return CoachError("Gemini 回應逾時，再按一次試試")
    return CoachError(f"Gemini 回應看不懂（{type(e).__name__}），再按一次試試")


def find_api_key(secrets: Any = None) -> str | None:
    if secrets is not None:
        try:
            k = secrets.get("GEMINI_API_KEY")
            if k:
                return str(k).strip()
        except Exception:  # noqa: BLE001  沒有 secrets.toml 時 streamlit 會丟錯
            pass
    env = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    if env:
        return env
    toml = SECRETS_FILE.read_text(encoding="utf-8") if SECRETS_FILE.exists() else ""   # 給命令列工具用
    m = re.search(r"""^\s*GEMINI_API_KEY\s*=\s*["']([^"']+)["']""", toml, re.M)
    return m.group(1).strip() if m else None


@dataclass
class GeminiCoach:
    api_key: str
    model: str = field(default_factory=lambda: os.environ.get("GEMINI_MODEL", DEFAULT_MODEL))
    temperature: float = 0.4
    max_output_tokens: int = 2048
    http: Callable[..., dict[str, Any]] = _http   # 測試時換成假的
    stream_http: Callable[..., Iterator[dict[str, Any]]] = _http_stream   # 同上（串流）
    retry_wait: float = 1.5
    schema_used: bool = True          # 上一次串流是否真的用了 responseSchema（API 不收時會退回只要求 JSON）

    def _body(self, system: str, user: str, schema: dict | None = None) -> dict[str, Any]:
        gen: dict[str, Any] = {"temperature": self.temperature, "maxOutputTokens": self.max_output_tokens}
        if schema is not None:
            gen.update(responseMimeType="application/json", responseSchema=schema)
        return {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": gen,
        }

    def _generate(self, model: str, system: str, user: str) -> dict[str, Any]:
        return self.http("POST", f"{API}/models/{model}:generateContent", self.api_key, self._body(system, user))

    def flash_models(self) -> list[str]:
        """可用清單中支援 generateContent 的 Flash 模型（lite 優先，因為回應最快；正式版排在 preview／exp 前）。"""
        models = self.http("GET", f"{API}/models?pageSize=200", self.api_key).get("models", [])
        names = [m["name"].split("/", 1)[-1] for m in models
                 if "generateContent" in (m.get("supportedGenerationMethods") or [])
                 and "flash" in m.get("name", "") and not re.search(r"image|tts|audio|live|embed", m["name"])]
        return sorted(names, key=lambda n: ("lite" not in n, "preview" in n or "exp" in n, n))

    def pick_flash_model(self) -> str | None:
        names = self.flash_models()
        return names[0] if names else None

    def _with_fallback(self, call: Callable[[str], T]) -> T:
        """404（模型名失效）或 500/503（模型忙線）時，改用其他可用的 Flash 模型，最多試 3 個。

        call(model) 發出請求；成功就記住這個模型。
        """
        tried: list[str] = []
        backups: list[str] | None = None
        model = self.model
        while True:
            tried.append(model)
            try:
                out = call(model)
                self.model = model
                return out
            except urllib.error.HTTPError as e:
                if e.code not in (404, 500, 503) or len(set(tried)) >= 3:
                    raise
                if e.code != 404 and len(tried) == 1:
                    time.sleep(self.retry_wait)       # 忙線先等一下重試同一個
                    tried.append(model)
                    try:
                        out = call(model)
                        self.model = model
                        return out
                    except urllib.error.HTTPError as e2:
                        if e2.code not in (404, 500, 503):
                            raise
                if backups is None:
                    backups = self.flash_models()
                nxt = next((m for m in backups if m not in tried), None)
                if nxt is None:
                    if e.code == 404:
                        raise CoachError(f"找不到模型 {self.model}，也查不到可用的 Flash 模型") from e
                    raise
                model = nxt

    def ask(self, user: str, system: str = SYSTEM_PROMPT) -> str:
        try:
            return self._with_fallback(lambda m: extract_text(self._generate(m, system, user)))
        except (urllib.error.URLError, TimeoutError) as e:
            raise readable_error(e) from e

    def explain(self, context: dict[str, Any]) -> str:
        """純文字解說（一次回傳）。面板改用 explain_stream；這個留給命令列與舊用法。"""
        return self.ask(build_prompt(context))

    def _open_stream(self, model: str, body: dict[str, Any]) -> Iterator[dict[str, Any]]:
        url = f"{API}/models/{model}:streamGenerateContent?alt=sse"
        try:
            events = self.stream_http(url, self.api_key, body)
            self.schema_used = "responseSchema" in body["generationConfig"]
            return events
        except urllib.error.HTTPError as e:
            # 400 可能是這個模型不收 responseSchema：拿掉 schema（仍要求 JSON，格式寫在提示詞裡）再試一次
            if e.code != 400 or "responseSchema" not in body["generationConfig"]:
                raise
            gen = {k: v for k, v in body["generationConfig"].items() if k != "responseSchema"}
            events = self.stream_http(url, self.api_key, {**body, "generationConfig": gen})
            self.schema_used = False
            return events

    def explain_stream(self, context: dict[str, Any]) -> Iterator[str]:
        """結構化（JSON schema）＋串流解說：邊收邊 yield 文字片段，接起來是一個 JSON 物件
        （欄位見 ADVICE_FIELDS，解析用 core.coach_output.parse_partial_json）。

        連線失敗時照 ask 的規則換模型；錯誤一律轉成 CoachError。
        """
        names = [r.get("comp", "") for r in context.get("recommendations", [])]
        body = self._body(STRUCTURED_PROMPT, build_prompt(context), coach_schema(names))
        got, last = False, None
        try:
            for ev in self._with_fallback(lambda m: self._open_stream(m, body)):
                if ev.get("error"):        # 串流途中才回的錯誤（多半是 503 忙線）；不處理的話會把半截回覆當成完整的
                    raise CoachInterrupted("Gemini 回到一半忙線中斷了，再按一次試試")
                last = ev
                text = chunk_text(ev)
                if text:
                    got = True
                    yield text
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            raise readable_error(e) from e
        if not got:
            extract_text(last or {})   # 沒有任何文字：丟出帶原因（例如被安全機制擋下）的 CoachError
