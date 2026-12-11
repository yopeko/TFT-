"""AI 教練的結構化輸出：解析（含串流途中的半成品 JSON）、幻覺檢查、執行紀錄與統計。

只做純邏輯（不碰 Streamlit、不連網），面板與測試共用。

幻覺檢查的做法：用 MetaTFT 圖鑑的全部中文名稱（英雄、羈絆、裝備、海克斯）當詞庫，
找出 AI 回覆提到的名稱（長的優先、不重疊），再看每個名稱有沒有出現在送給 AI 的 JSON 裡。
沒出現的 = AI 自己加進來的東西（可能是幻覺）。完全捏造、不在詞庫裡的名稱抓不到，這是已知限制。

統計：python -m core.coach_output [data/coach_log.jsonl]
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

FIELDS = ("pick", "why", "actions", "augment", "tempo")
LOG_FILE = Path(__file__).resolve().parents[1] / "data" / "coach_log.jsonl"


# ====================================================================== 解析

def _close_json(s: str) -> str:
    """把被截斷的 JSON 補上缺的引號與括號（不保證合法，交給 json.loads 判斷）。"""
    stack: list[str] = []
    in_str = esc = False
    for ch in s:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack:
            stack.pop()
    if in_str:
        s = s[:-1] if esc else s   # 斷在跳脫字元中間：丟掉那個反斜線
        s += '"'
    return s + "".join(reversed(stack))


def parse_partial_json(text: str, max_trim: int = 200) -> dict[str, Any] | None:
    """解析可能還沒傳完的 JSON 物件，盡量保留已經收到的內容。

    先補齊括號；還是不合法（例如斷在 `"why"` 或 `"why":` 後面）就從尾巴一個字一個字退回去再試。
    解不出物件回 None。
    """
    s = text.strip()
    if s.startswith("```"):          # 模型偶爾包 ```json 圍欄
        s = s.split("\n", 1)[1] if "\n" in s else ""
        s = s.rsplit("```", 1)[0] if s.rstrip().endswith("```") else s
    start = s.find("{")
    if start < 0:
        return None
    s = s[start:]
    for end in range(len(s), max(0, len(s) - max_trim), -1):
        try:
            d = json.loads(_close_json(s[:end].rstrip().rstrip(",:")))
        except ValueError:
            continue
        if isinstance(d, dict):
            return d
    return None


def normalize_advice(d: dict[str, Any] | None) -> dict[str, Any]:
    """補齊欄位、統一型別：pick / why / augment / tempo 是字串，actions 是字串清單。"""
    d = d or {}
    out: dict[str, Any] = {k: str(d.get(k) or "").strip() for k in FIELDS if k != "actions"}
    acts = d.get("actions") or []
    if isinstance(acts, str):
        acts = [acts]
    out["actions"] = [str(a).strip() for a in acts if str(a).strip()]
    return out


def advice_text(a: dict[str, Any]) -> str:
    """結構化建議 → 純文字（給幻覺檢查與紀錄用）。"""
    return "\n".join([a.get("pick", ""), a.get("why", ""), *a.get("actions", []), a.get("augment", ""),
                      a.get("tempo", "")])


# ====================================================================== 幻覺檢查

def game_vocab(lookup: dict[str, Any]) -> set[str]:
    """MetaTFT 圖鑑的所有中文名稱（英雄、羈絆、裝備、海克斯）。少於 2 個字的略過，避免誤判。"""
    names = {str(x.get("name") or "").strip()
             for k in ("units", "traits", "items", "augments") for x in lookup.get(k) or []}
    return {n for n in names if len(n) >= 2 and n != "None"}


def find_mentions(text: str, vocab: Iterable[str]) -> list[str]:
    """回覆裡提到的詞庫名稱，依出現順序。長名稱優先，已被長名稱蓋住的位置不再比對短名稱。"""
    taken = [False] * len(text)
    hits: list[tuple[int, str]] = []
    for name in sorted(set(vocab), key=len, reverse=True):
        i = text.find(name)
        while i != -1:
            if not any(taken[i:i + len(name)]):
                taken[i:i + len(name)] = [True] * len(name)
                hits.append((i, name))
            i = text.find(name, i + 1)
    return list(dict.fromkeys(n for _, n in sorted(hits)))


def check_grounding(advice: dict[str, Any], context: dict[str, Any], vocab: Iterable[str]) -> dict[str, Any]:
    """比對 AI 建議與送出的 JSON。

    回傳 {pick_ok, pick_rank, mentions, ungrounded}：
      pick_ok    : pick 是不是推薦清單裡的陣容
      pick_rank  : pick 是第幾名（不在清單為 None）
      mentions   : 回覆提到的遊戲名稱
      ungrounded : 提到了但 JSON 裡沒有的名稱（可能是幻覺）
    """
    ctx_text = json.dumps(context, ensure_ascii=False)
    comps = [r.get("comp") for r in context.get("recommendations", [])]
    pick = advice.get("pick", "")
    rank = comps.index(pick) + 1 if pick in comps else None
    mentions = find_mentions(advice_text(advice), vocab)
    return {"pick_ok": rank is not None, "pick_rank": rank, "mentions": mentions,
            "ungrounded": [m for m in mentions if m not in ctx_text]}


# ====================================================================== 紀錄與統計

def log_run(record: dict[str, Any], path: Path | None = None) -> None:
    """每次 AI 教練解說附加一行 JSON（本機檔案，已在 .gitignore）。寫不進去就算了，不影響面板。"""
    path = path or LOG_FILE        # 呼叫時才讀，測試可以把 LOG_FILE 換掉
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    """整理成報告用的數字：成功率、結構化解析率、幻覺率、選第幾名、延遲。"""
    ok = [r for r in records if not r.get("error")]
    n = len(ok)

    def avg(key: str) -> float | None:
        xs = [r[key] for r in ok if isinstance(r.get(key), (int, float))]
        return round(sum(xs) / len(xs), 2) if xs else None

    halluc = Counter(m for r in ok for m in r.get("ungrounded") or [])
    return {
        "runs": len(records), "errors": len(records) - n,
        "parsed_rate": round(sum(bool(r.get("parsed")) for r in ok) / n, 3) if n else None,
        "pick_ok_rate": round(sum(bool(r.get("pick_ok")) for r in ok) / n, 3) if n else None,
        "hallucination_rate": round(sum(bool(r.get("ungrounded")) for r in ok) / n, 3) if n else None,
        "pick_rank": dict(sorted(Counter(str(r.get("pick_rank")) for r in ok).items())),
        "avg_first_token_s": avg("first_token_s"), "avg_total_s": avg("total_s"),
        "top_ungrounded": halluc.most_common(10),
        "models": dict(Counter(r.get("model", "") for r in records)),
    }


def load_log(path: Path = LOG_FILE) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


if __name__ == "__main__":
    p = Path(sys.argv[1]) if len(sys.argv) > 1 else LOG_FILE
    recs = load_log(p)
    if not recs:
        print(f"還沒有紀錄：{p}（在面板按幾次「AI 教練解說」後再跑）")
    else:
        print(json.dumps(summarize(recs), ensure_ascii=False, indent=2))
