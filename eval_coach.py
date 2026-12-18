"""AI 教練多情境評估：python eval_coach.py [次數=24]

用固定亂數種子產生不同的局內狀態（散件、成裝、海克斯、回合、等級、金幣、血量、場上戰力），
每個情境走和面板相同的流程：rank_comps → to_llm_context → Gemini 結構化串流 → 幻覺檢查，
結果一行一筆寫到 data/coach_eval.jsonl，最後印出統計（成功率、JSON 解析率、幻覺率、選第幾名、延遲）。

會用到 Gemini 免費額度（每個情境一次呼叫），情境之間會停幾秒避免超過每分鐘上限。
"""
from __future__ import annotations

import json
import random
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from core.coach_output import check_grounding, game_vocab, log_run, normalize_advice, parse_partial_json, summarize
from core.llm_coach import CoachError, CoachInterrupted, GeminiCoach, find_api_key
from core.matcher import rank_comps, to_llm_context
from core.models import MetaDB, PlayerState, item_kind

ROOT = Path(__file__).parent
OUT = ROOT / "data" / "coach_eval.jsonl"
TRIES = 3
STAGES = ["2-3", "2-6", "3-2", "3-5", "4-1", "4-2", "4-5", "5-1"]
LEVEL_AT = {"2": (4, 5), "3": (5, 7), "4": (7, 8), "5": (8, 9)}      # 階段 → 合理的等級範圍


def scenarios(db: MetaDB, n: int, seed: int = 19) -> list[PlayerState]:
    rng = random.Random(seed)
    meta = json.loads((ROOT / "data/daily_meta.json").read_text(encoding="utf-8"))
    comps = [c for c in meta["components"] if "Spatula" not in c and "FryingPan" not in c]
    items = [i for i in meta["item_recipes"] if item_kind(i) == "normal"]
    augs = sorted(db.augment_tags)
    out = []
    for k in range(n):
        stage = STAGES[k % len(STAGES)]
        lo, hi = LEVEL_AT[stage[0]]
        full = k % 3 != 0                    # 每三個情境有一個只填裝備（不填等級金幣血量），測沒填資料的情況
        out.append(PlayerState(
            loose_components=Counter(rng.choices(comps, k=rng.randint(2, 6))),
            completed_items=rng.sample(items, rng.randint(0, 2)),
            augments=rng.sample(augs, rng.randint(0, 2)),
            stage=stage if k % 6 != 5 else None,
            level=rng.randint(lo, hi) if full else None,
            gold=rng.choice([4, 12, 24, 36, 50, 62]) if full else None,
            hp=rng.choice([22, 35, 48, 60, 74, 88]) if full else None,
            board=rng.choice(["weak", "even", "strong"]) if full else None,
        ))
    return out


def run_one(db: MetaDB, coach: GeminiCoach, vocab: set[str], state: PlayerState, idx: int) -> dict:
    ordered = rank_comps(db, state)
    ctx = to_llm_context(db, state, ordered)
    rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "case": idx, "stage": state.stage,
           "filled": state.level is not None, "top_comp": ordered[0].name if ordered else ""}
    buf, chunks, first, t0 = "", 0, None, time.monotonic()
    for attempt in range(TRIES):            # 和面板一樣：回到一半斷線就整段重來
        buf, chunks, err = "", 0, None
        try:
            for piece in coach.explain_stream(ctx):
                first = first if first is not None else round(time.monotonic() - t0, 2)
                buf += piece
                chunks += 1
            break
        except CoachInterrupted as e:
            err = e
            rec["retries"] = attempt + 1
            time.sleep(1.0)
        except CoachError as e:
            err = e
            break
    if err is not None:
        return {**rec, "model": coach.model, "error": str(err)}
    try:
        d, parsed = json.loads(buf), True
    except ValueError:
        d, parsed = parse_partial_json(buf), False
    parsed = parsed and isinstance(d, dict)
    advice = normalize_advice(d) if isinstance(d, dict) else None
    chk = check_grounding(advice or {"why": buf}, ctx, vocab)
    return {**rec, "model": coach.model, "schema": coach.schema_used, "parsed": parsed,
            "pick": (advice or {}).get("pick", ""), "pick_ok": chk["pick_ok"], "pick_rank": chk["pick_rank"],
            "mentions": len(chk["mentions"]), "ungrounded": chk["ungrounded"], "chunks": chunks,
            "first_token_s": first, "total_s": round(time.monotonic() - t0, 2), "advice": advice}


def main() -> None:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 24
    key = find_api_key()
    if not key:
        sys.exit("還沒設定 GEMINI_API_KEY（雙擊「設定AI金鑰.bat」）")
    db = MetaDB.load(ROOT / "data/daily_meta.json", ROOT / "data/augment_tags.json",
                     ROOT / "data/augment_tiers.json", ROOT / "data/augments/augments_all.json")
    vocab = game_vocab(json.loads((ROOT / "data/metatft_lookup_zh_tw.json").read_text(encoding="utf-8")))
    coach = GeminiCoach(key)
    OUT.unlink(missing_ok=True)
    recs = []
    for i, state in enumerate(scenarios(db, n), 1):
        r = run_one(db, coach, vocab, state, i)
        recs.append(r)
        log_run(r, OUT)
        flag = "錯誤 " + r["error"] if r.get("error") else \
            f"第 {r['pick_rank']} 名 {r['pick']}｜未核對到 {r['ungrounded'] or '無'}｜{r['total_s']} 秒"
        print(f"[{i:>2}/{n}] {r['stage'] or '沒填回合'} {flag}", flush=True)
        time.sleep(4.5)
    print(json.dumps(summarize(recs), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
