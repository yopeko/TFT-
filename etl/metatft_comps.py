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
  - pool：圖鑑裡各費用的牌池（每隻張數、免解鎖英雄數、要解鎖的英雄數），給 core/forecast.py 算抽牌機率；
    英雄的 unlock = 要先解鎖才會進商店。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
import time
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
DETAILS_API = "https://api-hc.metatft.com/tft-comps-api/comp_details?comp={comp}&cluster_id={cluster_id}&queue={queue}"
MIN_DETAIL_GAMES = 2000     # 對局明細少於這個場數的陣容不校準
MIN_MISS_GAMES = 200        # 「沒到位」的盤面少於這個數，名次差量不準，不給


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


def trim_details(raw: dict[str, Any]) -> dict[str, Any]:
    """comp_details 一套約 300 KB，只留校準用得到的欄位。"""
    r = raw.get("results") or {}
    return {"overall": r.get("overall") or {},
            "unit_stats": [{"unit": u.get("unit"), "tiers": [{k: t.get(k) for k in ("tier", "avg", "count")}
                                                             for t in u.get("tiers") or []]}
                           for u in r.get("unit_stats") or []],
            "rerolls": r.get("rerolls") or {}, "levels": r.get("levels") or []}


def fetch_details(clusters: list[str], cluster_id: Any, queue: int = 1100, offline: bool = False) -> dict[str, Any]:
    """各陣容的對局明細（全段位：這支 API 不吃段位參數）。{陣容代號: 精簡後的明細}。

    抓不到的陣容沿用上次的快取，連快取都沒有就略過——那套陣容的預估會退回規則常數，不影響其他資料。
    """
    cache = RAW / f"metatft_comp_details_{queue}.json"
    try:
        old = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
    except ValueError:
        old = {}
    if offline:
        return {c: old[c] for c in clusters if c in old}
    out: dict[str, Any] = {}
    for c in clusters:
        url = DETAILS_API.format(comp=c, cluster_id=cluster_id, queue=queue)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                out[c] = trim_details(json.loads(r.read()))
        except Exception as e:                      # 網路、格式、被擋：都不該讓每日更新中斷
            print(f"抓不到陣容 {c} 的對局明細（{e}）" + ("，沿用上次的" if c in old else ""), file=sys.stderr)
            if c in old:
                out[c] = old[c]
        time.sleep(0.2)
    if out:
        RAW.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return out


# ------------------------------------------------------------------ 統計

def comp_calib(d: dict[str, Any], unit_ids: set[str] | None = None) -> dict[str, Any] | None:
    """一套陣容的對局明細 → 預估引擎用的「一般打法」（core/forecast.py 的 calib）。

    rolls     各等級平均刷幾次牌（每場；沒升到那一級的算 0 次）
    level_at  過半數玩家會升到的等級，最常在哪個回合升上去
    units     每隻英雄：on 出場比例、stars 最終 1/2/3 星各占幾成盤面、
              star 目標星數（過半數盤面做到的最高星數）、hit 做到的比例、
              gap 沒做到的盤面平均名次 − 做到的盤面平均名次（沒出場算沒做到；樣本不夠為 None）
    只拿占比與名次「差」：這份資料是全段位，絕對名次不能和大師以上的平均名次混用。
    """
    n, avg_all = (d.get("overall") or {}).get("count") or 0, (d.get("overall") or {}).get("avg")
    rr = {int(k): v for k, v in (d.get("rerolls") or {}).items() if str(k).isdigit() and int(k) > 0 and v.get("matches")}
    if n < MIN_DETAIL_GAMES or not avg_all or not rr:
        return None
    base = max(v["matches"] for v in rr.values())
    rolls = {str(lv): round(max(0.0, v.get("rerolls") or 0) / base, 2) for lv, v in sorted(rr.items())}
    best: dict[int, tuple[int, str]] = {}
    for x in d.get("levels") or []:
        lv, cnt = int(x.get("level") or 0), x.get("count") or 0
        if x.get("stage") and x.get("round") and cnt > best.get(lv, (0, ""))[0]:
            best[lv] = (cnt, f"{x['stage']}-{x['round']}")
    level_at = {str(lv): s for lv, (_, s) in sorted(best.items()) if lv in rr and rr[lv]["matches"] / base >= 0.5}
    units: dict[str, Any] = {}
    for u in d.get("unit_stats") or []:
        if unit_ids is not None and u.get("unit") not in unit_ids:
            continue
        cnt = {int(t["tier"]): t.get("count") or 0 for t in u.get("tiers") or []}
        avg = {int(t["tier"]): t.get("avg") or 0.0 for t in u.get("tiers") or []}
        at_least = {k: sum(c for j, c in cnt.items() if j >= k) for k in (1, 2, 3)}
        star = max((k for k in (1, 2, 3) if at_least[k] / n >= 0.5), default=0)
        row: dict[str, Any] = {"on": round(min(1.0, at_least[1] / n), 3),
                               "stars": [round(cnt.get(k, 0) / n, 3) for k in (1, 2, 3)], "star": star,
                               "hit": None, "gap": None}
        if star:
            hit_n = min(n, at_least[star])
            hit_avg = sum(avg[j] * c for j, c in cnt.items() if j >= star) / at_least[star]
            row["hit"] = round(hit_n / n, 3)
            if n - hit_n >= MIN_MISS_GAMES:
                row["gap"] = round((avg_all * n - hit_avg * hit_n) / (n - hit_n) - hit_avg, 2)
        units[u["unit"]] = row
    if not level_at or not any(v > 0 for v in rolls.values()):
        return None
    return {"games": n, "rolls": {k: v for k, v in rolls.items() if v >= 0.3}, "level_at": level_at, "units": units}


def shrink_calib(comps_stats: dict[str, Any], min_games: int = 30, min_comps: int = 8) -> dict[str, Any]:
    """平均名次該往哪裡、用多大力道收縮（經驗貝氏，單因子隨機效應的動差估計）。

    k = 一場名次的變異 ÷ 陣容之間真實實力的變異：樣本數等於 k 的陣容，平均名次只信一半。
    陣容太少或量不出陣容間差異時回 {}（沿用預設值）。
    """
    rows = []
    for r in comps_stats.get("results", []):
        counts = (r.get("places") or [])[:8]
        if r.get("cluster") and sum(counts) >= min_games:
            rows.append(counts)
    if len(rows) < min_comps:
        return {}
    ns = [sum(c) for c in rows]
    means = [sum((i + 1) * x for i, x in enumerate(c)) / n for c, n in zip(rows, ns)]
    total = sum(ns)
    grand = sum(n * m for n, m in zip(ns, means)) / total
    within = sum(x * (i + 1 - m) ** 2 for c, m in zip(rows, means) for i, x in enumerate(c)) / (total - len(rows))
    between = sum(n * (m - grand) ** 2 for n, m in zip(ns, means))
    tau2 = (between - (len(rows) - 1) * within) / (total - sum(n * n for n in ns) / total)
    if tau2 <= 0:
        return {}
    return {"shrink_k": round(min(1000.0, max(50.0, within / tau2))), "prior_place": round(grand, 3),
            "shrink_comps": len(rows)}


def attach_calib(meta: dict[str, Any], details: dict[str, Any]) -> int:
    """把對局明細算出的一般打法掛到各陣容的 calib；回傳掛上幾套。沒有明細的陣容不掛（預估退回規則常數）。"""
    done = 0
    for c in meta["comps"]:
        d = details.get(c["comp_id"].split("_", 1)[-1])
        cal = comp_calib(d, {u["unit_id"] for u in c["units"]}) if d else None
        c.pop("calib", None)
        if cal:
            c["calib"] = cal
            done += 1
    meta.setdefault("calib", {}).update(comps=done, games=sum(c["calib"]["games"] for c in meta["comps"] if "calib" in c))
    return done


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
        if lu.get("unlock"):
            u["unlock"] = True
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


def pool_table(lookup: dict[str, Any]) -> dict[str, dict[str, int]]:
    """圖鑑 → {費用階級: {copies 每隻張數, base_units 免解鎖英雄數, unlock_units 要解鎖的英雄數}}。"""
    out: dict[str, dict[str, int]] = {}
    for u in lookup.get("units", []):
        tier = u.get("poolCost") or u.get("shopTier")
        if not u.get("shopUnit") or not tier or not u.get("poolCount"):
            continue
        row = out.setdefault(str(int(tier)), {"copies": int(u["poolCount"]), "base_units": 0, "unlock_units": 0})
        row["unlock_units" if u.get("unlock") else "base_units"] += 1
    return dict(sorted(out.items()))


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
        "pool": pool_table(lookup),
        "calib": {**shrink_calib(comps_stats),
                  "source": "名次收縮：本段位 comps_stats；各陣容一般打法：MetaTFT comp_details（全段位，只取占比與名次差）"},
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
    try:
        details = fetch_details([c["comp_id"].split("_", 1)[-1] for c in meta["comps"]],
                                data["results"]["data"].get("cluster_id"), a.queue, a.offline)
    except Exception as e:                          # 校準資料是加分項，壞了不能擋住每日更新
        print(f"對局明細整批失敗（{e}）", file=sys.stderr)
        details = {}
    calibrated = attach_calib(meta, details)
    Path(a.out).write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{meta['metadata']['set']}（{RANK_ZH[rank]}，樣本 {meta['metadata']['rank_sample']} 場）："
          f"輸出 {len(meta['comps'])} 套陣容 → {a.out}")
    print(f"對局校準：{calibrated}/{len(meta['comps'])} 套（全段位 {meta['calib']['games']} 場）"
          + ("" if calibrated == len(meta["comps"]) else "；其餘的預估用規則常數")
          + (f"；名次收縮 k={meta['calib']['shrink_k']}、往 {meta['calib']['prior_place']} 名"
             if "shrink_k" in meta["calib"] else "；名次收縮用預設值"))
    for c in meta["comps"]:
        s = c["stats"]
        carry = next((u["name"] for u in c["units"] if u["role"] == "carry"), "-")
        print(f"  {c['name']:<20} {c['playstyle']:<14} 主C {carry:<6} 平均 {s['avg_placement']:.2f} "
              f"前四 {s['top4_rate']:.0%} 每場 {s['pick_rate']:.2f} 人")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
