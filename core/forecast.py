"""三段式預估：到得了嗎（抽牌機率）、到了多強（陣容強度）、撐得到嗎（血量）。

預估名次 = P(撐得到) × [到了多強 + 晚刷代價 + (一般到位率 − 你的到位率) × 到位落差] + (1 − P(撐得到)) × 提早出局名次

  到了多強   = 陣容平均名次（依樣本數往 4.5 收縮）− 裝備優勢 − 海克斯優勢
               優勢 = 你對這套的契合分 − 你對所有候選陣容的平均契合分，所以只會讓陣容之間互相消長。
  到得了嗎   = 主力英雄（拿裝順序前 3 位，主 C 比重最高）升到目標星數的加權平均機率。逐格商店用馬可夫鏈計算，
               這是整個模型裡唯一用到動態規劃的地方。MetaTFT 的平均名次已經包含「一般玩家的到位率」，
               所以這裡只算你和一般情況的差距（同一個模型算兩次，假設的誤差會互相抵銷）。
  撐得到嗎   = 從現在到刷牌那回合，依場上戰力估每場輸的機率；刷完之後再用輸贏各半多算幾場
               （血太少就算成形也翻不了身），血量歸零前都撐過的機率。
  什麼時候刷 = 有填等級金幣時，從「現在刷」逐回合比到表定回合之後幾回合，取預估名次最好的時間點。
               晚刷錢多、等級高，但比表定多打的那幾場會掉血：預期掉的血 × hp_place 算進名次，
               所以場上偏強可以多存，偏弱就得早刷。

沒填的欄位一律不計入（中性），不會被當成 0：
  沒填等級或金幣 → 不算「到得了嗎」；沒填血量或回合 → 不算「撐得到嗎」；
  沒填張數的英雄 → 那隻以一般情況估；有填的照填的算。

「一般情況」有對局資料就用資料（daily_meta.json 每套陣容的 calib，etl/metatft_comps.py 從 MetaTFT 對局明細整理）：
  目標星數   = 過半數的最終盤面做到幾星；出場不到一半的當變體，不算主力。
  一般刷幾次 = 這套陣容的玩家在各等級實際刷牌的次數；另外每回合有一次免費商店（遊戲規則）。
  到位落差   = 「到位的盤面」和「沒到位的盤面」平均名次差多少，每隻英雄各自量。
               這是相關不是因果（沒到位的人通常血也少），當上限看。
  這些都是最終盤面的統計，所以有資料時「到得了嗎」問的是「打到最後湊不湊得齊」：
  你的刷牌預算取代一般玩家在刷牌等級以下刷的次數，之後更高等級再刷的部分照一般情況算。
  有填血量時，刷完站穩之後才拿得到的牌（之後的免費商店、更高等級的刷牌）要打折：
  折數 = 你活到那一回合的機率 ÷ 一般玩家活到那一回合的機率（最多 1）。血少的人等不到後期的牌。
沒有 calib 的陣容（抓不到資料、Mock、測試）退回規則常數：只算刷牌那一回合、目標星數依費用與賭注推。

ForecastConfig 分三區：遊戲規則是查來的（Set 19，2026-12）；假設區沒有資料可校準；最後一區只有資料校準時用到。
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Any

from .models import Comp, MetaDB, PlayerState, Unit

_STAGE = re.compile(r"\s*([1-7])\s*[-－.]\s*([1-7])\s*")
PVP_ROUNDS = (1, 2, 3, 5, 6)        # 每階段第 4 回合是選秀、第 7 回合是野怪
BOARD_ZH = {"weak": "偏弱", "even": "普通", "strong": "偏強"}


@dataclass
class ForecastConfig:
    # ------------------------------------------------ 遊戲規則（Set 19；tftflow、littlebuddybot 兩站數字一致）
    # 等級 → 每格商店出現 1～5 費的機率
    shop_odds: dict = field(default_factory=lambda: {
        1: (1.00, 0, 0, 0, 0), 2: (1.00, 0, 0, 0, 0), 3: (.75, .25, 0, 0, 0), 4: (.55, .30, .15, 0, 0),
        5: (.45, .33, .20, .02, 0), 6: (.30, .40, .25, .05, 0), 7: (.16, .30, .43, .10, .01),
        8: (.15, .20, .32, .30, .03), 9: (.10, .17, .25, .33, .15), 10: (.05, .10, .20, .40, .25)})
    # 等級 → 升到下一級要的經驗
    xp_to_next: dict = field(default_factory=lambda: {1: 2, 2: 2, 3: 6, 4: 10, 5: 20, 6: 36, 7: 60, 8: 68, 9: 68})
    # 費用階級 → (每隻英雄張數, 不用解鎖就在牌池的英雄數)；daily_meta.json 有 pool 時以它為準
    pool: dict = field(default_factory=lambda: {1: (30, 14), 2: (25, 13), 3: (18, 14), 4: (10, 13), 5: (9, 8)})
    # 階段 → 輸一場的基礎傷害（另外每隻存活的敵方英雄 +1）
    stage_damage: dict = field(default_factory=lambda: {1: 0, 2: 2, 3: 6, 4: 7, 5: 10, 6: 12, 7: 17})

    # ------------------------------------------------ 假設（沒有資料可校準，想調就改這裡）
    passive_xp: int = 2                 # 每回合自動拿的經驗
    base_income: float = 5.0            # 每回合基本金幣
    interest_cap: int = 5               # 利息上限（每 10 金 1 利息）
    streak_gold: float = 1.0            # 連勝／連敗與單場勝利平均多拿的金幣
    xp_progress: float = 0.4            # 面板沒問目前經驗，當作這一級已經走了四成
    survivors: dict = field(default_factory=lambda: {2: 2, 3: 3, 4: 4, 5: 5, 6: 5, 7: 5})   # 輸的時候對面平均剩幾隻
    lose_prob: dict = field(default_factory=lambda: {"weak": 0.7, "even": 0.5, "strong": 0.3})
    reroll_spike: dict = field(default_factory=lambda: {5: "3-5", 6: "4-1", 7: "4-5"})    # 賭陣最晚該成形的回合
    fast8_spike: str = "4-2"            # 升 8 搜牌的回合
    fast9_spike: str = "5-1"            # 升 9 搜牌的回合
    key_weights: tuple = (1.0, 0.6, 0.4)   # 拿裝順序前幾位算主力，以及各自在到位率裡的比重
    max_delay: int = 5                  # 最多比表定回合晚幾回合刷
    hp_place: float = 0.025             # 比表定晚刷而多掉的血，每 1 血換算成幾名（約 40 血 = 1 名）
    buffer_fights: int = 3              # 刷完之後還要再撐幾場才算站穩
    buffer_lose: float = 0.5            # 刷完之後每場輸的機率
    contest_hold: float = 0.5           # 每個同行平均拿走目標張數的幾成
    ref_roll_gold: dict = field(default_factory=lambda: {"reroll": 110.0, "fast": 40.0})  # 一般玩家能拿來刷牌的金幣
    hit_gap: float = 1.0                # 沒有對局資料時：刷牌那回合主力全到位與全沒到位，最後差幾名
    dead_place: float = 7.5             # 撐不到成形就出局，算第幾名
    item_swing: float = 1.5             # 裝備契合分差 100 分，差幾名
    aug_swing: float = 0.5              # 海克斯契合分差 100 分，差幾名
    shrink_k: float = 250.0             # 平均名次往 prior 收縮的等效樣本數（約等於 名次變異 ÷ 陣容間真實差異）
    prior_place: float = 4.5
    late_reroll_places: float = 1.5     # 沒填等級金幣時，賭陣時機全過扣幾名（沿用舊的回合規則）

    # ------------------------------------------------ 有對局資料（calib）時才用
    use_calib: bool = True              # False = 一律用上面的規則常數
    min_presence: float = 0.5           # 主力候選出場不到這個比例 → 當變體，不算主力
    start_stage: str = "2-1"            # 免費商店從這一回合算起
    end_stage: str = "6-1"              # 算到這一回合（假設：一般一局打到這附近）
    commit_held: dict = field(default_factory=lambda: {3: 3})   # 目標星數 → 決定玩這套時通常已有幾張（假設，見 README 對照表）
    gap_scale: float = 1.0              # 到位落差打幾折（資料量到的是上限）


def forecast_config(db: MetaDB, cfg: ForecastConfig | None = None) -> ForecastConfig:
    """套用 daily_meta.json 的全域校準值（名次收縮強度、收縮的目標名次）；沒有就維持預設。"""
    cfg = cfg or ForecastConfig()
    c = db.calib if cfg.use_calib else {}
    kw = {k: float(c[k]) for k in ("shrink_k", "prior_place") if isinstance(c.get(k), (int, float)) and c[k] > 0}
    return replace(cfg, **kw) if kw else cfg


# ====================================================================== 回合

def stage_round(stage: str | None) -> int | None:
    """'4-2' → 從 1-1 起算的第幾回合（第 1 階 4 回合，之後每階 7 回合）；格式不對回 None。"""
    m = _STAGE.fullmatch(stage or "")
    if not m:
        return None
    s, r = int(m.group(1)), int(m.group(2))
    return r if s == 1 else 4 + (s - 2) * 7 + r


def rounds_until(stage: str | None, target: str) -> int:
    """現在到 target 還有幾回合；已經到了或過了回 0。沒填回合也回 0（當作現在就刷）。"""
    a, b = stage_round(stage), stage_round(target)
    return max(0, b - a) if a is not None and b is not None else 0


def round_stage(i: int) -> tuple[int, int]:
    """stage_round 的反函數：第幾回合 → (階段, 回合)。"""
    return (1, i) if i <= 4 else (2 + (i - 5) // 7, (i - 5) % 7 + 1)


def stage_label(i: int) -> str:
    return "%d-%d" % round_stage(i)


def loss_damage(i: int, cfg: ForecastConfig) -> float:
    """第 i 回合輸一場扣多少血（基礎傷害 + 對面平均存活數）。"""
    s = min(max(round_stage(i)[0], min(cfg.stage_damage)), max(cfg.stage_damage))
    return cfg.stage_damage[s] + cfg.survivors.get(s, 0)


def fight_damages(a: int, b: int, cfg: ForecastConfig) -> list[float]:
    """第 a 回合（含）到第 b 回合（不含）之間，每一場對戰輸掉會扣的血。選秀與野怪回合不算。"""
    return [loss_damage(i, cfg) for i in range(a, b)
            if round_stage(i)[0] >= 2 and round_stage(i)[1] in PVP_ROUNDS]


# ====================================================================== 經濟

def project_gold(gold: float, rounds: int, cfg: ForecastConfig) -> float:
    """不花錢存到成形回合會有多少金幣。"""
    g = float(gold)
    for _ in range(rounds):
        g += cfg.base_income + min(int(g) // 10, cfg.interest_cap) + cfg.streak_gold
    return g


def level_up(level: int, target: int, gold: float, rounds: int, cfg: ForecastConfig) -> tuple[int, float]:
    """升到 target 級（買經驗 4 金 4 點），錢不夠就停在升得到的等級。回傳 (等級, 剩下的金幣)。"""
    xp = cfg.passive_xp * rounds + cfg.xp_progress * cfg.xp_to_next.get(level, 0)
    while level < target and level in cfg.xp_to_next:
        need = cfg.xp_to_next[level] - xp
        if need > 0:
            cost = 4 * math.ceil(need / 4)
            if cost > gold:
                break
            gold -= cost
            xp = cost - need
        else:
            xp = -need
        level += 1
    return level, gold


# ====================================================================== 到得了嗎

def hit_prob(need: int, slots: int, odds: float, unit_left: float, tier_left: float) -> float:
    """看 slots 格商店，抽到至少 need 張指定英雄的機率。

    狀態 = 已抽到幾張；每看一格，以「該費用機率 × 這隻剩下的張數 ÷ 同費剩下的總張數」前進一格。
    """
    if need <= 0:
        return 1.0
    if slots <= 0 or odds <= 0 or unit_left < need or tier_left <= 0:
        return 0.0
    # 一次算出整條曲線並快取：比較不同刷牌時機時，同一隻英雄只差在看幾格
    return _hit_curve(need, -(-slots // 250) * 250, odds, unit_left, tier_left)[slots]


@lru_cache(maxsize=4096)
def _hit_curve(need: int, slots: int, odds: float, unit_left: float, tier_left: float) -> tuple[float, ...]:
    """curve[k] = 看了 k 格之後已經抽到 need 張的機率（k = 0～slots）。"""
    dist = [1.0] + [0.0] * need               # dist[j] = 已抽到 j 張；j = need 是終點
    curve = [0.0]
    for _ in range(slots):
        for j in range(need - 1, -1, -1):
            move = dist[j] * min(1.0, odds * (unit_left - j) / (tier_left - j))
            dist[j] -= move
            dist[j + 1] += move
        curve.append(dist[need])
    return tuple(curve)


def roll_plan(comp: Comp, cfg: ForecastConfig) -> tuple[int, str, int]:
    """(搜牌等級, 成形回合, 賭幾費以下的三星；不是賭陣為 0)。"""
    ps = comp.playstyle.lower().replace(" ", "")
    m = re.search(r"lvl(\d)", ps)
    if comp.style == "reroll" or (m and int(m.group(1)) in cfg.reroll_spike):
        units = comp.item_units()
        lvl = int(m.group(1)) if m else (_tier(units[0]) + 4 if units else 6)
        lvl = min(max(lvl, min(cfg.reroll_spike)), max(cfg.reroll_spike))
        return lvl, cfg.reroll_spike[lvl], lvl - 4
    if "fast9" in ps:
        return 9, cfg.fast9_spike, 0
    return 8, cfg.fast8_spike, 0


def _tier(u: Unit) -> int:
    return min(max(u.cost, 1), 5)


def _odds(cfg: ForecastConfig, level: int, tier: int) -> float:
    return cfg.shop_odds[min(max(level, 1), max(cfg.shop_odds))][tier - 1]


def _profile(comp: Comp, cfg: ForecastConfig) -> dict[str, Any] | None:
    """對局資料整理出的一般打法：{rolls 各等級刷幾次, level_at [(第幾回合, 升到幾等)], units}；沒有回 None。"""
    c = comp.calib if cfg.use_calib else None
    if not c or not c.get("rolls") or not c.get("units"):
        return None
    at = sorted((stage_round(s), int(lv)) for lv, s in (c.get("level_at") or {}).items() if stage_round(s))
    rolls = {int(k): float(v) for k, v in c["rolls"].items() if float(v) > 0}
    return {"rolls": rolls, "level_at": at, "units": c["units"]} if at and rolls else None


def _typical_level(prof: dict[str, Any], i: int) -> int:
    """一般玩家在第 i 回合是幾等。"""
    reached = [lv for r, lv in prof["level_at"] if r <= i]
    return max(reached) if reached else prof["level_at"][0][1] - 1


def _model(comp: Comp, cfg: ForecastConfig) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """(一般打法或 None, 主力英雄 [{unit, tier, star, total 要幾張, w 比重, gap 到位落差, have 一般已有幾張}])。

    有對局資料：目標星數與到位落差用資料量到的；出場不到一半、或到不到位看不出名次差的不算主力。
    沒有：5 費 1 星；賭陣裡費用不超過賭注的輸出位 3 星；其餘（含坦克）2 星。一般已有目標的三分之一。
    """
    units = list(zip(cfg.key_weights, comp.item_units()))
    prof = _profile(comp, cfg)
    if prof:
        rows = []
        for w, u in units:
            c = prof["units"].get(u.unit_id) or {}
            star, gap = int(c.get("star") or 0), float(c.get("gap") or 0)
            if star < 1 or gap <= 0 or float(c.get("on") or 0) < cfg.min_presence:
                continue
            total = 3 ** (star - 1)
            rows.append({"unit": u, "tier": _tier(u), "star": star, "total": total, "w": w, "gap": gap,
                         "have": min(cfg.commit_held.get(star, 0), total - 1)})
        if rows:
            return prof, rows
    bet = roll_plan(comp, cfg)[2]
    rows = []
    for w, u in units:
        t = _tier(u)
        star = 1 if t == 5 else (3 if bet and t <= bet and u.role != "tank" else 2)
        rows.append({"unit": u, "tier": t, "star": star, "total": 3 ** (star - 1), "w": w, "gap": cfg.hit_gap,
                     "have": 3 ** (star - 1) // 3})
    return None, rows


def key_targets(comp: Comp, cfg: ForecastConfig) -> list[tuple[Unit, int, int, int]]:
    """主力英雄與目標：[(英雄, 費用階級, 目標星數, 需要張數)]。規則見 _model。"""
    return [(r["unit"], r["tier"], r["star"], r["total"]) for r in _model(comp, cfg)[1]]


def _pvp(i: int) -> bool:
    return round_stage(i)[0] >= 2 and round_stage(i)[1] in PVP_ROUNDS


def _alive_curve(hp: float, a: int, b: int, lose, cfg: ForecastConfig) -> list[float]:
    """血量 hp、從第 a 回合開始：[第 a、a+1 … b 回合開始時還活著的機率]。lose(i) = 第 i 回合那場輸的機率。"""
    dist: dict[float, float] = {float(hp): 1.0}
    out = []
    for i in range(a, b + 1):
        out.append(sum(dist.values()))
        if i < b and _pvp(i):
            dmg, p = loss_damage(i, cfg), lose(i)
            nxt: dict[float, float] = defaultdict(float)
            for h, pr in dist.items():
                nxt[h] += pr * (1 - p)
                if h - dmg > 0:
                    nxt[h - dmg] += pr * p
            dist = nxt
    return out


def _later_credit(state: PlayerState, cfg: ForecastConfig, now: int, roll_at: int, start: int, end: int,
                  memo: dict | None):
    """seen(i)：第 i 回合才拿得到的牌算幾成。沒填血量或回合 → 一律 1。

    刷完再打 buffer_fights 場之前的死亡已經算在「撐得到嗎」，這裡只看那之後：
    你（刷完後每場輸 buffer_lose）活到第 i 回合的機率 ÷ 一般玩家（100 血從頭輸贏各半）的，最多 1。
    """
    if state.hp is None or stage_round(state.stage) is None or now >= end:
        return lambda i: 1.0
    memo = {} if memo is None else memo
    key = ("later", roll_at)
    if key not in memo:
        if "typical" not in memo:
            memo["typical"] = _alive_curve(100, start, end, lambda i: cfg.lose_prob["even"], cfg)
        before = cfg.lose_prob[state.board if state.board in cfg.lose_prob else "even"]
        mine = _alive_curve(state.hp, now, end, lambda i: before if i < roll_at else cfg.buffer_lose, cfg)
        k, fights = roll_at, 0
        while fights < cfg.buffer_fights and k < end:            # 站穩的那一回合：之前的風險不重複算
            fights += _pvp(k)
            k += 1
        typ = memo["typical"]
        out = []
        for i in range(now, end + 1):
            if i <= k or not mine[k - now]:
                out.append(1.0 if i <= k else 0.0)
                continue
            me = mine[i - now] / mine[k - now]
            ty = typ[i - start] / typ[k - start] if k >= start and typ[k - start] else 1.0
            out.append(min(1.0, me / ty) if ty else 1.0)
        memo[key] = out
    curve = memo[key]
    return lambda i: curve[min(max(i, now), end) - now]


def _reach_calib(comp: Comp, db: MetaDB, cfg: ForecastConfig, prof: dict[str, Any], targets: list[dict[str, Any]],
                 state: PlayerState, level: int, gold: float, rounds: int, lvl: int,
                 spike: str, memo: dict | None = None) -> tuple[list[dict[str, Any]], list[float], list[float], int]:
    """有對局資料時的到位率：打到最後（end_stage）每隻主力湊齊的機率，你的和一般玩家的。

    看到幾格「該費用的牌」= 刷牌 + 每回合一次免費商店，各依當時等級的機率累加。
      你：   現在起的免費商店 + 你的刷牌預算（在 level 級）+ 一般玩家在更高等級刷的次數；
             沒填張數的英雄再加上一般玩家到現在為止看過的免費商店與決定玩這套時已有的張數。
             有填血量時，刷完站穩之後的那些依 _later_credit 打折。
      一般： 整局的免費商店 + 各等級實際刷的次數。
    """
    start, end = stage_round(cfg.start_stage), stage_round(cfg.end_stage)
    now = stage_round(state.stage)
    if now is None:
        now = stage_round(spike)                                 # 沒填回合：當作就在表定回合
    roll_at = now + rounds
    others = comp.stats.pick_rate * 7 / 8
    held = dict(state.units)
    shops = max(0, int(gold // 2))
    seen = _later_credit(state, cfg, now, roll_at, start, end, memo)
    level_round = {lv_: r_ for r_, lv_ in prof["level_at"]}       # 一般玩家哪一回合升到這一級（沒有 = 快結束時）

    def mine(i: int) -> int:                                     # 你在第 i 回合幾等：刷之前跟著一般節奏升到刷牌等級
        typ = _typical_level(prof, i)
        return max(state.level, min(typ, level)) if i < roll_at else max(level, typ)

    rows, ps, refs = [], [], []
    for r in targets:
        u, t, total = r["unit"], r["tier"], r["total"]
        free = lambda a, b, lv: sum(5 * _odds(cfg, lv(i), t) for i in range(a, b))
        ahead = (shops * 5 * _odds(cfg, level, t)
                 + sum(5 * _odds(cfg, mine(i), t) * seen(i) for i in range(max(now, start), end))
                 + sum(n * 5 * _odds(cfg, lv_, t) * seen(max(roll_at, level_round.get(lv_, end - 1)))
                       for lv_, n in prof["rolls"].items() if lv_ > max(lvl, level)))
        typical = (sum(n * 5 * _odds(cfg, lv_, t) for lv_, n in prof["rolls"].items())
                   + free(start, end, lambda i: _typical_level(prof, i)))
        entered = u.unit_id in held
        have = min(held[u.unit_id], total) if entered else r["have"]
        slots = ahead if entered else ahead + free(start, min(now, end), lambda i: _typical_level(prof, i))
        copies, base = (db.unit_pool or cfg.pool).get(t) or cfg.pool[t]
        taken = others * total * cfg.contest_hold
        tier_all = copies * (base + (1 if u.unlock else 0))
        p = hit_prob(total - have, int(round(slots)), 1.0, copies - have - taken, tier_all - have - taken)
        ref = hit_prob(total - r["have"], int(round(typical)), 1.0, copies - r["have"] - taken,
                       tier_all - r["have"] - taken)
        ps.append(p)
        refs.append(ref)
        rows.append({"unit_id": u.unit_id, "unit": u.name, "star": r["star"], "held": have, "need": total - have,
                     "p": round(p, 3), "ref": round(ref, 3), "entered": entered})
    return rows, ps, refs, shops


def _reach(comp: Comp, db: MetaDB, cfg: ForecastConfig, level: int, gold: float,
           held: dict[str, int] | None) -> tuple[float, list[dict[str, Any]], int]:
    """在 level 級用 gold 金幣刷牌，主力各自達標機率的加權平均。

    held 裡沒有的英雄用一般情況（已有目標的三分之一）；有列出的照填的張數算，填 0 就是 0。
    """
    tg = key_targets(comp, cfg)
    others = comp.stats.pick_rate * 7 / 8                       # 其他 7 人裡平均幾個同行
    held = held or {}
    rows = []
    for u, t, star, total in tg:
        have = min(held[u.unit_id], total) if u.unit_id in held else total // 3
        rows.append([u, t, star, total, have])
    shops = max(0, int(gold // 2))          # 買牌的錢當作由賣掉被換下來的英雄支應，不從刷牌預算扣
    odds_row = cfg.shop_odds.get(min(max(level, 1), max(cfg.shop_odds)), ())
    out = []
    for u, t, star, total, have in rows:
        copies, base = (db.unit_pool or cfg.pool).get(t) or cfg.pool[t]
        taken = others * total * cfg.contest_hold
        p = hit_prob(total - have, shops * 5, odds_row[t - 1] if odds_row else 0.0,
                     copies - have - taken, copies * (base + (1 if u.unlock else 0)) - have - taken)
        out.append({"unit_id": u.unit_id, "unit": u.name, "star": star, "held": have, "need": total - have,
                    "p": round(p, 3), "entered": u.unit_id in held})
    w = cfg.key_weights[: len(out)]
    return (sum(a * x["p"] for a, x in zip(w, out)) / sum(w) if out else 0.0), out, shops


def reach(comp: Comp, state: PlayerState, db: MetaDB, cfg: ForecastConfig,
          rounds: int | None = None, memo: dict | None = None) -> dict[str, Any] | None:
    """再存 rounds 回合才刷（None = 存到表定回合）的到位率，與一般玩家的到位率。

    沒填等級或金幣、或陣容沒有指定裝備的英雄 → None（不計入）。
    """
    if state.level is None or state.gold is None or not comp.item_units():
        return None
    lvl, spike, bet = roll_plan(comp, cfg)
    if rounds is None:
        rounds = rounds_until(state.stage, spike)
    saved = project_gold(state.gold, rounds, cfg)
    target = max(lvl, state.level) if bet else lvl
    level, gold = level_up(state.level, target, saved, rounds, cfg)
    prof, targets = _model(comp, cfg)
    if prof:
        rows, ps, refs, shops = _reach_calib(comp, db, cfg, prof, targets, state, level, gold, rounds, lvl, spike,
                                             memo)
        ws = [t["w"] for t in targets]
        p, ref = (sum(w * x for w, x in zip(ws, xs)) / sum(ws) for xs in (ps, refs))
        places = cfg.gap_scale * sum(w * (b - a) * t["gap"] for w, a, b, t in zip(ws, ps, refs, targets)) / sum(ws)
    else:
        p, rows, shops = _reach(comp, db, cfg, level, gold, dict(state.units))
        ref, _, _ = _reach(comp, db, cfg, lvl, cfg.ref_roll_gold["reroll" if bet else "fast"], None)
        places = (ref - p) * cfg.hit_gap
    now = stage_round(state.stage)
    return {"p": round(p, 3), "ref": round(ref, 3), "places": round(places, 3), "calibrated": bool(prof),
            "spike": spike, "rounds": rounds,
            "when": stage_label(now + rounds) if now is not None and rounds else None, "level": level,
            "roll_gold": round(gold), "shops": shops, "units": rows,
            "units_entered": all(r["entered"] for r in rows), "delay": 0, "late_places": 0.0}


# ====================================================================== 撐得到嗎

def survive_prob(hp: int, damages: list[float], p_lose: float) -> tuple[float, float]:
    """(撐過這幾場的機率, 撐過時的平均血量)。"""
    dist: dict[float, float] = {float(hp): 1.0}
    for d in damages:
        nxt: dict[float, float] = defaultdict(float)
        for h, pr in dist.items():
            nxt[h] += pr * (1 - p_lose)
            if h - d > 0:
                nxt[h - d] += pr * p_lose
        dist = nxt
    alive = sum(dist.values())
    return alive, (sum(h * p for h, p in dist.items()) / alive if alive else 0.0)


def survive(comp: Comp, state: PlayerState, cfg: ForecastConfig,
            rounds: int | None = None) -> dict[str, Any] | None:
    """撐到 rounds 回合後刷牌（None = 表定回合）、刷完再站穩幾場的機率。

    沒填血量或回合 → None（不計入）。沒填場上戰力當普通。
    """
    now = stage_round(state.stage)
    if state.hp is None or now is None:
        return None
    if rounds is None:
        rounds = rounds_until(state.stage, roll_plan(comp, cfg)[1])
    board = state.board if state.board in cfg.lose_prob else "even"
    before = fight_damages(now, now + rounds, cfg)
    dist: dict[float, float] = {float(state.hp): 1.0}
    hp_then = float(state.hp)
    fights = [(d, cfg.lose_prob[board]) for d in before] \
        + [(loss_damage(now + rounds, cfg), cfg.buffer_lose)] * cfg.buffer_fights
    for i, (dmg, p_lose) in enumerate(fights):
        if i == len(before):                  # 刷牌當下：還活著的情況下平均剩多少血
            alive = sum(dist.values())
            hp_then = sum(h * p for h, p in dist.items()) / alive if alive else 0.0
        nxt: dict[float, float] = defaultdict(float)
        for h, pr in dist.items():
            nxt[h] += pr * (1 - p_lose)
            if h - dmg > 0:
                nxt[h - dmg] += pr * p_lose
        dist = nxt
    return {"p": round(sum(dist.values()), 3), "when": stage_label(now + rounds), "fights": len(before),
            "board": board, "hp_then": round(hp_then), "buffer": cfg.buffer_fights}


def plan(comp: Comp, state: PlayerState, db: MetaDB, cfg: ForecastConfig, strength: float,
         memo: dict | None = None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """挑刷牌時機：回傳那個時機的 (到位率, 存活率)。

    沒填等級金幣 → 照表定回合，只算存活。有填 → 從「現在刷」逐回合比到表定回合之後 max_delay 回合，
    取預估名次最好的時間點（同分取早的）。比表定早刷只在升得到刷牌等級時才考慮。
    比表定晚刷要付代價（rc["late_places"]）：
    多打的那幾場預期掉的血 × hp_place。沒填回合 → 當作現在刷。
    memo：存活率只跟局面和等幾回合有關，同一個局面算多套陣容時可以共用。
    """
    memo = {} if memo is None else memo
    now = stage_round(state.stage)
    nominal = rounds_until(state.stage, roll_plan(comp, cfg)[1])

    def alive(d: int) -> dict[str, Any] | None:
        if d not in memo:
            memo[d] = survive(comp, state, cfg, d)
        return memo[d]

    if reach(comp, state, db, cfg) is None:
        return None, alive(nominal)
    p_lose = cfg.lose_prob[state.board if state.board in cfg.lose_prob else "even"]
    roll_level = roll_plan(comp, cfg)[0]
    best: tuple[float, dict[str, Any], dict[str, Any] | None] | None = None
    for d in range(nominal + (cfg.max_delay if now is not None else 0) + 1):
        rc, sv = reach(comp, state, db, cfg, d, memo), alive(d)
        if d < nominal and rc["level"] < roll_level:
            continue                      # 還升不到這套的刷牌等級就提早刷，不算這套陣容的打法
        late = 0.0
        if now is not None and d > nominal:
            late = cfg.hp_place * p_lose * sum(fight_damages(now + nominal, now + d, cfg))
        rc["delay"], rc["late_places"] = max(0, d - nominal), round(late, 3)
        e = expected_placement(strength, 0, 0, 0, 0, rc["places"], (sv or {}).get("p"), late, cfg)[1]
        if best is None or e < best[0]:
            best = (e, rc, sv)
    return best[1], best[2]


# ====================================================================== 合成預估名次

def base_placement(comp: Comp, cfg: ForecastConfig) -> float:
    """平均名次依樣本數往 prior 收縮；沒有樣本數（Mock）就用原值。"""
    n = comp.stats.games
    if n <= 0:
        return comp.stats.avg_placement
    return (n * comp.stats.avg_placement + cfg.shrink_k * cfg.prior_place) / (n + cfg.shrink_k)


def expected_placement(base: float, s_item: float, s_aug: float, ref_item: float, ref_aug: float,
                       reach_places: float | None, p_survive: float | None,
                       late_places: float, cfg: ForecastConfig) -> tuple[float, float]:
    """回傳 (到了多強, 預估名次)。

    reach_places：到位率和一般情況的差距換算成的名次（reach()["places"]）；None = 沒填等級金幣，不計入。
    late_places：有到位率時是「比表定晚刷」的代價；沒有時是舊回合規則換算的賭陣逾時。
    兩者講的是同一件事，呼叫端只會給其中一個。
    """
    strength = base - cfg.item_swing * (s_item - ref_item) / 100 - cfg.aug_swing * (s_aug - ref_aug) / 100
    alive = strength + late_places + (reach_places or 0.0)
    ps = 1.0 if p_survive is None else p_survive
    exp = ps * alive + (1 - ps) * cfg.dead_place
    return round(strength, 3), round(min(8.0, max(1.0, exp)), 3)
