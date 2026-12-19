"""TFT 鐵頭輔助系統：Streamlit 副螢幕面板（Phase 2）。

啟動：streamlit run app.py
左欄輸入局內狀態（散件、成裝、海克斯；選填回合、等級、金幣、血量、場上戰力、主力英雄張數），
右欄依預估名次顯示推薦陣容與行動指令。
資料：data/daily_meta.json（python -m etl.metatft_comps 產生）、data/augment_tiers.json、data/augments/augments_all.json。
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import json
import time
from html import escape as esc

import streamlit as st

from core.demo import is_demo
from core.coach_output import check_grounding, game_vocab, log_run, normalize_advice, parse_partial_json
from core.forecast import ForecastConfig, key_targets
from core.llm_coach import CoachError, CoachInterrupted, GeminiCoach, find_api_key
from core.matcher import STATUS_ZH, rank_comps, reach_note, survive_note, to_llm_context
from core.models import MetaDB, PlayerState, item_kind

ROOT = Path(__file__).parent
BOARD = {"偏弱": "weak", "普通": "even", "偏強": "strong"}
DATA_FILES = {"MetaTFT 每日資料": "data/daily_meta.json", "測試 Mock（有站位）": "data/mock_meta.json"}
ROLE_ZH = {"carry": "主C", "secondary_carry": "副C", "tank": "主坦", "flex": "掛件"}
ROLE_ICON = {"carry": "🗡️", "secondary_carry": "✨", "tank": "🛡️", "flex": "·"}
STALE_DAYS = 2   # 每日資料超過幾天沒更新就警告（排程沒跑、電腦一直沒開時）
DEMO = is_demo()  # 公開展示版：資料是固定快照、不開放 AI 教練（見 core/demo.py）

st.set_page_config(page_title="TFT 鐵頭輔助", page_icon="♟️", layout="wide", initial_sidebar_state="collapsed")
st.markdown("""<style>
.block-container {padding-top: 1rem; padding-bottom: 1rem; max-width: 1500px;}
h3, h4, h5 {letter-spacing: .02em;}
div[data-testid="stButton"] button {width: 100%; padding: .22rem .3rem; border-radius: 8px; min-height: 2.1rem;}
div[data-testid="stButton"] button[kind="primary"], button[data-testid="baseButton-primary"] {color: #15110a !important; font-weight: 700;}
div[data-testid="stButton"] button[kind="secondary"] {background: #1c2331; border-color: #2c3447;}
div[data-testid="stTabs"] button p {font-size: 1rem; font-weight: 600;}
.sec {font-size: .78rem; font-weight: 700; letter-spacing: .12em; color: #c8aa6e; text-transform: uppercase;
      margin: .9rem 0 .35rem; border-bottom: 1px solid #2a3142; padding-bottom: .2rem;}
.muted {color: #8b93a7; font-size: .82rem;}
.card {background: #171d29; border: 1px solid #2a3142; border-radius: 12px; padding: .7rem .9rem; margin-bottom: .5rem;}
.hero {display: flex; gap: 1rem; align-items: center;}
.score {min-width: 74px; height: 74px; border-radius: 50%; display: flex; flex-direction: column; align-items: center;
        justify-content: center; border: 3px solid #c8aa6e; background: radial-gradient(#2a2416, #171d29);}
.score b {font-size: 1.7rem; line-height: 1; color: #f0d79a;} .score span {font-size: .65rem; color: #8b93a7;}
.hero-name {font-size: 1.35rem; font-weight: 800; margin-bottom: .25rem;}
.chips {display: flex; flex-wrap: wrap; gap: .3rem; margin-bottom: .35rem;}
.chip {background: #222a3a; border: 1px solid #2f3850; border-radius: 999px; padding: .05rem .55rem; font-size: .78rem;}
.chip.gold {border-color: #c8aa6e; color: #f0d79a;} .chip.warn {border-color: #e0525288; color: #ff8f8f; background: #3a1d22;}
.chip.ok {border-color: #4caf7a88; color: #8fe0b0;}
.bars {display: flex; gap: .8rem;} .bar {flex: 1; font-size: .72rem; color: #8b93a7;}
.bar i {display: block; height: 6px; border-radius: 3px; background: #2a3142; margin-top: 2px; overflow: hidden;}
.bar i u {display: block; height: 100%; background: linear-gradient(90deg, #8a6d3b, #f0d79a);}
.units {display: flex; flex-wrap: wrap; gap: .55rem;}
.unit {width: 78px; text-align: center; font-size: .75rem;}
.unit .pt {position: relative; width: 56px; height: 56px; margin: 0 auto; border-radius: 10px; border: 2px solid #8f9aa8;
           overflow: hidden; background: #0d1117;}
.unit .pt img {width: 100%; height: 100%; object-fit: cover;}
.unit .rl {position: absolute; left: 0; right: 0; bottom: 0; background: #000a; font-size: .62rem; line-height: 1.25;}
.c1 {border-color: #8f9aa8 !important;} .c2 {border-color: #22a35a !important;} .c3 {border-color: #2f7fd8 !important;}
.c4 {border-color: #b44fd6 !important;} .c5 {border-color: #e8b23a !important;}
.unit .nm {margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;}
.unit .its {display: flex; justify-content: center; gap: 2px; margin-top: 2px;}
.it {width: 22px; height: 22px; border-radius: 4px; border: 1px solid #000;}
.it.done {outline: 2px solid #4caf7a;} .it.slammable {outline: 2px solid #f0d79a; box-shadow: 0 0 6px #f0d79a;}
.it.partial {opacity: .7; outline: 1px dashed #c8aa6e;} .it.missing {opacity: .3; filter: grayscale(1);}
.row {display: flex; align-items: center; gap: .35rem; flex-wrap: wrap; margin: .15rem 0;}
.ic {width: 26px; height: 26px; border-radius: 5px; border: 1px solid #000; vertical-align: middle;}
.ic.sm {width: 20px; height: 20px;} .ic.lg {width: 34px; height: 34px;}
.cnt {font-weight: 700; color: #f0d79a; font-size: .85rem; margin-right: .35rem;}
.arrow {color: #8b93a7;}
.bench {display: flex; flex-wrap: wrap; gap: .4rem; min-height: 30px;}
.bench .b {position: relative;} .bench .b sup {position: absolute; right: -4px; top: -6px; background: #c8aa6e; color: #111;
            border-radius: 999px; font-size: .62rem; font-weight: 800; padding: 0 4px;}
.aug {display: inline-flex; align-items: center; gap: .3rem; background: #222a3a; border: 1px solid #2f3850;
      border-radius: 8px; padding: .15rem .45rem .15rem .2rem; margin: 0 .3rem .3rem 0; font-size: .8rem;}
.tier {font-weight: 800; font-size: .7rem; padding: 0 .3rem; border-radius: 4px; background: #333; color: #fff;}
.tier.OP {background: #e05252;} .tier.S {background: #e8823a;} .tier.A {background: #c8aa6e; color: #111;}
.tier.B {background: #2f7fd8;} .tier.C {background: #5b6475;}
.board {border-collapse: collapse; margin-top: .3rem;}
.board td {width: 60px; height: 42px; border: 1px solid #2a3142; text-align: center; font-size: .75rem;}
.carry {background: #e0525233;} .secondary_carry {background: #e0a85233;} .tank {background: #5284e033;} .flex {background: #8881;}
</style>""", unsafe_allow_html=True)


# ------------------------------------------------------------------ 資料

@st.cache_resource
def load_db(meta_rel: str, _mtime: float) -> MetaDB:
    return MetaDB.load(ROOT / meta_rel, ROOT / "data/augment_tags.json",
                       ROOT / "data/augment_tiers.json", ROOT / "data/augments/augments_all.json")


with st.sidebar:
    st.header("設定")
    src = st.radio("陣容庫", list(DATA_FILES), index=0)
    meta_path = ROOT / DATA_FILES[src]
    if not meta_path.exists():
        st.error(f"找不到 {meta_path.name}，請先跑 python -m etl.metatft_comps")
        st.stop()
    extra = ["data/augment_tags.json", "data/augment_tiers.json", "data/augments/augments_all.json"]
    mtimes = sum((ROOT / f).stat().st_mtime for f in [DATA_FILES[src], *extra] if (ROOT / f).exists())
    db = load_db(DATA_FILES[src], mtimes)   # 任一資料檔更新就重新載入
    md = db.metadata
    st.caption(f"{md.get('set', '')} · 更新 {str(md.get('updated_at', ''))[:16]}")
    if md.get("rank_tier"):
        st.caption(f"名次統計：{md['rank_tier']}" + (f" · 樣本 {md['rank_sample']:,} 場" if md.get("rank_sample") else ""))
    st.caption(f"{len(db.comps)} 套陣容 · 海克斯評級 {len(db.augment_tiers)} 筆")
    top_k = st.slider("只從前幾大熱門陣容挑（計畫書建議 5～8）", 3, max(3, len(db.comps)),
                      min(8, len(db.comps)))

# 8 基礎散件在前，鍋鏟／平底鍋排最後
components = sorted({x for r in db.item_recipes.values() for x in r},
                    key=lambda c: (("Spatula" in c) or ("FryingPan" in c), c))
completed_options = sorted(db.item_recipes, key=lambda i: (item_kind(i) != "normal", db.name_of(i)))
completed_options += sorted((i for i in db.item_names if item_kind(i) != "normal" and i not in db.item_recipes),
                            key=db.name_of)
augment_options = sorted(db.augment_names, key=lambda a: db.augment_name_of(a)) or \
    sorted({a for c in db.comps for a in c.bis_augments})

ss = st.session_state


def init_state() -> None:
    """建立預設值。每個按鈕的 callback 也會先呼叫：伺服器重啟後在舊分頁點按鈕，callback 會比主程式先跑。"""
    ss.setdefault("loose", Counter())
    ss.setdefault("completed", [])
    ss.setdefault("augments", [])
    ss.setdefault("consumed", Counter())  # 有扣過散件的成裝（移除時把散件還回去）
    ss.setdefault("units", Counter())     # 手上主力英雄張數（沒填 = 以一般情況估）
    ss.setdefault("lock", None)           # 鎖定的陣容 comp_id
    ss.setdefault("ai_text", "")          # 錯誤訊息，或 AI 沒照格式回覆時的原文
    ss.setdefault("ai_advice", None)      # 上一次 AI 教練的結構化建議（pick / why / actions / augment / tempo）
    ss.setdefault("ai_check", None)       # 上一次的幻覺檢查結果
    ss.setdefault("ai_sig", None)         # 解說當時的局勢（用來提示「局勢已變」）


init_state()
# 換資料來源後，不在選項裡的舊值會讓元件報錯，先清掉
ss.augments = [a for a in ss.augments if a in augment_options]
if ss.lock not in {c.comp_id for c in db.comps}:
    ss.lock = None


@st.cache_data
def augment_en_names(_mtime: float) -> dict[str, str]:
    p = ROOT / "data/augments/augments_all.json"
    if not p.exists():
        return {}
    return {a["id"]: a.get("en_name") or "" for a in json.loads(p.read_text(encoding="utf-8"))}


_aug_path = ROOT / "data/augments/augments_all.json"
AUG_EN = augment_en_names(_aug_path.stat().st_mtime if _aug_path.exists() else 0)
by_pick = sorted(db.comps, key=lambda c: c.stats.pick_rate, reverse=True)
pool = by_pick[:top_k]
if ss.lock and ss.lock not in {c.comp_id for c in pool}:   # 鎖定的陣容一定要算分
    pool.append(next(c for c in db.comps if c.comp_id == ss.lock))
hero_augs: dict[str, list[str]] = {}
for _a, _t in db.augment_tags.items():
    for _uid in _t.units:
        hero_augs.setdefault(_uid, []).append(_a)

# 快選清單：依熱門陣容（使用人數加權）統計最常出現的成裝與海克斯
_item_w: Counter = Counter()
_aug_w: Counter = Counter()
for _c in pool:
    for _u in _c.item_units()[:4]:
        for _it in (*_u.bis_items, *_u.emblem_items):
            _item_w[_it] += _c.stats.pick_rate
    for _a in _c.bis_augments:
        _aug_w[_a] += _c.stats.pick_rate
    for _u in _c.units:                                   # 英雄專屬海克斯
        for _a in hero_augs.get(_u.unit_id, ()):
            _aug_w[_a] += _c.stats.pick_rate / 2
quick_items = [i for i, _ in _item_w.most_common(15)]
_tier_rank = {"OP": 0, "S": 1, "A": 2, "B": 3, "C": 4}
quick_augs = sorted((a for a, _ in _aug_w.most_common(15)),
                    key=lambda a: (_tier_rank.get(db.augment_tiers.get(a, ""), 9), -_aug_w[a]))
# 主力英雄（各陣容拿裝順序前 3 位）：unit_id → (名稱, 目標要幾張)
key_units: dict[str, tuple[str, int]] = {}
for _c in pool:
    for _u, _, _, _total in key_targets(_c, ForecastConfig()):
        key_units[_u.unit_id] = (_u.name, max(_total, key_units.get(_u.unit_id, ("", 0))[1]))


def _consume(item: str) -> None:
    """手上散件夠合成這件成裝，就扣掉散件（等於「我把它合了」）。"""
    need = Counter(db.item_recipes.get(item, ()))
    if need and all(ss.loose[c] >= n for c, n in need.items()):
        for c, n in need.items():
            ss.loose[c] -= n
        ss.consumed[item] += 1


def _refund(item: str) -> None:
    """移除一件有扣過散件的成裝時，把散件還回去（通常是點錯）。"""
    if ss.consumed[item] > 0:
        ss.consumed[item] -= 1
        for c in db.item_recipes.get(item, ()):
            ss.loose[c] += 1


def add_completed(item: str, crafted: bool | None = None) -> None:
    """新增一件成裝（可重複）。

    crafted=True ：用手上散件合的 →（散件夠的話）扣掉散件，例如「⚡ 合了」按鈕。
    crafted=False：直接拿到的成裝（選秀、野怪、海克斯）→ 不動散件。
    None         ：依左欄「加入時扣散件」開關決定（預設關 = 直接拿到）。
    """
    init_state()
    if crafted is None:
        crafted = bool(ss.get("craft_mode", False))
    if crafted:
        _consume(item)
    ss.completed = [*ss.completed, item]


def remove_completed(item: str) -> None:
    """移除一件成裝；若當初有扣散件就退回。"""
    init_state()
    if item in ss.completed:
        lst = list(ss.completed)
        lst.remove(item)
        ss.completed = lst
        _refund(item)


def on_search_item() -> None:
    """搜尋框選到一件就加入，然後清空搜尋框，方便接著選下一件。"""
    if ss.get("search_item"):
        add_completed(ss.search_item)   # 依開關決定要不要扣散件
    ss.search_item = None


def add_augment(aug: str) -> None:
    init_state()
    if aug not in ss.augments and len(ss.augments) < 3:
        ss.augments = [*ss.augments, aug]


def change_loose(comp: str, d: int) -> None:
    init_state()
    ss.loose[comp] = max(0, ss.loose[comp] + d)


def change_unit(uid: str, d: int) -> None:
    init_state()
    ss.units[uid] = min(max(0, ss.units[uid] + d), key_units.get(uid, ("", 9))[1])


def set_lock(comp_id: str | None) -> None:
    ss.lock = comp_id


def reset() -> None:
    ss.loose = Counter()
    ss.completed = []
    ss.consumed = Counter()
    ss.augments = []
    ss.units = Counter()
    ss.lock = None
    ss.stage = ""
    for k in ("level", "gold", "hp", "board"):      # 數字欄位清空、場上戰力回到普通
        ss.pop(k, None)
    ss.ai_text, ss.ai_advice, ss.ai_check, ss.ai_sig = "", None, None, None


def state_sig() -> tuple:
    """目前輸入的局勢；AI 教練用來判斷解說之後局勢有沒有變。"""
    return (tuple(sorted((+ss.loose).items())), tuple(ss.completed), tuple(ss.augments), ss.get("stage"), ss.lock,
            ss.get("level"), ss.get("gold"), ss.get("hp"), ss.get("board"), tuple(sorted((+ss.units).items())))


def aug_label(a: str, en: bool = False) -> str:
    tier = db.augment_tiers.get(a)
    label = f"{db.augment_name_of(a)}" + (f"（{tier}）" if tier else "")
    en_name = AUG_EN.get(a, "")
    return label + (f" · {en_name}" if en and en_name and en_name != db.augment_name_of(a) else "")


# ------------------------------------------------------------------ 圖示（MetaTFT CDN）

CDN = "https://cdn.metatft.com/cdn-cgi/image/width={w},height={w},format=auto/https://cdn.metatft.com/file/metatft/{kind}/{key}.png"
ROLE_SHORT = {"carry": "主C", "secondary_carry": "副C", "tank": "坦", "flex": ""}


@st.cache_data
def augment_icons(_mtime: float) -> dict[str, str]:
    p = ROOT / "data/metatft_lookup_zh_tw.json"
    if not p.exists():
        return {}
    lk = json.loads(p.read_text(encoding="utf-8"))
    return {a["apiName"]: str(a["icon"]).lower() for a in lk.get("augments", []) if a.get("icon")}


_lk = ROOT / "data/metatft_lookup_zh_tw.json"
AUG_ICON = augment_icons(_lk.stat().st_mtime if _lk.exists() else 0)


def item_img(item_id: str, cls: str = "ic", title: str | None = None) -> str:
    t = esc(title or db.name_of(item_id))
    return f"<img class='{cls}' src='{CDN.format(w=48, kind='items', key=item_id.lower())}' title='{t}' alt='{t}'>"


def unit_img(unit_id: str, name: str) -> str:
    return f"<img src='{CDN.format(w=96, kind='champions', key=unit_id.lower())}' title='{esc(name)}' alt='{esc(name)}'>"


def aug_chip(a: str) -> str:
    tier = db.augment_tiers.get(a, "")
    icon = AUG_ICON.get(a)
    img = f"<img class='ic sm' src='{CDN.format(w=40, kind='augments', key=icon)}'>" if icon else ""
    t = f"<span class='tier {tier}'>{tier}</span>" if tier else ""
    return f"<span class='aug'>{img}{esc(db.augment_name_of(a))}{t}</span>"


def updated_time(updated_at) -> datetime | None:
    """metadata.updated_at（ISO 8601）→ 有時區的時間；格式不對回 None。沒寫時區的當成 UTC。"""
    try:
        t = datetime.fromisoformat(str(updated_at))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def html(s: str) -> None:
    st.markdown(s, unsafe_allow_html=True)


def sec(title: str) -> None:
    html(f"<div class='sec'>{title}</div>")


# ------------------------------------------------------------------ 版面

_updated = updated_time(md.get("updated_at"))
if DEMO:
    _when = f"{_updated.astimezone():%Y-%m-%d}" if _updated else "部署當下"
    st.info(f"Demo 展示版：陣容與海克斯資料是 {_when} 的快照，不會每日更新；AI 教練需要 Gemini 金鑰，請在本機執行。",
            icon="🎬")
elif DATA_FILES[src] == "data/daily_meta.json" and _updated:   # Mock 是固定的測試資料，不用提醒
    _age = (datetime.now(timezone.utc) - _updated).total_seconds() / 86400
    if _age > STALE_DAYS:
        st.warning(f"陣容資料是 {int(_age)} 天前（{_updated.astimezone():%m-%d %H:%M}）抓的，版本強度和出裝可能已經過時。"
                   "雙擊專案資料夾的「更新資料.bat」更新，跑完重新整理面板。", icon="⏳")

st.page_link("pages/1_斯米奇九羈絆.py", label="斯米奇 9 羈絆查詢（湊 9 項羈絆解鎖斯米奇）→", icon="🎵")
left, right = st.columns([1.15, 2], gap="medium")

with left:
    head, btn = st.columns([3, 2])
    head.subheader("局內狀態")
    btn.button("🔄 新對局", on_click=reset, type="primary")

    bench = "".join(f"<span class='b'>{item_img(c)}<sup>{n}</sup></span>" for c, n in ss.loose.items() if n > 0)
    bench += "".join(f"<span class='b'>{item_img(i, 'ic lg')}" + (f"<sup>{n}</sup>" if n > 1 else "") + "</span>"
                     for i, n in Counter(ss.completed).items())
    bench += "".join(aug_chip(a) for a in ss.augments)
    html("<div class='card'><div class='muted'>目前持有</div><div class='bench'>"
         + (bench or "<span class='muted'>還沒輸入任何東西，從下面開始點</span>") + "</div></div>")

    n0, n1, n2, n3 = st.columns(4)
    n0.text_input("回合", key="stage", placeholder="4-1")
    n1.number_input("等級", min_value=1, max_value=10, value=None, step=1, key="level")
    n2.number_input("金幣", min_value=0, max_value=999, value=None, step=1, key="gold")
    n3.number_input("血量", min_value=1, max_value=100, value=None, step=1, key="hp")
    st.select_slider("場上戰力", list(BOARD), value="普通", key="board")
    with st.expander("主力英雄張數", expanded=bool(+ss.units)):
        _ids = list(key_units)
        for row in range(0, len(_ids), 2):
            cols = st.columns([4, 1, 4, 1])
            for j, uid in enumerate(_ids[row:row + 2]):
                name, total = key_units[uid]
                n = ss.units[uid]
                cols[j * 2].button(f"{name} {n}/{total}" if n else name, key=f"uadd_{uid}", on_click=change_unit,
                                   args=(uid, 1), type="primary" if n else "secondary", disabled=n >= total)
                cols[j * 2 + 1].button("−", key=f"usub_{uid}", on_click=change_unit, args=(uid, -1), disabled=n == 0)

    sec("散件　點名稱 +1 · 點 − 減 1")
    for row in range(0, len(components), 2):
        cols = st.columns([4, 1, 4, 1])
        for j, comp in enumerate(components[row:row + 2]):
            n = ss.loose[comp]
            cols[j * 2].button(db.name_of(comp) + (f" ×{n}" if n else ""), key=f"add_{comp}",
                               on_click=change_loose, args=(comp, 1), type="primary" if n else "secondary")
            cols[j * 2 + 1].button("−", key=f"sub_{comp}", on_click=change_loose, args=(comp, -1), disabled=n == 0)

    sec("成裝　點一下加入")
    st.toggle("加入時扣散件（我是用手上散件合的）", key="craft_mode",
              help="關：直接拿到的成裝，不動散件。開：當成用散件合成，自動扣掉。右邊「⚡ 合了」按鈕一律會扣。")
    qcols = st.columns(3)
    for i, it in enumerate(quick_items):
        icon = {"emblem": "🏅", "artifact": "💎"}.get(item_kind(it), "")
        qcols[i % 3].button(f"{icon}{db.name_of(it)}", key=f"qi_{it}", on_click=add_completed, args=(it,))
    st.selectbox("找不到的成裝在這裡搜尋（選了就加入，可重複）", completed_options, index=None, key="search_item",
                 placeholder="輸入名稱搜尋…", on_change=on_search_item,
                 format_func=lambda i: db.name_of(i) + {"emblem": " 🏅", "artifact": " 💎"}.get(item_kind(i), ""))
    owned = Counter(ss.completed)
    if owned:
        html("<div class='muted'>已有成裝（點一下移除一件；當初有扣散件的才會退回）</div>")
        ocols = st.columns(3)
        for i, (it, n) in enumerate(owned.items()):
            label = f"✕ {db.name_of(it)}" + (f" ×{n}" if n > 1 else "")
            ocols[i % 3].button(label, key=f"rm_{it}", on_click=remove_completed, args=(it,))

    sec(f"海克斯　{len(ss.augments)}/3 · 括號為 OP.GG 評級")
    if len(ss.augments) < 3:
        acols = st.columns(2)
        for i, a in enumerate(x for x in quick_augs if x not in ss.augments):
            acols[i % 2].button(aug_label(a), key=f"qa_{a}", on_click=add_augment, args=(a,))
    st.multiselect("已選海克斯（可打中文或英文搜尋；點 ✕ 移除）", augment_options, key="augments",
                   max_selections=3, format_func=lambda a: aug_label(a, en=True))

state = PlayerState(loose_components=+ss.loose, completed_items=list(ss.completed), augments=list(ss.augments),
                    stage=(ss.get("stage") or "").strip() or None, level=ss.get("level"), gold=ss.get("gold"),
                    hp=ss.get("hp"), units=+ss.units, board=BOARD.get(ss.get("board")))
# 全部陣容一起算（裝備／海克斯優勢是跟全部陣容的平均比，不隨「前幾大」滑桿變動），再只留候選的
_pool_ids = {c.comp_id for c in pool}
results = [r for r in rank_comps(db, state) if r.comp_id in _pool_ids]


# ------------------------------------------------------------------ 右欄：推薦

def render_board(comp) -> None:
    placed = {tuple(u.pos): u for u in comp.units if u.pos}
    if not placed:
        return
    rows = []
    for r in range(4):
        cells = []
        for c in range(7):
            u = placed.get((r, c))
            cells.append(f"<td class='{u.role}'>{esc(u.name)}</td>" if u else "<td></td>")
        rows.append("<tr>" + "".join(cells) + "</tr>")
    sec("站位")
    html("<table class='board'>" + "".join(rows) + "</table>"
         "<div class='muted'>第 1 列＝最前排 · 紅＝主C　黃＝副C　藍＝主坦</div>")


def hero_card(r, comp) -> str:
    s = r.stats
    chips = [f"<span class='chip gold'>{esc(r.playstyle)}</span>",
             f"<span class='chip'>平均名次 {s['avg_placement']:.2f}</span>",
             f"<span class='chip'>前四 {s['top4_rate']:.0%}</span>",
             f"<span class='chip'>每場 {s['pick_rate']:.2f} 人</span>"]
    if r.stage_note and r.p_reach is None:       # 有填等級金幣時，時機已反映在「到得了」
        chips.append(f"<span class='chip warn'>⏱ {esc(r.stage_note)}（+{r.late_places:.1f} 名）</span>")
    if r.contest_warning:
        chips.append("<span class='chip warn'>高同行：提前半階段（4-1）開始刷</span>")
    three = (("到得了 —" if r.p_reach is None else f"到得了 {r.p_reach:.0%}（一般 {r.p_reach_ref:.0%}）", r.p_reach),
             (f"到位後 {r.strength:.1f} 名", (6 - r.strength) / 3),
             ("撐得到 —" if r.p_survive is None else f"撐得到（估）{r.p_survive:.0%}", r.p_survive))
    bars = "".join(f"<div class='bar'>{esc(k)}<i><u style='width:{100 * max(0, min(1, v or 0)):.0f}%'></u></i></div>"
                   for k, v in three)
    notes = "".join(f"<div class='muted'>· {esc(n)}</div>" for n in (reach_note(r), survive_note(r)) if n)
    fit = f"<div class='muted'>契合　裝備 {r.s_item:.0f} · 海克斯 {r.s_augment:.0f} · 版本 {r.s_meta:.0f}</div>"
    return (f"<div class='card hero'><div class='score'><b>{r.expected_placement:.1f}</b><span>預估名次</span></div>"
            f"<div style='flex:1'><div class='hero-name'>{esc(r.name)}</div><div class='chips'>{''.join(chips)}</div>"
            f"<div class='bars'>{bars}</div>{notes}{fit}</div></div>")


def units_html(r, comp) -> str:
    plans = {p.unit_id: p for p in r.unit_plans}
    order = [u for u in comp.item_units() if u.unit_id in plans]
    order += sorted((u for u in comp.units if u.unit_id not in plans), key=lambda u: (-u.cost, u.name))
    cards = []
    for u in order:
        its = ""
        if u.unit_id in plans:
            for x in plans[u.unit_id].slots:
                if x.status == "done" and x.via_item and x.via_item != x.item_id:
                    its += item_img(x.via_item, "it done", f"{db.name_of(x.via_item)}（代替{x.item_name}）")
                else:
                    tip = {"done": "已有", "slammable": "可以合了", "partial": "差一個散件", "missing": "還缺"}[x.status]
                    its += item_img(x.item_id, f"it {x.status}", f"{x.item_name}：{tip}")
        role = ROLE_SHORT.get(u.role, "")
        cards.append(f"<div class='unit'><div class='pt c{u.cost}'>{unit_img(u.unit_id, u.name)}"
                     + (f"<div class='rl'>{role}</div>" if role else "") + f"</div><div class='nm'>{esc(u.name)}</div>"
                     f"<div class='its'>{its}</div></div>")
    return "<div class='card'><div class='units'>" + "".join(cards) + "</div>" \
        "<div class='muted' style='margin-top:.4rem'>裝備框：綠＝已有　金光＝可以合了　虛線＝差一個散件　灰＝還缺　" \
        "（由左到右＝拿裝優先順序）</div></div>"


def render_result(r) -> None:
    comp = next(c for c in db.comps if c.comp_id == r.comp_id)
    h, b = st.columns([5, 1.3])
    h.markdown(hero_card(r, comp), unsafe_allow_html=True)
    if ss.lock == r.comp_id:
        b.button("📌 已鎖定\n（點我取消）", key=f"unlock_{r.comp_id}", on_click=set_lock, args=(None,))
    else:
        b.button("📌 鎖定這套", key=f"lock_{r.comp_id}", on_click=set_lock, args=(r.comp_id,),
                 help="鎖定後這套一律顯示在第一個分頁")

    sec("陣容與出裝")
    html(units_html(r, comp))

    a, c = st.columns(2)
    with a:
        sec("⚡ 現在可以合")
        if r.slammable_now:
            for k, x in enumerate(r.slammable_now):
                html("<div class='row'>" + "<span class='arrow'>+</span>".join(item_img(c_) for c_ in x["components"])
                     + f"<span class='arrow'>→</span>{item_img(x['item_id'], 'ic lg')}"
                     f"<span>給 <b>{esc(x['unit'])}</b></span></div>")
                st.button(f"✔ 合了 {x['item_name']}", key=f"slam_{r.comp_id}_{k}_{x['item_id']}",
                          on_click=add_completed, args=(x["item_id"], True), type="primary",
                          help="點一下：扣掉這兩個散件並記為已合成")
        else:
            html("<div class='muted'>目前沒有能直接合的推薦裝備</div>")
        if r.bad_slams:
            html("<div class='muted' style='margin-top:.4rem'>⚠️ 這套用不到你手上的："
                 + "".join(item_img(x, "ic sm") for x in r.bad_slams) + "</div>")
    with c:
        sec("🎯 選秀／野怪優先拿")
        if r.missing_order:
            html("<div class='row'>" + "".join(f"{item_img(k)}<span class='cnt'>×{r.missing_components[k]}</span>"
                                               for k in r.missing_order) + "</div>")
        else:
            html("<div class='muted'>沒有缺件 🎉</div>")

    if r.emblem_recs or r.artifact_recs or r.off_plan_specials:
        e, f = st.columns(2)
        with e:
            sec("🏅 徽章")
            for k, x in enumerate(r.emblem_recs):
                need = ("　缺 " + "".join(item_img(c_, "ic sm") for c_ in x["need"])) if x["need"] else ""
                cls = {"owned": "ok", "craftable": "gold"}.get(x["status"], "")
                html(f"<div class='row'>{item_img(x['item_id'])}<span>{esc(x['item_name'])} → <b>{esc(x['unit'])}</b></span>"
                     f"<span class='chip {cls}'>{STATUS_ZH[x['status']]}</span>{need}</div>")
                if x["status"] == "craftable":
                    st.button(f"✔ 合了 {x['item_name']}", key=f"emb_{r.comp_id}_{k}",
                              on_click=add_completed, args=(x["item_id"], True), type="primary")
        with f:
            sec("💎 神器")
            for x in r.artifact_recs:
                cls = "ok" if x["status"] == "owned" else ""
                html(f"<div class='row'>{item_img(x['item_id'])}<span>{esc(x['item_name'])} → <b>{esc(x['unit'])}</b></span>"
                     f"<span class='chip {cls}'>{STATUS_ZH[x['status']]}</span></div>")
            if r.off_plan_specials:
                html("<div class='muted'>持有但這套沒推薦：" + "".join(item_img(x, "ic sm") for x in r.off_plan_specials)
                     + "</div>")

    if r.augment_notes or comp.bis_augments:
        sec("海克斯")
        if comp.bis_augments:
            html("<div class='muted'>這套推薦</div>" + "".join(aug_chip(x) for x in comp.bis_augments))
        for n in r.augment_notes:
            html(f"<div class='muted'>· {esc(n)}</div>")

    if r.level_timings:
        sec("節奏")
        html("<div class='chips'>" + "".join(f"<span class='chip'>{esc(v)} 升 {k.replace('lvl_', '')}</span>"
                                             for k, v in r.level_timings.items()) + "</div>")
    render_board(comp)


API_KEY = None if DEMO else find_api_key(st.secrets)   # Demo 版不開放：訪客不會用掉任何人的額度
COACH_TRIES = 3            # AI 回到一半斷線時整段重來，最多試幾次
COACH_RETRY_WAIT = 1.0     # 重試前等幾秒


@st.cache_data
def coach_vocab(_mtime: float) -> frozenset[str]:
    """幻覺檢查用的詞庫：圖鑑裡所有英雄、羈絆、裝備、海克斯的中文名。"""
    if not _lk.exists():
        return frozenset()
    return frozenset(game_vocab(json.loads(_lk.read_text(encoding="utf-8"))))


def advice_html(a: dict, typing: bool = False) -> str:
    """結構化建議 → 卡片。串流途中欄位可能還不完整，有什麼顯示什麼。"""
    parts = []
    if a["pick"]:
        parts.append(f"<div class='hero-name' style='font-size:1.05rem'>👉 {esc(a['pick'])}</div>")
    if a["why"]:
        parts.append(f"<div>{esc(a['why'])}</div>")
    if a["actions"]:
        parts.append("<ul style='margin:.35rem 0 .2rem 1.1rem;padding:0'>"
                     + "".join(f"<li>{esc(x)}</li>" for x in a["actions"]) + "</ul>")
    if a["augment"]:
        parts.append(f"<div>🔮 海克斯：{esc(a['augment'])}</div>")
    if a["tempo"]:
        parts.append(f"<div>⏱ 節奏：{esc(a['tempo'])}</div>")
    body = "".join(parts) or "<span class='muted'>🧠 AI 教練思考中…通常幾秒，忙線時可能要半分鐘</span>"
    return "<div class='card' style='border-color:#c8aa6e66'>" + body + ("<span class='muted'> ▍</span>" if typing else "") \
        + "</div>"


def grounding_html(chk: dict, structured: bool) -> str:
    """幻覺檢查結果：AI 選的陣容在不在清單、提到的名稱有沒有出現在送出的資料裡。"""
    warns = []
    if structured and not chk["pick_ok"]:
        warns.append("AI 選的陣容不在推薦清單裡")
    if chk["ungrounded"]:
        warns.append("提到了推薦資料裡沒有的：" + "、".join(esc(x) for x in chk["ungrounded"]))
    if warns:
        return ("<div class='muted' style='color:#ff8f8f'>⚠️ " + "；".join(warns)
                + "（可能是 AI 幻覺，以面板上的資料為準）</div>")
    n = len(chk["mentions"])
    return f"<div class='muted' style='color:#8fe0b0'>✅ 已核對：提到的 {n} 個英雄／裝備／海克斯都在推薦資料裡</div>"


def run_coach(ordered) -> None:
    """按鈕才呼叫（省 AI Studio 免費額度）。結構化 JSON 串流進來，邊收邊排版；收完做幻覺檢查並寫紀錄。"""
    ctx = to_llm_context(db, state, ordered)
    coach = GeminiCoach(API_KEY)
    box = st.empty()
    box.markdown(advice_html(normalize_advice(None), typing=True), unsafe_allow_html=True)
    rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "stage": state.stage,
           "top_comp": ordered[0].name if ordered else ""}
    buf, chunks, first, t0 = "", 0, None, time.monotonic()
    for attempt in range(COACH_TRIES):
        buf, chunks, err = "", 0, None
        try:
            for piece in coach.explain_stream(ctx):
                first = first if first is not None else round(time.monotonic() - t0, 2)
                buf += piece
                chunks += 1
                box.markdown(advice_html(normalize_advice(parse_partial_json(buf)), typing=True),
                             unsafe_allow_html=True)
            break
        except CoachInterrupted as e:      # 回到一半斷線：半截內容不能用，清掉重來
            err = e
            rec["retries"] = attempt + 1
            box.markdown(advice_html(normalize_advice(None), typing=True), unsafe_allow_html=True)
            time.sleep(COACH_RETRY_WAIT)
        except CoachError as e:
            err = e
            break
    if err is not None:
        box.empty()
        ss.ai_text, ss.ai_advice, ss.ai_check, ss.ai_sig = f"⚠️ {err}", None, None, None
        log_run({**rec, "model": coach.model, "error": str(err)})
        return
    box.empty()
    try:                                   # 完整收完應該是合法 JSON；不是的話盡量救，再不行就顯示原文
        d, parsed = json.loads(buf), True
    except ValueError:
        d, parsed = parse_partial_json(buf), False
    parsed = parsed and isinstance(d, dict)
    advice = normalize_advice(d) if isinstance(d, dict) else None
    chk = check_grounding(advice or {"why": buf}, ctx, coach_vocab(_lk.stat().st_mtime if _lk.exists() else 0))
    ss.ai_advice, ss.ai_text, ss.ai_check, ss.ai_sig = advice, ("" if advice else buf), chk, state_sig()
    ss.ai_model, ss.ai_schema = coach.model, coach.schema_used   # 預設別名失效時會自動換模型，顯示實際用的
    log_run({**rec, "model": coach.model, "schema": coach.schema_used, "parsed": parsed,
             "pick": (advice or {}).get("pick", ""), "pick_ok": chk["pick_ok"], "pick_rank": chk["pick_rank"],
             "mentions": len(chk["mentions"]), "ungrounded": chk["ungrounded"], "chunks": chunks,
             "first_token_s": first, "total_s": round(time.monotonic() - t0, 2)})


def render_coach(ordered) -> None:
    c2 = st.container()
    if DEMO:
        c2.caption("🧠 AI 教練：Demo 版未開放。下載專案、設定自己的 Gemini 金鑰後，在本機面板就能使用。")
        return
    if not API_KEY:
        c2.caption("🧠 AI 教練：還沒設定 Gemini 金鑰（GEMINI_API_KEY）。到 aistudio.google.com/apikey 免費申請，"
                   "雙擊專案資料夾的「設定AI金鑰.bat」貼上，再重開面板即可。")
        return
    # 不用 on_click：callback 裡畫不了串流中的內容；在主程式裡呼叫才能邊收邊顯示
    if c2.button("🧠 AI 教練解說（Gemini）", key="ask_ai", type="primary"):
        with c2:
            run_coach(ordered)
    if ss.ai_advice or ss.ai_text:
        if ss.ai_sig is not None and ss.ai_sig != state_sig():
            st.caption("（局勢已經變了，按上面的按鈕更新解說）")
        if ss.ai_advice:
            html(advice_html(ss.ai_advice))
        else:   # 錯誤訊息，或 AI 沒照 JSON 格式回覆時的原文
            html("<div class='card' style='border-color:#c8aa6e66'>" + esc(ss.ai_text).replace("\n", "<br>") + "</div>")
        if ss.ai_check:
            html(grounding_html(ss.ai_check, structured=bool(ss.ai_advice)))
        if ss.ai_sig is not None:
            fmt = "結構化 JSON" if ss.get("ai_schema", True) else "JSON（模型不收 schema，改用提示詞要求格式）"
            st.caption(f"模型：{ss.get('ai_model', '')}（Google AI Studio）· {fmt} · 串流")
    else:
        st.caption(f"模型：{GeminiCoach(API_KEY).model}（可用環境變數 GEMINI_MODEL 更換）")


with right:
    if not results:
        st.info("陣容庫是空的")
    else:
        rank = {r.comp_id: i + 1 for i, r in enumerate(results)}
        locked = [r for r in results if r.comp_id == ss.lock]
        ordered = locked + [r for r in results if r.comp_id != ss.lock]
        render_coach(ordered)
        shown = ordered[:3]
        labels = [("📌 " if r.comp_id == ss.lock else "") + f"#{rank[r.comp_id]} {r.name}" for r in shown]
        for tab, r in zip(st.tabs(labels), shown):
            with tab:
                render_result(r)
        with st.expander("其他陣容排名（點 📌 鎖定）"):
            for r in results:
                if r in shown:
                    continue
                c1, c2 = st.columns([6, 1])
                c1.markdown(f"<div class='row'><span class='chip gold'>#{rank[r.comp_id]}</span><b>{esc(r.name)}</b>"
                            f"<span class='muted'>預估 {r.expected_placement:.1f} 名 · 裝備 {r.s_item:.0f} · "
                            f"{esc(r.playstyle)}</span></div>",
                            unsafe_allow_html=True)
                c2.button("📌", key=f"lock2_{r.comp_id}", on_click=set_lock, args=(r.comp_id,))
