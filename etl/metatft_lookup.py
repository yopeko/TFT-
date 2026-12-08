"""MetaTFT 靜態圖鑑（主資料）→ 海克斯批次檔、裝備合成表、daily_meta ID 檢查。

CommunityDragon 目前還沒收錄 Set 19，所以改用 MetaTFT 的圖鑑：
    https://data.metatft.com/lookups/TFTSet19_latest_zh_tw.json
內含英雄、羈絆、裝備、海克斯（繁中名稱、說明、稀有度、出現回合、數值表），ID 與 MetaTFT API 相同（DA_ 開頭）。

用法（專案根目錄）：
    python -m etl.metatft_lookup                        # 下載（快取到 data/metatft_lookup_zh_tw.json）並輸出 data/augments/
    python -m etl.metatft_lookup --refresh              # 強制重新下載
    python -m etl.metatft_lookup --check-meta data/daily_meta.json   # 檢查 Mock 的英雄／羈絆／裝備／海克斯 ID
    python -m etl.metatft_lookup --sync-items data/daily_meta.json   # 用圖鑑重寫 daily_meta 的散件、合成表、裝備中文名
只用 Python 標準庫。輸出格式與 etl/extract_augments.py 相同，後續的 LLM 分類流程不變。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any

from core.models import item_kind
from etl.extract_augments import write_outputs

ROOT = Path(__file__).resolve().parents[1]
URL = "https://data.metatft.com/lookups/{set}_latest_{lang}.json"
DEFAULT_SET = "TFTSet19"


# ------------------------------------------------------------------ 讀檔

def load_lookup(path: str | None = None, cache: Path | None = None, set_name: str = DEFAULT_SET,
                lang: str = "zh_tw", refresh: bool = False) -> dict[str, Any]:
    if path:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    cache = cache or ROOT / "data" / f"metatft_lookup_{lang}.json"
    if refresh or not cache.exists():
        url = URL.format(set=set_name, lang=lang)
        print(f"下載 {url} ...", file=sys.stderr)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=120) as r:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(r.read())
        print(f"已存到 {cache}", file=sys.stderr)
    return json.loads(cache.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ 說明文字代入

def _fmt(v: float) -> str:
    v = round(float(v), 2)
    return str(int(v)) if v == int(v) else f"{v:g}"


def _curve_value(table: dict[str, Any], row: str) -> float | None:
    """curveTable 的值是 [[等級, 數值], ...]，取第一組（大多數海克斯只有一組）。"""
    for k, v in (table or {}).items():
        if k.lower() == row.lower() and v and isinstance(v[0], (list, tuple)) and len(v[0]) == 2:
            return float(v[0][1])
    return None


def fill_desc(desc: str, curve_table: dict[str, Any] | None) -> str:
    def repl(m: re.Match) -> str:
        attrs = dict(re.findall(r'(\w+)="([^"]*)"', m.group(1)))
        row = attrs.get("row", "")
        val = _curve_value(curve_table or {}, row)
        if val is None:
            return f"[{row}]"
        return _fmt(val * 100) + "%" if attrs.get("format") == "percent" else _fmt(val)

    s = re.sub(r"<TFTCurveTable\b([^>]*)/>", repl, desc or "")
    s = re.sub(r"<br\s*/?>|\r?\n", " ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\s+", " ", s).strip()


# ------------------------------------------------------------------ 抽取

def trait_names(lookup: dict[str, Any]) -> dict[str, str]:
    return {t["apiName"]: t.get("name") or t["apiName"] for t in lookup.get("traits", [])}


def auto_tag(a: dict[str, Any]) -> dict[str, Any]:
    """從圖鑑的遊戲內標籤推出不需要 LLM 的分類線索。

    comp_style：Augment.Category.Reroll → reroll；Augment.Property.GrantsXP → fast8
    units     ：英雄專屬海克斯（DA_Annie19_HeroAugment）→ 對應英雄 ID
    """
    tags = a.get("tags") or []
    style = "reroll" if "Augment.Category.Reroll" in tags else (
        "fast8" if "Augment.Property.GrantsXP" in tags else "any")
    m = re.fullmatch(r"(DA_[A-Za-z]+19)_HeroAugment", a.get("apiName", ""))
    return {"comp_style": style, "units": [m.group(1)] if m else []}


def extract_augments(lookup: dict[str, Any]) -> tuple[list[dict], dict[str, str]]:
    tnames = trait_names(lookup)
    out, seen = [], set()
    for a in lookup.get("augments", []):
        api = str(a.get("apiName", ""))
        name = (a.get("name") or "").strip()
        if not api or api in seen or not name or api.endswith("_Override"):
            continue
        seen.add(api)
        traits = [t for t in (a.get("associatedTraits") or []) if t]
        out.append({
            "id": api,
            "name": name,
            "desc": fill_desc(a.get("desc", ""), a.get("curveTable") or a.get("curveValues")),
            "trait_ids": traits,
            "traits": [tnames.get(t, t) for t in traits],
            "generic": False,
            "rarity": a.get("rarity"),
            "rounds": a.get("rounds") or [],
            "en_name": a.get("en_name"),
            "auto": auto_tag(a),
        })
    out.sort(key=lambda x: x["id"])
    return out, tnames


def item_tables(lookup: dict[str, Any]) -> tuple[list[str], dict[str, list[str]], dict[str, str]]:
    """回傳（散件清單, 合成表, 中文名）。合成表只收剛好兩個散件組成的裝備；中文名另含所有徽章與神器。"""
    items = lookup.get("items", [])
    components = sorted(i["apiName"] for i in items if i["apiName"].startswith("DA_Component_"))
    comp_set = set(components)
    recipes = {i["apiName"]: list(i["composition"]) for i in items
               if len(i.get("composition") or []) == 2 and set(i["composition"]) <= comp_set}
    names = {i["apiName"]: i.get("name") or i["apiName"] for i in items
             if i["apiName"] in comp_set or i["apiName"] in recipes or item_kind(i["apiName"]) != "normal"}
    return components, recipes, names


# ------------------------------------------------------------------ 檢查 / 同步 daily_meta

def check_meta(lookup: dict[str, Any], meta_path: Path) -> list[str]:
    meta = json.loads(Path(meta_path).read_text(encoding="utf-8"))
    units = {u["apiName"] for u in lookup.get("units", [])}
    traits = set(trait_names(lookup))
    items = {i["apiName"] for i in lookup.get("items", [])}
    augs = {a["apiName"] for a in lookup.get("augments", [])}
    problems = []
    for c in meta.get("comps", []):
        for u in c.get("units", []):
            if u["unit_id"] not in units:
                problems.append(f"英雄 {u['unit_id']} ({u.get('name')}) 不在 MetaTFT 圖鑑")
            for it in (*u.get("bis_items", []), *u.get("alt_items", []),
                       *u.get("emblem_items", []), *u.get("artifact_items", [])):
                if it not in items:
                    problems.append(f"裝備 {it}（{u.get('name')}）不在 MetaTFT 圖鑑")
        aug = c.get("augments", {})
        for t in aug.get("synergy_traits", []):
            if t not in traits:
                problems.append(f"羈絆 {t} 不存在")
        for a in aug.get("bis_augments", []):
            if a not in augs:
                problems.append(f"海克斯 {a} 不存在")
    for it in sorted(set(meta.get("item_recipes", {})) | set(meta.get("components", []))):
        if it not in items:
            problems.append(f"合成表裝備 {it} 不存在")
    return problems


def sync_items(lookup: dict[str, Any], meta_path: Path) -> int:
    meta = json.loads(Path(meta_path).read_text(encoding="utf-8"))
    components, recipes, names = item_tables(lookup)
    meta["components"], meta["item_recipes"], meta["item_names"] = components, recipes, names
    Path(meta_path).write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return len(recipes)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", help="已下載的圖鑑 JSON；不給就下載並快取")
    ap.add_argument("--set", default=DEFAULT_SET, help="賽季代號，預設 TFTSet19")
    ap.add_argument("--refresh", action="store_true", help="忽略快取重新下載")
    ap.add_argument("--out", default=str(ROOT / "data" / "augments"))
    ap.add_argument("--batch", type=int, default=50)
    ap.add_argument("--check-meta", help="檢查 daily_meta.json 的 ID 是否存在")
    ap.add_argument("--sync-items", help="用圖鑑重寫 daily_meta.json 的 components / item_recipes / item_names")
    a = ap.parse_args(argv)

    lookup = load_lookup(a.input, set_name=a.set, refresh=a.refresh)
    md = lookup.get("_metadata", {})
    print(f"MetaTFT 圖鑑：{md.get('set')}（{md.get('setName')}），產生於 {md.get('generated')}")
    augs, tnames = extract_augments(lookup)
    files = write_outputs(augs, tnames, Path(a.out), a.batch)
    print(f"海克斯 {len(augs)} 個，分成 {len(files)} 批 → {a.out}")
    left = sum("[" in x["desc"] for x in augs)
    if left:
        print(f"注意：{left} 個說明仍有未代入的數值（顯示為 [名稱]），不影響分類")
    if a.sync_items:
        n = sync_items(lookup, Path(a.sync_items))
        print(f"已用圖鑑重寫 {a.sync_items} 的合成表（{n} 件成裝）")
    if a.check_meta:
        probs = check_meta(lookup, Path(a.check_meta))
        print(f"\ndaily_meta 檢查：{'全部 ID 都存在' if not probs else f'{len(probs)} 個問題'}")
        for p in probs:
            print("  -", p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
