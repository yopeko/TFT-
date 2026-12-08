"""OP.GG 海克斯評級 → data/augment_tiers.json（matcher 用來當海克斯強度）。

OP.GG 的海克斯頁（https://op.gg/tft/meta-trends/augments）在 HTML 裡內嵌了每個海克斯的
{"key": "DA_...", "opTier": "A", "sourceVersion": "19.1b"}，ID 與 MetaTFT 圖鑑相同。

用法（專案根目錄）：
    python -m etl.opgg_augment_tiers                    # 抓網頁並輸出 data/augment_tiers.json
    python -m etl.opgg_augment_tiers --input page.html  # 用已存的網頁（離線）
只用 Python 標準庫。每天跑一次即可，請勿高頻率抓取。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
URL = "https://op.gg/tft/meta-trends/augments"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"
_ENTRY = re.compile(r'\{"key":"([A-Za-z0-9_]+)","opTier":"([A-Za-z+\-]+)","sourceVersion":"([^"]*)"\}')


def fetch(url: str = URL) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "zh-TW,zh;q=0.9"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8", errors="replace")


def parse_tiers(html: str) -> tuple[dict[str, str], str | None]:
    """回傳（{海克斯 ID: 評級}, 版本）。網頁裡的 JSON 是以 \\" 跳脫的字串，先還原再比對。"""
    text = html.replace('\\"', '"')
    tiers, versions = {}, Counter()
    for key, tier, ver in _ENTRY.findall(text):
        tiers[key] = tier.upper()
        versions[ver] += 1
    return tiers, (versions.most_common(1)[0][0] if versions else None)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", help="已存的 OP.GG 網頁 HTML")
    ap.add_argument("--out", default=str(ROOT / "data" / "augment_tiers.json"))
    a = ap.parse_args(argv)

    html = Path(a.input).read_text(encoding="utf-8") if a.input else fetch()
    tiers, version = parse_tiers(html)
    if not tiers:
        print("網頁裡找不到評級資料（OP.GG 可能改版了），沒有寫檔", file=sys.stderr)
        return 1
    out = {
        "source": URL,
        "version": version,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tiers": dict(sorted(tiers.items())),
    }
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    dist = Counter(tiers.values())
    print(f"OP.GG 評級 {len(tiers)} 個（版本 {version}）→ {a.out}")
    print("  分布：" + "、".join(f"{k}:{dist[k]}" for k in sorted(dist)))
    lookup = ROOT / "data" / "augments" / "augments_all.json"
    if lookup.exists():
        ids = {x["id"] for x in json.loads(lookup.read_text(encoding="utf-8"))}
        print(f"  與 MetaTFT 圖鑑對得上：{len(ids & set(tiers))}／{len(ids)}；圖鑑沒有的：{len(set(tiers) - ids)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
