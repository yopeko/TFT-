"""用 AI Studio（Gemini API）自動分類海克斯，換版本有新海克斯時用。

用法（專案根目錄，需先設定 GEMINI_API_KEY，見 core/llm_coach.py）：
    python -m etl.gemini_classify_augments          # 只分類 augment_tags.json 裡還沒有的海克斯
    python -m etl.gemini_classify_augments --all    # 全部重新分類
結果存到 data/augments/tags_raw/gemini_XX.json，最後自動跑 merge_augment_tags 合併。
提示詞與 prompts/augment_classify.md 相同（「提示詞本文」以下）。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from core.llm_coach import CoachError, GeminiCoach, find_api_key
from etl import merge_augment_tags

ROOT = Path(__file__).resolve().parents[1]
MARK = "## 提示詞本文（從這行以下複製）"


def prompt_template() -> str:
    text = (ROOT / "prompts" / "augment_classify.md").read_text(encoding="utf-8")
    return text.split(MARK, 1)[1].strip()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--all", action="store_true", help="全部重新分類")
    ap.add_argument("--batch", type=int, default=40)
    a = ap.parse_args(argv)

    key = find_api_key()
    if not key:
        print("請先設定環境變數 GEMINI_API_KEY（到 https://aistudio.google.com/apikey 申請）", file=sys.stderr)
        return 1
    augs = json.loads((ROOT / "data/augments/augments_all.json").read_text(encoding="utf-8"))
    tags_path = ROOT / "data/augment_tags.json"
    done = set() if a.all or not tags_path.exists() else \
        {t["id"] for t in json.loads(tags_path.read_text(encoding="utf-8"))}
    todo = [{"id": x["id"], "name": x["name"], "desc": x["desc"], "traits": x["trait_ids"]}
            for x in augs if x["id"] not in done]
    if not todo:
        print("所有海克斯都已分類")
        return 0
    traits = (ROOT / "data/augments/traits.json").read_text(encoding="utf-8")
    tpl = prompt_template().replace("{{TRAITS}}", traits)
    coach = GeminiCoach(key, temperature=0.0, max_output_tokens=8192)
    out_dir = ROOT / "data/augments/tags_raw"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d%H%M")
    for i in range(0, len(todo), a.batch):
        chunk = todo[i:i + a.batch]
        print(f"分類 {i + 1}～{i + len(chunk)} / {len(todo)} ...")
        try:
            reply = coach.ask(tpl.replace("{{BATCH}}", json.dumps(chunk, ensure_ascii=False)),
                              system="你是嚴謹的資料標註員，只輸出要求的 JSON。")
        except CoachError as e:
            print(f"失敗：{e}（已完成的批次仍會合併）", file=sys.stderr)
            break
        (out_dir / f"gemini_{stamp}_{i // a.batch + 1:02d}.json").write_text(reply, encoding="utf-8")
    return merge_augment_tags.main()


if __name__ == "__main__":
    raise SystemExit(main())
