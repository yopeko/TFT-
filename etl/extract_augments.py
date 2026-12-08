"""從 CommunityDragon 繁中圖鑑篩出當前賽季海克斯，輸出精簡 JSON/CSV（每 50 個一批）給 LLM 分類。

用法（在自己電腦上，專案根目錄）：
    python -m etl.extract_augments                     # 下載並輸出到 data/augments/
    python -m etl.extract_augments --input data/cdragon_zh_tw.json   # 用已下載的檔
    python -m etl.extract_augments --no-generic        # 只留當季前綴（TFT17_Augment_*）
    python -m etl.extract_augments --check-meta data/daily_meta.json # 順便檢查 Mock 的 ID 是否存在
只用 Python 標準庫，不需另外安裝套件。
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any

CDRAGON_URL = "https://raw.communitydragon.org/latest/cdragon/tft/zh_tw.json"
ROOT = Path(__file__).resolve().parents[1]

SCALE_ICONS = {
    "scaleAD": "攻擊力", "scaleAP": "法術強度", "scaleAS": "攻擊速度", "scaleArmor": "護甲",
    "scaleMR": "魔法抗性", "scaleHealth": "生命值", "scaleMana": "魔力", "scaleCrit": "暴擊",
    "scaleCritMult": "暴擊傷害", "scaleDA": "傷害增幅", "scaleSV": "全能吸血", "scaleDR": "傷害減免",
    "scaleGold": "金幣", "scaleLevel": "等級", "scaleRange": "射程",
}


# ------------------------------------------------------------------ 讀檔

def load_cdragon(path: str | None, cache: Path) -> dict[str, Any]:
    if path:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    if not cache.exists():
        print(f"下載 {CDRAGON_URL}（約 20MB）...", file=sys.stderr)
        req = urllib.request.Request(CDRAGON_URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=120) as r:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(r.read())
        print(f"已存到 {cache}", file=sys.stderr)
    return json.loads(cache.read_text(encoding="utf-8"))


def current_set(data: dict[str, Any]) -> dict[str, Any]:
    """setData 中編號最大的標準賽季（mutator 形如 TFTSet17）。

    復刻／活動模式也會佔用新編號（例：2026-12 的 TFTSet18 其 name 是 "Set10"，英雄前綴 DA_），
    所以有 name 時要求 name == f"Set{number}"，才算真正的當季。
    """
    sets = [s for s in data.get("setData", []) if re.fullmatch(r"TFTSet\d+", str(s.get("mutator", "")))]
    real = [s for s in sets if not s.get("name") or str(s.get("name")) == f"Set{s.get('number')}"]
    sets = real or sets
    if not sets:
        sets = data.get("setData", [])
    return max(sets, key=lambda s: (int(s.get("number", 0)), len(s.get("champions", []))))


# ------------------------------------------------------------------ 說明文字代入

def fnv1a_hash(name: str) -> str:
    h = 0x811C9DC5
    for ch in name.lower().encode("utf-8"):
        h = ((h ^ ch) * 0x01000193) & 0xFFFFFFFF
    return "{%08x}" % h


def _fmt(v: float) -> str:
    v = round(float(v), 2)
    return str(int(v)) if v == int(v) else f"{v:g}"


def fill_desc(desc: str, effects: dict[str, Any]) -> str:
    eff = {str(k).lower(): v for k, v in (effects or {}).items()}

    def lookup(var: str):
        for key in (var.lower(), fnv1a_hash(var)):
            if key in eff and isinstance(eff[key], (int, float)):
                return eff[key]
        return None

    def repl(m: re.Match) -> str:
        expr = m.group(1)
        mul = 1.0
        mm = re.fullmatch(r"(.+?)\*(-?[\d.]+)", expr)
        if mm:
            expr, mul = mm.group(1), float(mm.group(2))
        var = expr.split(".")[-1].split(":")[-1]   # TFTUnitProperty.item:Foo → Foo
        val = lookup(var)
        return _fmt(val * mul) if val is not None else f"[{var}]"

    s = re.sub(r"@([^@]+)@", repl, desc or "")
    s = re.sub(r"%i:(\w+)%", lambda m: SCALE_ICONS.get(m.group(1), ""), s)
    s = re.sub(r"<br\s*/?>", " ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\s+", " ", s).strip()


# ------------------------------------------------------------------ 篩選

def is_augment(item: dict[str, Any]) -> bool:
    return bool(item.get("isAugment")) or "_Augment_" in str(item.get("apiName", ""))


def extract(data: dict[str, Any], include_generic: bool = True,
            allow: set[str] | None = None) -> tuple[list[dict], dict[str, str], int]:
    st = current_set(data)
    num = int(st.get("number", 0))
    trait_names = {t["apiName"]: t.get("name", t["apiName"]) for t in st.get("traits", [])}
    prefixes = (f"TFT{num}_Augment_",) + (("TFT_Augment_",) if include_generic else ())
    out, seen = [], set()
    for it in data.get("items", []):
        api = str(it.get("apiName", ""))
        if not is_augment(it) or api in seen:
            continue
        if allow is not None:
            if api not in allow:
                continue
        elif not api.startswith(prefixes):
            continue
        name = (it.get("name") or "").strip()
        if not name or name == api:
            continue
        seen.add(api)
        traits = [t for t in (it.get("associatedTraits") or []) if t]
        out.append({
            "id": api,
            "name": name,
            "desc": fill_desc(it.get("desc", ""), it.get("effects", {})),
            "trait_ids": traits,
            "traits": [trait_names.get(t, t) for t in traits],
            "generic": api.startswith("TFT_Augment_"),
        })
    out.sort(key=lambda a: (a["generic"], a["id"]))
    return out, trait_names, num


# ------------------------------------------------------------------ 輸出

CSV_FIELDS = ["id", "name", "desc", "traits", "trait_ids"]


def write_outputs(augs: list[dict], trait_names: dict[str, str], out_dir: Path, batch: int = 50) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    bdir = out_dir / "batches"
    bdir.mkdir(exist_ok=True)
    for old in bdir.glob("batch_*"):
        old.unlink()
    (out_dir / "augments_all.json").write_text(json.dumps(augs, ensure_ascii=False, indent=1), encoding="utf-8")
    (out_dir / "traits.json").write_text(
        json.dumps([{"id": k, "name": v} for k, v in trait_names.items()], ensure_ascii=False, indent=1),
        encoding="utf-8")
    files = []
    for i in range(0, len(augs), batch):
        chunk = augs[i:i + batch]
        n = i // batch + 1
        slim = [{"id": a["id"], "name": a["name"], "desc": a["desc"], "traits": a["trait_ids"]} for a in chunk]
        p = bdir / f"batch_{n:02d}.json"
        p.write_text(json.dumps(slim, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        files.append(p)
        with open(bdir / f"batch_{n:02d}.csv", "w", newline="", encoding="utf-8-sig") as f:   # Excel 可直接開
            w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
            w.writeheader()
            for a in chunk:
                w.writerow({**{k: a[k] for k in CSV_FIELDS[:3]},
                            "traits": "、".join(a["traits"]), "trait_ids": "|".join(a["trait_ids"])})
    return files


def check_meta(data: dict[str, Any], meta_path: Path) -> list[str]:
    """檢查 daily_meta.json 中的英雄 / 羈絆 / 裝備 ID 是否存在於 CDragon。"""
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    st = current_set(data)
    champs = {c.get("apiName") for c in st.get("champions", [])}
    traits = {t.get("apiName") for t in st.get("traits", [])}
    items = {i.get("apiName") for i in data.get("items", [])}
    problems = []
    for c in meta.get("comps", []):
        for u in c.get("units", []):
            if u["unit_id"] not in champs:
                problems.append(f"英雄 {u['unit_id']} ({u.get('name')}) 不在 CDragon 當季英雄")
        for t in c.get("augments", {}).get("synergy_traits", []):
            if t not in traits:
                problems.append(f"羈絆 {t} 不存在")
    for it in sorted(set(meta.get("item_recipes", {})) | set(meta.get("components", []))):
        if it not in items:
            problems.append(f"裝備 {it} 不存在")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", help="已下載的 zh_tw.json；不給就下載並快取到 data/cdragon_zh_tw.json")
    ap.add_argument("--out", default=str(ROOT / "data" / "augments"))
    ap.add_argument("--batch", type=int, default=50)
    ap.add_argument("--no-generic", action="store_true", help="排除跨賽季通用的 TFT_Augment_*")
    ap.add_argument("--allow-list", help="只保留此檔列出的海克斯 ID（JSON 陣列或一行一個）")
    ap.add_argument("--check-meta", help="檢查 daily_meta.json 的 ID 是否存在")
    a = ap.parse_args(argv)

    data = load_cdragon(a.input, ROOT / "data" / "cdragon_zh_tw.json")
    allow = None
    if a.allow_list:
        txt = Path(a.allow_list).read_text(encoding="utf-8").strip()
        allow = set(json.loads(txt)) if txt.startswith("[") else {x.strip() for x in txt.splitlines() if x.strip()}
    augs, traits, num = extract(data, include_generic=not a.no_generic, allow=allow)
    files = write_outputs(augs, traits, Path(a.out), a.batch)
    n_gen = sum(a_["generic"] for a_ in augs)
    print(f"偵測到當前賽季：TFT{num}（前綴 TFT{num}_）")
    print(f"海克斯 {len(augs)} 個（當季專屬 {len(augs) - n_gen}、通用 {n_gen}），分成 {len(files)} 批 → {a.out}")
    left = sum("[" in x["desc"] for x in augs)
    if left:
        print(f"注意：{left} 個說明仍有未代入的變數（顯示為 [變數名]），不影響分類")
    if a.check_meta:
        probs = check_meta(data, Path(a.check_meta))
        print(f"\ndaily_meta 檢查：{'全部 ID 都存在' if not probs else f'{len(probs)} 個問題'}")
        for p in probs:
            print("  -", p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
