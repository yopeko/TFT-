"""斯米奇 9 羈絆工具：Set 19 的斯米奇要「啟動 9 項以上非唯一特性」才會解鎖。

這個模組只做純邏輯（不碰 Streamlit），資料全部來自 MetaTFT 圖鑑 data/metatft_lookup_zh_tw.json：
- Roster：可購買的英雄（排除 7 費特殊英雄）、非唯一羈絆與門檻、徽章、需解鎖英雄
- count_traits / active_traits：計算一組棋子（含徽章、合作、K/DA 星數）啟動幾項羈絆
- solve()：從場上、備戰席、商店挑棋子，用最少的「省事度成本」湊到 9 項羈絆
- encode_team_code / decode_team_code：遊戲內「隊伍規劃器」陣容碼（02 + 每格 3 碼十六進位 + TFTSet19）
"""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

TARGET = 9                       # 斯米奇解鎖門檻：9 項非唯一特性
KDA = "DA_KDA19"                 # K/DA 依「總星等」計算，不是人數
COLLAB = "DA_Collab19"           # 合作：每局由遊戲指定不同英雄
# 圖鑑資料裡門檻是佔位值（0），實測要 3 名才會啟動
THRESHOLD_OVERRIDE = {"DA_OceanSong19": (3,)}
# 不算進去的特性（沒有英雄、純機制用）
IGNORED_TRAITS = {"DA_MysticInstrument19"}
TEAM_SLOTS = 10                  # 陣容碼固定 10 格

# 省事度成本：場上已有不用動、備戰席拿上來一點點、商店買要花時間找（高費更難找）
COST_BOARD = 0.0
COST_BENCH = 0.5
COST_SHOP = 1.0
COST_SHOP_EXTRA = {4: 0.5, 5: 1.0}


@dataclass(frozen=True)
class Champ:
    id: str
    name: str            # 顯示名（同名英雄會加上羈絆區分，例如 阿卡莉(K/DA)）
    en_name: str
    cost: int
    code: str            # 隊伍規劃器代碼（3 碼十六進位）
    traits: tuple[str, ...]          # 非唯一羈絆 apiName
    all_traits: tuple[str, ...]      # 顯示用：全部羈絆中文名（含唯一）
    needs_unlock: bool
    unlock_text: str = ""


@dataclass(frozen=True)
class Trait:
    id: str
    name: str
    en_name: str
    thresholds: tuple[int, ...]
    emblem: str | None = None        # 對應徽章 apiName
    craftable: bool = False          # 徽章能不能用散件合成


@dataclass
class Roster:
    champs: dict[str, Champ]
    traits: dict[str, Trait]
    set_name: str = ""

    # ------------------------------------------------------------ 載入

    @classmethod
    def from_lookup(cls, lookup: dict) -> "Roster":
        raw_traits = {t["apiName"]: t for t in lookup.get("traits", [])}
        traits: dict[str, Trait] = {}
        for tid, t in raw_traits.items():
            if t.get("type") == "unique" or tid in IGNORED_TRAITS:
                continue
            th = THRESHOLD_OVERRIDE.get(tid) or tuple(sorted({e["minUnits"] for e in t.get("effects", [])
                                                              if e.get("minUnits", 0) > 0}))
            if not th:
                continue
            traits[tid] = Trait(tid, t.get("name") or tid, t.get("en_name") or tid, th)
        for it in lookup.get("items", []):
            if "Emblem" not in (it.get("tags") or []):
                continue
            for tid in it.get("associatedTraits") or []:
                if tid in traits:
                    tr = traits[tid]
                    traits[tid] = Trait(tr.id, tr.name, tr.en_name, tr.thresholds, it["apiName"],
                                        bool(it.get("composition")))

        units = [u for u in lookup.get("units", [])
                 if u.get("shopUnit") and 1 <= int(u.get("cost") or 0) <= 5 and u.get("code")]
        name_count = Counter(u["name"] for u in units)
        champs: dict[str, Champ] = {}
        for u in units:
            tids = tuple(u.get("traitApiNames") or [])
            name = u["name"]
            if name_count[name] > 1:          # 兩隻阿卡莉：用第一個羈絆區分
                first = raw_traits.get(tids[0], {}).get("name", "") if tids else ""
                name = f"{name}({'真傷' if first == 'True Damage' else first})"
            unlock = u.get("unlock") or {}
            champs[u["apiName"]] = Champ(
                id=u["apiName"], name=name, en_name=u.get("en_name") or name, cost=int(u["cost"]),
                code=str(u["code"]).lower(), traits=tuple(t for t in tids if t in traits),
                all_traits=tuple(u.get("traits") or []), needs_unlock=bool(unlock),
                unlock_text=unlock.get("manual_conditions") or "")
        return cls(champs, traits, (lookup.get("_metadata") or {}).get("setName", ""))

    @classmethod
    def load(cls, path: str | Path) -> "Roster":
        return cls.from_lookup(json.loads(Path(path).read_text(encoding="utf-8")))

    # ------------------------------------------------------------ 查詢

    def by_code(self) -> dict[str, str]:
        return {c.code: c.id for c in self.champs.values()}

    def sorted_champs(self) -> list[Champ]:
        return sorted(self.champs.values(), key=lambda c: (c.cost, c.needs_unlock, c.code))


# ---------------------------------------------------------------- 羈絆計算

@dataclass
class Team:
    """一組棋子與額外條件。stars 只影響 K/DA；collab 是本局有合作特性的英雄。"""
    units: tuple[str, ...]
    stars: dict[str, int] = field(default_factory=dict)
    emblems: Counter = field(default_factory=Counter)
    collab: frozenset[str] = frozenset()


def count_traits(roster: Roster, team: Team) -> Counter:
    cnt: Counter = Counter()
    for uid in dict.fromkeys(team.units):            # 同一隻英雄多隻只算一次
        c = roster.champs.get(uid)
        if not c:
            continue
        for t in c.traits:
            cnt[t] += max(1, team.stars.get(uid, 1)) if t == KDA else 1
        if uid in team.collab and COLLAB in roster.traits:
            cnt[COLLAB] += 1
    for t, n in team.emblems.items():
        if t in roster.traits and n > 0:
            cnt[t] += n
    return cnt


def is_active(roster: Roster, trait_id: str, n: int) -> bool:
    return n >= roster.traits[trait_id].thresholds[0]


def active_traits(roster: Roster, cnt: Counter) -> list[str]:
    return [t for t, n in cnt.items() if t in roster.traits and is_active(roster, t, n)]


def near_traits(roster: Roster, cnt: Counter, gap: int = 1) -> list[tuple[str, int]]:
    """還沒啟動、但只差 gap 以內的羈絆：[(trait_id, 差幾個)]。"""
    out = []
    for t, n in cnt.items():
        if t in roster.traits and n > 0 and not is_active(roster, t, n):
            d = roster.traits[t].thresholds[0] - n
            if d <= gap:
                out.append((t, d))
    return sorted(out, key=lambda x: (x[1], roster.traits[x[0]].name))


# ---------------------------------------------------------------- 推薦搜尋

@dataclass
class Plan:
    units: tuple[str, ...]
    keep: tuple[str, ...]        # 場上留
    from_bench: tuple[str, ...]  # 備戰席上場
    buy: tuple[str, ...]         # 商店買
    effort: float                # 省事度成本（越低越省事）
    gold: int                    # 商店買牌總金額
    counts: dict[str, int]
    active: list[str]
    near: list[tuple[str, int]]

    @property
    def n_active(self) -> int:
        return len(self.active)


def solve(roster: Roster, *, board: Iterable[str] = (), bench: Iterable[str] = (), locked: Iterable[str] = (),
          slots: int = TARGET, stars: dict[str, int] | None = None, emblems: Counter | None = None,
          collab: Iterable[str] = (), unlocked: Iterable[str] = (), target: int = TARGET,
          beam: int = 220, limit: int = 30) -> list[Plan]:
    """找出能啟動 target 項羈絆、最省事的棋子組合（beam search）。

    - locked：場上鎖定的棋子，一定保留。
    - 需要解鎖的英雄只有在 unlocked、或已經在場上／備戰席時才會被推薦。
    - 回傳依（是否達標、省事度、金額）排序；都達不到時回傳啟動最多的方案。
    """
    stars = dict(stars or {})
    emblems = Counter(emblems or {})
    board = [u for u in dict.fromkeys(board) if u in roster.champs]
    bench = [u for u in dict.fromkeys(bench) if u in roster.champs and u not in board]
    collab_set = frozenset(collab)
    unlocked = set(unlocked) | set(board) | set(bench)
    locked_units = tuple(u for u in dict.fromkeys(locked) if u in board)[:slots]

    trait_ids = list(roster.traits)
    tindex = {t: i for i, t in enumerate(trait_ids)}
    thresholds = [roster.traits[t].thresholds[0] for t in trait_ids]
    base = [0] * len(trait_ids)
    for t, n in emblems.items():
        if t in tindex:
            base[tindex[t]] += n

    def unit_cost(uid: str) -> float:
        if uid in board:
            return COST_BOARD
        if uid in bench:
            return COST_BENCH
        return COST_SHOP + COST_SHOP_EXTRA.get(roster.champs[uid].cost, 0.0)

    cand = [c.id for c in roster.champs.values() if not c.needs_unlock or c.id in unlocked]
    contrib: dict[str, list[tuple[int, int]]] = {}
    for uid in cand:
        c = roster.champs[uid]
        lst = [(tindex[t], max(1, stars.get(uid, 1)) if t == KDA else 1) for t in c.traits]
        if uid in collab_set and COLLAB in tindex:
            lst.append((tindex[COLLAB], 1))
        contrib[uid] = lst
    cand = [u for u in cand if contrib[u]]            # 沒有非唯一羈絆的（如作曲家）幫不上忙

    def add(counts: list[int], uid: str) -> list[int]:
        out = counts[:]
        for i, n in contrib.get(uid, ()):
            out[i] += n
        return out

    def n_active(counts: list[int]) -> int:
        return sum(1 for c, th in zip(counts, thresholds) if c >= th)

    def heuristic(counts: list[int], cost: float) -> float:
        act = 0
        partial = 0.0
        for c, th in zip(counts, thresholds):
            if c >= th:
                act += 1
            elif c:
                partial += c / th
        return act * 10 + partial * 2.5 - cost * 1.2

    start_counts = base[:]
    for u in locked_units:
        start_counts = add(start_counts, u)
    start_cost = sum(unit_cost(u) for u in locked_units)
    frontier = {frozenset(locked_units): (start_counts, start_cost)}
    found: dict[frozenset, tuple[list[int], float]] = {}
    best_seen: dict[frozenset, tuple[list[int], float]] = dict(frontier)
    for _depth in range(len(locked_units), slots):
        nxt: dict[frozenset, tuple[list[int], float]] = {}
        for members, (counts, cost) in frontier.items():
            for uid in cand:
                if uid in members:
                    continue
                key = members | {uid}
                if key in nxt or key in found:
                    continue
                nc = add(counts, uid)
                nxt[key] = (nc, cost + unit_cost(uid))
        if not nxt:
            break
        for key, (counts, cost) in nxt.items():
            if n_active(counts) >= target:
                found[key] = (counts, cost)
        # 已達標的不必再加棋子（只會更貴），剩下的保留最有希望的 beam 個
        rest = sorted(((k, v) for k, v in nxt.items() if k not in found),
                      key=lambda kv: heuristic(kv[1][0], kv[1][1]), reverse=True)[:beam]
        frontier = dict(rest)
        best_seen.update(frontier)
        if len(found) >= limit * 6:
            break

    pool = found or best_seen
    plans = [_make_plan(roster, members, counts, cost, board, bench, trait_ids, emblems, stars, collab_set)
             for members, (counts, cost) in pool.items() if members]
    plans.sort(key=lambda p: (-min(p.n_active, target), p.effort, -p.n_active, p.gold, len(p.units)))
    return plans[:limit]


def _make_plan(roster: Roster, members: frozenset, counts: list[int], cost: float, board: list[str],
               bench: list[str], trait_ids: list[str], emblems: Counter, stars: dict[str, int],
               collab: frozenset) -> Plan:
    order = {u: i for i, u in enumerate(board)}
    order.update({u: 100 + i for i, u in enumerate(bench)})
    units = tuple(sorted(members, key=lambda u: (order.get(u, 1000), -roster.champs[u].cost,
                                                 roster.champs[u].code)))
    cnt = Counter({t: n for t, n in zip(trait_ids, counts) if n})
    act = sorted(active_traits(roster, cnt), key=lambda t: (-cnt[t], roster.traits[t].name))
    buy = tuple(u for u in units if u not in board and u not in bench)
    return Plan(units=units, keep=tuple(u for u in units if u in board),
                from_bench=tuple(u for u in units if u in bench), buy=buy, effort=round(cost, 2),
                gold=sum(roster.champs[u].cost for u in buy), counts=dict(cnt), active=act,
                near=near_traits(roster, cnt))


# ---------------------------------------------------------------- 陣容碼

CODE_RE = re.compile(r"\b02([0-9a-fA-F]{3,60}?)TFTSet(\d+)\b")


def encode_team_code(roster: Roster, units: Iterable[str], set_no: int = 19) -> str:
    codes = [roster.champs[u].code for u in units if u in roster.champs][:TEAM_SLOTS]
    codes += ["000"] * (TEAM_SLOTS - len(codes))
    return "02" + "".join(codes) + f"TFTSet{set_no}"


def decode_team_code(roster: Roster, text: str) -> list[str]:
    """從貼上的文字找出陣容碼並轉成英雄 ID；格式錯誤丟 ValueError。不認得的代碼略過。"""
    m = CODE_RE.search((text or "").strip())
    if not m:
        raise ValueError("看不懂這段陣容碼：應該長得像 02…TFTSet19（遊戲隊伍規劃器按「複製」）")
    body = m.group(1)
    if len(body) % 3:
        raise ValueError("陣容碼長度不對，可能沒有複製完整")
    lookup = roster.by_code()
    out = []
    for i in range(0, len(body), 3):
        uid = lookup.get(body[i:i + 3].lower())
        if uid and uid not in out:
            out.append(uid)
    return out
