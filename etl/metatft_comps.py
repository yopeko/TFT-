"""MetaTFT 陣容 API → daily_meta.json（取代手寫 Mock）。

資料來源（皆為 MetaTFT 公開 API，queue=1100 為積分排位）：
    comps_data  : 陣容 cluster（英雄、羈絆、每隻英雄的熱門三件套出裝、平均名次、建議節奏）
    comps_stats : 每個 cluster 的 1~8 名次數（算前四率、平均名次、每場使用人數）；可加 rank= 篩段位
                  （與 MetaTFT 網站同一個參數，例 rank=CHALLENGER,GRANDMASTER,MASTER）
    段位篩選只影響名次統計與使用率；陣容組成與出裝（comps_data）MetaTFT 不分段位。
    Master 以上樣本太少（新版本剛上線時常見）時，自動退回鑽石以上，並寫進 metadata.rank_tier。
英雄中文名、費用、定位、裝備合成表、羈絆關聯海克斯取自 MetaTFT 圖鑑（etl/metatft_lookup.py）。

用法（專案根目錄）：
    python -m etl.metatft_comps                     # 抓最新資料，輸出 data/daily_meta.json（前 20 大陣容，Master 以上）
    python -m etl.metatft_comps --rank diamond      # 段位：master（大師以上，預設）/ diamond（鑽石以上）/ all（全段位）
    python -m etl.metatft_comps --top 30 --min-games 5000
    python -m etl.metatft_comps --offline           # 用 data/raw/ 裡上次抓的快取
只用 Python 標準庫。每天跑一次即可，請勿高頻率抓取。

推導規則（MetaTFT 沒直接給的欄位）：
  - 裝備分三類分開推薦（依 ID：*Emblem* = 徽章、*Artifact* = 神器、其他 = 一般裝備）：
      bis_items     ：最常見三件套裡的一般裝備；不足 3 件時，用其他三件套與該英雄全域熱門裝備補齊。
      alt_items     ：其他熱門的一般裝備（最多 3 件）。
      emblem_items  ：此陣容三件套裡出現的徽章優先，再補該英雄全域熱門徽章（最多 2 個）。
      artifact_items：該英雄全域熱門神器（unit_items_processed，最多 2 個；三件套統計裡很少出現神器）。
  - 拿裝順序：非坦克依出裝樣本數排前面（第一位 = 主 C），坦克排後面；最多 4 位有指定裝備。
  - role：圖鑑定位含 Tank → tank；第一位非坦克 → carry；其餘 → secondary_carry。
  - carry_type：主 C 定位 Attack → AD、Magic → AP、Hybrid → AD；沒有非坦克出裝 → tank。
  - playstyle：MetaTFT levelling；「lvl 5/6/7」視為 Reroll。
  - bis_augments：圖鑑中與此陣容「代表羈絆」（MetaTFT cluster 名稱裡的羈絆）關聯的海克斯。
  - 站位、升級時間點 MetaTFT 不提供，留空。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.models import item_kind
from etl.metatft_lookup import item_tables, load_lookup, trait_names

ROOT = Path(__file__).resolve().parents[1]
API = "https://api-hc.metatft.com/tft-comps-api/{ep}?queue={queue}"
RANKS = {   # 段位參數（排序後以逗號連接，與 MetaTFT 網站相同）
    "master": "CHALLENGER,GRANDMASTER,MASTER",
    "diamond": "CHALLENGER,DIAMOND,GRANDMASTER,MASTER",
    "all": "",
}
RANK_ZH = {"master": "大師以上", "diamond": "鑽石以上", "all": "全段位"}
MIN_GAMES = {"master": 150, "diamond": 500, "all": 2000}   # 各段位預設樣本門檻（Master 以上總場數少很多）
MIN_COMPS = 10                                             # Master 以上湊不到這麼多套就退回鑽石以上
RAW = ROOT / "data" / "raw"


# ------------------------------------------------------------------ 抓取

def fetch_json(ep: str, queue: int = 1100, offline: bool = False, rank: str = "all") -> dict[str, Any]:
    suffix = "" if rank == "all" else f"_{rank}"
    cache = RAW / f"metatft_{ep}_{queue}{suffix}.json"
    if not offline:
        url = API.format(ep=ep, queue=queue) + (f"&rank={RANKS[rank]}" if RANKS.get(rank) else "")
        print(f"下載 {url} ...", file=sys.stderr)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=60) as r:
            RAW.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(r.read())
    return json.loads(cache.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ 統計

def place_stats(places: list[int]) -> tuple[float, float, int]:
    """comps_stats 的 places = [1名次數, …, 8名次數, 總數] → (平均名次, 前四率, 總數)。"""
    counts = places[:8]
    n = sum(counts)
    if not n:
        return 4.5, 0.5, 0
    avg = sum((i + 1) * c for i, c in enumerate(counts)) / n
    return round(avg, 3), round(sum(counts[:4]) / n, 4), n


def _split(s: str) -> list[str]:
    return [x.strip() for x in (s or "").split(",") if x.strip()]


def _style(levelling: str) -> str:
    m = re.fullmatch(r"lvl\s*(\d)", (levelling or "").strip(), re.I)
    return f"Reroll (lvl {m.group(1)})" if m else (levelling or "Standard")


def _carry_type(role: str) -> str:
    if "Magic" in role:
        return "AP"
    return "AD"


# ------------------------------------------------------------------ 轉換

def split_items(builds: list[dict], global_items: list[str], n_bis: int = 3, n_alt: int = 3,
                n_emblem: int = 2, n_artifact: int = 2) -> dict[str, list[str]]:
    """把一隻英雄的出裝拆成一般裝備／徽章／神器。builds 已依樣本數排序；global_items 為全域熱門順序。"""
    weight: Counter = Counter()
    for b in builds:
        for x in b["buildName"]:
            weight[x] += b["count"]
    ranked = [x for x, _ in weight.most_common()]
    ranked += [x for x in global_items if x not in weight]          # 全域熱門當備援，排在後面

    def pick(kind: str, k: int, first: list[str] = (), exclude: set[str] = frozenset()) -> list[str]:
        out = [x for x in first if item_kind(x) == kind]
        for x in ranked:
            if len(out) >= k:
                break
            if item_kind(x) == kind and x not in out and x not in exclude:
                out.append(x)
        return out[:k]

    bis = pick("normal", n_bis, builds[0]["buildName"] if builds else [])
    return {"bis_items": bis, "alt_items": pick("normal", n_alt, exclude=set(bis)),
            "emblem_items": pick("emblem", n_emblem), "artifact_items": pick("artifact", n_artifact)}


def build_comp(cid: str, c: dict[str, Any], places: list[int] | None, total_boards: int,
               lookup: dict[str, Any], max_item_units: int = 4,
               unit_items: dict[str, list[str]] | None = None) -> dict[str, Any]:
    units_lu = {u["apiName"]: u for u in lookup.get("units", [])}
    tnames = trait_names(lookup)
    items = {i["apiName"] for i in lookup.get("items", [])}

    # 每隻英雄的三件套：依樣本數排序
    by_unit: dict[str, list[dict]] = defaultdict(list)
    for b in c.get("builds", []):
        if b.get("num_items") == 3 and all(x in items for x in b.get("buildName", [])):
            by_unit[b["unit"]].append(b)
    for v in by_unit.values():
        v.sort(key=lambda b: b["count"], reverse=True)

    def is_tank(uid: str) -> bool:
        return "Tank" in (units_lu.get(uid, {}).get("role") or "")

    sample = {u: sum(b["count"] for b in bs) for u, bs in by_unit.items()}
    order = sorted(by_unit, key=lambda u: (is_tank(u), -sample[u]))[:max_item_units]
    carries = [u for u in order if not is_tank(u)]

    units = []
    for uid in _split(c.get("units_string")):
        lu = units_lu.get(uid, {})
        u: dict[str, Any] = {"unit_id": uid, "name": lu.get("name", uid), "cost": int(lu.get("cost") or 0),
                             "role": "flex", "priority": 99}
        if uid in order:
            bs = by_unit[uid]
            u.update(split_items(bs, (unit_items or {}).get(uid, [])))
            u.update(priority=order.index(uid) + 1,
                     role="tank" if is_tank(uid) else ("carry" if carries and uid == carries[0] else "secondary_carry"),
                     build_games=bs[0]["count"], build_avg=bs[0]["avg"])
        elif is_tank(uid):
            u["role"] = "tank"
        units.append(u)
    units.sort(key=lambda u: u["priority"])

    traits = [re.sub(r"_\d+$", "", t) for t in _split(c.get("traits_string"))]
    synergy = [t for t in traits if "Unique" not in t]
    # 推薦海克斯只看陣容的「代表羈絆」（cluster name 裡的羈絆），避免只沾 1 層的羈絆也被算成推薦
    headline = {x["name"] for x in c.get("name", []) if x.get("type") == "trait"} or set(synergy)
    bis_augs = sorted(a["apiName"] for a in lookup.get("augments", [])
                      if headline & set(a.get("associatedTraits") or []) and not a["apiName"].endswith("_Override"))

    avg, top4, n = place_stats(places) if places else (c.get("overall", {}).get("avg", 4.5), 0.5, 0)
    name_parts = [tnames.get(x["name"]) or units_lu.get(x["name"], {}).get("name") or x["name"]
                  for x in c.get("name", [])]
    main = units_lu.get(carries[0], {}) if carries else {}
    return {
        "comp_id": f"metatft_{cid}",
        "name": " ".join(name_parts) or cid,
        "playstyle": _style(c.get("levelling", "")),
        "carry_type": _carry_type(main.get("role") or "") if carries else "tank",
        "stats": {"pick_rate": round(n / total_boards * 8, 3) if total_boards else 0.0,
                  "avg_placement": avg, "top4_rate": top4, "games": n},
        "tempo": {"level_timings": {}, "roll_notes": f"MetaTFT 建議節奏：{c.get('levelling', '未知')}"},
        "units": units,
        "augments": {"bis_augments": bis_augs, "synergy_traits": synergy},
    }


def unit_item_order(unit_items_processed: dict[str, Any] | None) -> dict[str, list[str]]:
    """unit_items_processed → {英雄: [全域熱門裝備, ...]}（依 MetaTFT 給的順序）。"""
    units = (unit_items_processed or {}).get("units", {})
    return {uid: [x["itemName"] for x in v.get("items", [])] for uid, v in units.items()}


def build_meta(comps_data: dict[str, Any], comps_stats: dict[str, Any], lookup: dict[str, Any],
               top: int = 20, min_games: int = 2000,
               unit_items_processed: dict[str, Any] | None = None, rank: str = "all") -> dict[str, Any]:
    clusters = comps_data["results"]["data"]["cluster_details"]
    stats = {r["cluster"]: r["places"] for r in comps_stats.get("results", [])}
    total_boards = (stats.get("") or [0])[0]
    picked = []
    for cid, c in clusters.items():
        places = stats.get(cid)
        if not places and rank != "all":
            continue          # 這個段位沒有此陣容的名次資料，不要拿全段位的數字充數
        n = sum(places[:8]) if places else c.get("overall", {}).get("count", 0)
        if n >= min_games:
            picked.append((n, cid, c, places))
    picked.sort(key=lambda x: x[0], reverse=True)
    order = unit_item_order(unit_items_processed)
    comps = [build_comp(cid, c, places, total_boards, lookup, unit_items=order) for _, cid, c, places in picked[:top]]
    comps = [c for c in comps if any(u.get("bis_items") for u in c["units"])]
    components, recipes, names = item_tables(lookup)
    md = lookup.get("_metadata", {})
    return {
        "metadata": {
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "patch": md.get("release"),
            "set": comps_data["results"]["data"].get("tft_set"),
            "rank_tier": f"MetaTFT queue 1100（積分排位，{RANK_ZH.get(rank, rank)}）",
            "rank": rank,
            "rank_sample": total_boards,
            "source": "MetaTFT comps_data / comps_stats API + MetaTFT 圖鑑（python -m etl.metatft_comps 產生）",
            "pick_rate_unit": "每場對局（8 人）平均有幾位玩家使用此陣容；>1.3 視為高同行",
            "pos_convention": "MetaTFT 不提供站位，pos 留空",
            "assumptions": [
                "裝備分三類：bis_items / alt_items 為一般裝備（計分用），emblem_items 為徽章、artifact_items 為神器（分開推薦，不計入裝備分）",
                "一般裝備取此陣容最常見三件套；徽章優先取此陣容三件套裡出現的；神器取該英雄全域熱門（MetaTFT unit_items_processed）",
                "role / carry_type / 拿裝順序由圖鑑英雄定位推導，見 etl/metatft_comps.py 說明",
                "bis_augments 為圖鑑中與陣容羈絆關聯的海克斯，不是勝率統計（MetaTFT 本季沒有陣容×海克斯數據）",
            ],
        },
        "components": components,
        "item_names": names,
        "item_recipes": recipes,
        "comps": comps,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(ROOT / "data" / "daily_meta.json"))
    ap.add_argument("--top", type=int, default=20, help="依樣本數取前幾大陣容")
    ap.add_argument("--rank", choices=list(RANKS), default="master", help="名次統計的段位（預設 master）")
    ap.add_argument("--min-games", type=int, help="樣本數門檻（預設依段位：master 150、diamond 500、all 2000）")
    ap.add_argument("--queue", type=int, default=1100)
    ap.add_argument("--offline", action="store_true", help="用 data/raw/ 的快取，不連網")
    ap.add_argument("--lookup", help="MetaTFT 圖鑑 JSON（預設用 data/metatft_lookup_zh_tw.json 快取）")
    a = ap.parse_args(argv)

    lookup = load_lookup(a.lookup)
    data = fetch_json("comps_data", a.queue, a.offline)
    unit_items = fetch_json("unit_items_processed", a.queue, a.offline)
    rank = a.rank
    while True:
        stats = fetch_json("comps_stats", a.queue, a.offline, rank)
        meta = build_meta(data, stats, lookup, a.top, a.min_games or MIN_GAMES[rank], unit_items, rank)
        if rank != "master" or a.min_games or len(meta["comps"]) >= MIN_COMPS:
            break
        print(f"大師以上只有 {len(meta['comps'])} 套陣容達到樣本門檻（總樣本 {meta['metadata']['rank_sample']} 場），"
              "改用鑽石以上", file=sys.stderr)
        rank = "diamond"
    Path(a.out).write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{meta['metadata']['set']}（{RANK_ZH[rank]}，樣本 {meta['metadata']['rank_sample']} 場）："
          f"輸出 {len(meta['comps'])} 套陣容 → {a.out}")
    for c in meta["comps"]:
        s = c["stats"]
        carry = next((u["name"] for u in c["units"] if u["role"] == "carry"), "-")
        print(f"  {c['name']:<20} {c['playstyle']:<14} 主C {carry:<6} 平均 {s['avg_placement']:.2f} "
              f"前四 {s['top4_rate']:.0%} 每場 {s['pick_rate']:.2f} 人")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
