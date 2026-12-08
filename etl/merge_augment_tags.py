"""把 LLM 分類結果合併成 data/augment_tags.json。

用法：把每批 LLM 回覆的 JSON 陣列存成 data/augments/tags_raw/batch_01.json ...（可含 ```json 圍欄），然後
    python -m etl.merge_augment_tags
會檢查欄位與選項、去重，並列出還沒分類到的海克斯。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATEGORIES = {"trait", "tempo", "item", "combat"}
STYLES = {"fast8", "reroll", "any"}
CARRY = {"AD", "AP", "tank", "any"}


def parse_reply(text: str) -> list[dict]:
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1)
    start, end = text.find("["), text.rfind("]")
    return json.loads(text[start:end + 1])


def validate(row: dict) -> tuple[dict | None, str | None]:
    try:
        tag = {
            "id": str(row["id"]),
            "category": str(row["category"]).strip(),
            "comp_style": str(row.get("comp_style") or "any").strip().lower(),
            "carry_type": str(row.get("carry_type") or "any").strip(),
            "traits": [str(t) for t in (row.get("traits") or [])],
        }
    except KeyError as e:
        return None, f"缺欄位 {e}: {row}"
    if tag["carry_type"].lower() == "tank":
        tag["carry_type"] = "tank"
    elif tag["carry_type"].lower() == "any":
        tag["carry_type"] = "any"
    else:
        tag["carry_type"] = tag["carry_type"].upper()
    for k, ok in (("category", CATEGORIES), ("comp_style", STYLES), ("carry_type", CARRY)):
        if tag[k] not in ok:
            return None, f"{tag['id']} 的 {k}={tag[k]} 不在選項 {sorted(ok)}"
    return tag, None


def main() -> int:
    raw_dir = ROOT / "data" / "augments" / "tags_raw"
    files = sorted(raw_dir.glob("*.json")) + sorted(raw_dir.glob("*.txt"))
    if not files:
        print(f"找不到 {raw_dir}/*.json，請先把 LLM 回覆存進去", file=sys.stderr)
        return 1
    tags: dict[str, dict] = {}
    errors = []
    for f in files:
        try:
            rows = parse_reply(f.read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            errors.append(f"{f.name}: 無法解析 JSON（{e}）")
            continue
        for r in rows:
            tag, err = validate(r)
            if err:
                errors.append(f"{f.name}: {err}")
            else:
                tags[tag["id"]] = tag
    out = ROOT / "data" / "augment_tags.json"
    out.write_text(json.dumps(sorted(tags.values(), key=lambda t: t["id"]), ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print(f"合併 {len(tags)} 筆 → {out}")
    all_path = ROOT / "data" / "augments" / "augments_all.json"
    if all_path.exists():
        all_ids = {a["id"] for a in json.loads(all_path.read_text(encoding="utf-8"))}
        missing = sorted(all_ids - set(tags))
        unknown = sorted(set(tags) - all_ids)
        if missing:
            print(f"還沒分類：{len(missing)} 個，例如 {missing[:5]}")
        if unknown:
            print(f"不在 augments_all.json 的 ID（可能是 LLM 打錯）：{unknown[:10]}")
    for e in errors:
        print("  !", e)
    return 0 if not errors else 2


if __name__ == "__main__":
    raise SystemExit(main())
