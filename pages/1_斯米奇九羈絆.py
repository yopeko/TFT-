"""斯米奇 9 羈絆查詢：湊滿 9 項非唯一羈絆解鎖斯米奇。

輸入場上／備戰席棋子（可貼遊戲隊伍規劃器的陣容碼）、紋章、合作名單、已解鎖英雄，
右邊列出「最省事」的補牌方案。資料來自 MetaTFT 圖鑑（data/metatft_lookup_zh_tw.json）。
"""
from __future__ import annotations

import json
from collections import Counter
from html import escape as esc
from pathlib import Path

import streamlit as st
from streamlit.errors import StreamlitAPIException

from core.demo import is_demo
from core.smeech import (KDA, TARGET, Roster, Team, active_traits, count_traits, decode_team_code,
                         encode_team_code, near_traits, solve)

ROOT = Path(__file__).resolve().parents[1]
LOOKUP = ROOT / "data/metatft_lookup_zh_tw.json"
STATE_FILE = ROOT / "data/smeech_state.json"      # 重新整理或重開面板後還記得上次的局（.gitignore 排除）
SAVE = not is_demo()   # Demo 版是多人共用的伺服器：不讀寫存檔，各訪客的局只留在自己的分頁
CDN = "https://cdn.metatft.com/cdn-cgi/image/width={w},height={w},format=auto/https://cdn.metatft.com/file/metatft/{kind}/{key}.png"
PER_PAGE = 5
KEYS = ("sm_board", "sm_bench", "sm_stars", "sm_locked", "sm_emblems", "sm_collab", "sm_collab_skip",
        "sm_unlocked", "sm_level", "sm_extra", "sm_lang")

st.set_page_config(page_title="斯米奇 9 羈絆", page_icon="🎵", layout="wide", initial_sidebar_state="collapsed")
st.markdown("""<style>
.block-container {padding-top: 1rem; padding-bottom: 1rem; max-width: 1500px;}
div[data-testid="stButton"] button {width: 100%; padding: .18rem .3rem; border-radius: 8px; min-height: 2rem;}
div[data-testid="stButton"] button[kind="primary"], button[data-testid="baseButton-primary"] {color: #15110a !important; font-weight: 700;}
div[data-testid="stButton"] button[kind="secondary"] {background: #1c2331; border-color: #2c3447;}
.sec {font-size: .78rem; font-weight: 700; letter-spacing: .12em; color: #c8aa6e; margin: .8rem 0 .35rem;
      border-bottom: 1px solid #2a3142; padding-bottom: .2rem;}
.muted {color: #8b93a7; font-size: .82rem;}
.card {background: #171d29; border: 1px solid #2a3142; border-radius: 12px; padding: .7rem .9rem; margin-bottom: .5rem;}
.card.ok {border-color: #c8aa6e88;}
.units {display: flex; flex-wrap: wrap; gap: .45rem;}
.unit {width: 64px; text-align: center; font-size: .72rem;}
.unit .pt {position: relative; width: 54px; height: 54px; margin: 0 auto; border-radius: 10px; border: 2px solid #8f9aa8;
           overflow: hidden; background: #0d1117;}
.unit .pt img {width: 100%; height: 100%; object-fit: cover;}
.unit .tag {position: absolute; left: 0; right: 0; top: 0; font-size: .6rem; line-height: 1.3; font-weight: 700;}
.tag.keep {background: #4caf7acc; color: #06140c;} .tag.bench {background: #2f7fd8cc; color: #fff;}
.tag.buy {background: #c8aa6ee6; color: #15110a;}
.unit .st {position: absolute; right: 2px; bottom: 1px; font-size: .62rem; color: #f0d79a; text-shadow: 0 0 2px #000;}
.unit .lk {position: absolute; left: 2px; bottom: 1px; font-size: .62rem;}
.unit .nm {margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;}
.c1 {border-color: #8f9aa8 !important;} .c2 {border-color: #22a35a !important;} .c3 {border-color: #2f7fd8 !important;}
.c4 {border-color: #b44fd6 !important;} .c5 {border-color: #e8b23a !important;}
.chips {display: flex; flex-wrap: wrap; gap: .3rem; margin: .35rem 0;}
.chip {background: #222a3a; border: 1px solid #2f3850; border-radius: 999px; padding: .05rem .55rem; font-size: .78rem;}
.chip.on {border-color: #c8aa6e; color: #f0d79a;} .chip.near {border-style: dashed; color: #8b93a7;}
.big {font-size: 1.9rem; font-weight: 800; color: #f0d79a; line-height: 1;} .big small {font-size: .9rem; color: #8b93a7;}
.hdr {display: flex; justify-content: space-between; align-items: flex-start; gap: .6rem;}
.meter {display: flex; gap: 3px; margin: .35rem 0 .2rem;} .meter i {flex: 1; height: 5px; border-radius: 3px; background: #2a3142;}
.meter i.f {background: linear-gradient(90deg, #8a6d3b, #f0d79a);}
</style>""", unsafe_allow_html=True)


@st.cache_resource
def load_roster(_mtime: float) -> Roster:
    return Roster.load(LOOKUP)


if not LOOKUP.exists():
    st.error("找不到 data/metatft_lookup_zh_tw.json，請先跑 python -m etl.metatft_lookup")
    st.stop()
R = load_roster(LOOKUP.stat().st_mtime)
ss = st.session_state


# ------------------------------------------------------------------ 狀態

def defaults() -> dict:
    return {"sm_board": [], "sm_bench": [], "sm_stars": {}, "sm_locked": [], "sm_emblems": {}, "sm_collab": [],
            "sm_collab_skip": False, "sm_unlocked": [], "sm_level": 9, "sm_extra": 0, "sm_lang": "繁中"}


def init_state() -> None:
    """每個 callback 先呼叫：伺服器重啟後在舊分頁點按鈕，callback 會比主程式先跑。"""
    if "sm_loaded" not in ss:
        saved = {}
        if SAVE and STATE_FILE.exists():
            try:
                saved = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                saved = {}
        for k, v in defaults().items():
            val = saved.get(k, v)
            if k in ("sm_board", "sm_bench", "sm_locked", "sm_collab", "sm_unlocked"):
                val = [u for u in val if u in R.champs]
            ss.setdefault(k, val)
        ss.sm_loaded = True
    ss.setdefault("sm_page", 0)
    ss.setdefault("sm_msg", "")


def save_state() -> None:
    if not SAVE:
        return
    try:
        STATE_FILE.write_text(json.dumps({k: ss[k] for k in KEYS if k in ss}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


init_state()


def slots() -> int:
    return int(ss.sm_level) + int(ss.sm_extra)


def nm(uid: str) -> str:
    c = R.champs[uid]
    return c.en_name if ss.get("sm_lang") == "English" else c.name


def tn(tid: str) -> str:
    t = R.traits[tid]
    return t.en_name if ss.get("sm_lang") == "English" else t.name


def changed() -> None:
    ss.sm_page = 0


def add_unit(uid: str, where: str | None = None) -> None:
    init_state()
    where = where or ss.get("sm_target", "場上")
    if uid in ss.sm_board or uid in ss.sm_bench:
        ss.sm_msg = f"{nm(uid)} 已經在{'場上' if uid in ss.sm_board else '備戰席'}了"
        return
    if where == "場上":
        if len(ss.sm_board) >= max(slots(), 10):
            ss.sm_msg = "場上已滿，先移除或移到備戰席"
            return
        ss.sm_board = [*ss.sm_board, uid]
    else:
        if len(ss.sm_bench) >= 9:
            ss.sm_msg = "備戰席已滿（9 格）"
            return
        ss.sm_bench = [*ss.sm_bench, uid]
    ss.sm_msg = ""
    changed()


def remove_unit(uid: str) -> None:
    init_state()
    ss.sm_board = [u for u in ss.sm_board if u != uid]
    ss.sm_bench = [u for u in ss.sm_bench if u != uid]
    ss.sm_locked = [u for u in ss.sm_locked if u != uid]
    ss.sm_stars = {k: v for k, v in ss.sm_stars.items() if k != uid}
    changed()


def to_bench(uid: str) -> None:
    init_state()
    if len(ss.sm_bench) >= 9:
        ss.sm_msg = "備戰席已滿（9 格）"
        return
    ss.sm_board = [u for u in ss.sm_board if u != uid]
    ss.sm_locked = [u for u in ss.sm_locked if u != uid]
    ss.sm_bench = [*ss.sm_bench, uid]
    changed()


def to_board(uid: str) -> None:
    init_state()
    ss.sm_bench = [u for u in ss.sm_bench if u != uid]
    ss.sm_board = [*ss.sm_board, uid]
    changed()


def toggle_lock(uid: str) -> None:
    init_state()
    ss.sm_locked = [u for u in ss.sm_locked if u != uid] if uid in ss.sm_locked else [*ss.sm_locked, uid]
    changed()


def cycle_star(uid: str) -> None:
    init_state()
    s = dict(ss.sm_stars)
    s[uid] = s.get(uid, 1) % 3 + 1
    ss.sm_stars = s
    changed()


def change_emblem(tid: str, d: int) -> None:
    init_state()
    e = dict(ss.sm_emblems)
    e[tid] = max(0, e.get(tid, 0) + d)
    ss.sm_emblems = {k: v for k, v in e.items() if v}
    changed()


def clear(what: str) -> None:
    init_state()
    if what == "board":
        ss.sm_board, ss.sm_locked = [], []
    elif what == "bench":
        ss.sm_bench = []
    elif what == "emblems":
        ss.sm_emblems = {}
    changed()


def new_game() -> None:
    for k, v in defaults().items():
        if k != "sm_lang":                           # 語言設定保留，其餘（含解鎖、合作）每局重來
            ss[k] = v
    ss.sm_code = ""
    ss.sm_msg = ""
    changed()


def import_code() -> None:
    init_state()
    try:
        units = decode_team_code(R, ss.get("sm_code", ""))
    except ValueError as e:
        ss.sm_msg = f"⚠️ {e}"
        return
    if not units:
        ss.sm_msg = "⚠️ 陣容碼裡沒有認得的 Set 19 英雄"
        return
    ss.sm_board = units[:10]
    ss.sm_bench = [u for u in ss.sm_bench if u not in units]
    ss.sm_locked = []
    ss.sm_msg = f"已匯入 {len(units)} 位棋子到場上"
    ss.sm_code = ""
    changed()


def apply_plan(units: tuple[str, ...]) -> None:
    init_state()
    ss.sm_bench = [u for u in ss.sm_bench if u not in units]
    ss.sm_board = list(units)
    ss.sm_locked = [u for u in ss.sm_locked if u in units]
    ss.sm_msg = "已套用方案：場上換成這組棋子（原本場上不在方案裡的已拿掉）"
    changed()


def bought(uid: str) -> None:
    """方案裡「買」的棋子買到了 → 放進備戰席。"""
    add_unit(uid, "備戰席")


def set_page(p: int) -> None:
    ss.sm_page = p


# ------------------------------------------------------------------ HTML 小工具

def html(s: str) -> None:
    st.markdown(s, unsafe_allow_html=True)


def sec(t: str) -> None:
    html(f"<div class='sec'>{t}</div>")


def unit_card(uid: str, tag: str = "", tag_cls: str = "", star: int = 1, lock: bool = False) -> str:
    c = R.champs[uid]
    img = f"<img src='{CDN.format(w=96, kind='champions', key=uid.lower())}' alt='{esc(nm(uid))}'>"
    extra = (f"<div class='tag {tag_cls}'>{tag}</div>" if tag else "") + \
            (f"<div class='st'>{'★' * star}</div>" if KDA in c.traits else "") + \
            ("<div class='lk'>🔒</div>" if lock else "")
    tip = esc(f"{nm(uid)}（{c.cost} 費）：{'・'.join(c.all_traits)}")
    return f"<div class='unit' title='{tip}'><div class='pt c{c.cost}'>{img}{extra}</div><div class='nm'>{esc(nm(uid))}</div></div>"


def trait_chips(cnt: Counter, show_near: bool = True) -> str:
    act = sorted(active_traits(R, cnt), key=lambda t: (-cnt[t], tn(t)))
    out = [f"<span class='chip on'>{esc(tn(t))} {cnt[t]}</span>" for t in act]
    if show_near:
        out += [f"<span class='chip near'>{esc(tn(t))} 差 {d}</span>" for t, d in near_traits(R, cnt)]
    return "<div class='chips'>" + "".join(out) + "</div>"


def meter(n: int) -> str:
    return "<div class='meter'>" + "".join(f"<i class='{'f' if i < n else ''}'></i>" for i in range(TARGET)) + "</div>"


# ------------------------------------------------------------------ 版面

top_l, top_r = st.columns([3, 1.2])
with top_l:
    st.subheader("🎵 斯米奇 9 羈絆查詢")
    html(f"<div class='muted'>{esc(R.set_name)} · 斯米奇解鎖條件：啟動 9 項以上非唯一特性。"
         "填好場上與備戰席，右邊列出最省事的補牌方案。</div>")
    try:
        st.page_link("app.py", label="← 回到裝備／陣容推薦面板", icon="♟️")
    except StreamlitAPIException:     # 單獨執行這一頁（測試）時沒有主頁可連
        pass
with top_r:
    b1, b2 = st.columns(2)
    b1.button("↺ 開新局", on_click=new_game, type="primary", key="sm_new")
    b2.radio("名稱", ["繁中", "English"], key="sm_lang", horizontal=True, label_visibility="collapsed")

if ss.sm_msg:
    st.info(ss.sm_msg)

left, right = st.columns([1.15, 2], gap="medium")

# ---------------------------------------------------------------- 左欄：輸入
with left:
    # 合作
    sec("合作名單　本局有「合作」特性的英雄")
    unlocked_now = set(ss.sm_unlocked)
    collab_opts = [c.id for c in R.sorted_champs() if not c.needs_unlock]
    st.multiselect("合作英雄（照遊戲內合作名單選 3～6 位）", collab_opts, key="sm_collab", max_selections=6,
                   format_func=nm, on_change=changed, disabled=ss.sm_collab_skip,
                   placeholder="點選或打字搜尋…")
    st.checkbox("略過合作（不計合作羈絆）", key="sm_collab_skip", on_change=changed)
    if not ss.sm_collab_skip and 0 < len(ss.sm_collab) < 3:
        html("<div class='muted'>至少選 3 位，合作羈絆才有機會啟動。</div>")

    # 陣容碼
    sec("貼上陣容碼")
    c1, c2 = st.columns([4, 1])
    c1.text_input("遊戲「隊伍規劃器」按「複製」後貼在這裡（Enter 匯入）", key="sm_code", on_change=import_code,
                  placeholder="02…TFTSet19", label_visibility="collapsed")
    c2.button("匯入", on_click=import_code, key="sm_import")
    html("<div class='muted'>遊戲內隊伍規劃器按「複製」→ 貼上 → Enter。匯入會取代目前場上棋子。</div>")

    # 場上
    sec(f"場上棋子　{len(ss.sm_board)}/{slots()}")
    if ss.sm_board:
        html("<div class='units'>" + "".join(unit_card(u, star=ss.sm_stars.get(u, 1), lock=u in ss.sm_locked)
                                             for u in ss.sm_board) + "</div>")
        for u in ss.sm_board:
            cols = st.columns([2.2, 1, 1, 1, 1])
            cols[0].markdown(f"<div class='muted' style='padding-top:.35rem'>{esc(nm(u))}</div>", unsafe_allow_html=True)
            cols[1].button("🔓" if u not in ss.sm_locked else "🔒", key=f"sm_lock_{u}", on_click=toggle_lock, args=(u,),
                           help="鎖定：推薦方案一定保留這隻（改陣不換下）")
            if KDA in R.champs[u].traits:
                cols[2].button(f"{ss.sm_stars.get(u, 1)}★", key=f"sm_star_{u}", on_click=cycle_star, args=(u,),
                               help="K/DA 依總星等計算，點一下切換 1→2→3 星")
            cols[3].button("↓", key=f"sm_tobench_{u}", on_click=to_bench, args=(u,), help="移到備戰席")
            cols[4].button("✕", key=f"sm_rm_{u}", on_click=remove_unit, args=(u,), help="移除")
        st.button("清空場上", key="sm_clear_board", on_click=clear, args=("board",))
    else:
        html("<div class='muted'>在下方角色池點選你場上的棋子，或貼上陣容碼匯入。</div>")

    # 備戰席
    sec(f"備戰席　{len(ss.sm_bench)}/9　<span class='muted'>略低於場上、優先於商店</span>")
    if ss.sm_bench:
        html("<div class='units'>" + "".join(unit_card(u) for u in ss.sm_bench) + "</div>")
        for u in ss.sm_bench:
            cols = st.columns([3.2, 1, 1])
            cols[0].markdown(f"<div class='muted' style='padding-top:.35rem'>{esc(nm(u))}</div>", unsafe_allow_html=True)
            cols[1].button("↑", key=f"sm_toboard_{u}", on_click=to_board, args=(u,), help="移到場上")
            cols[2].button("✕", key=f"sm_rmb_{u}", on_click=remove_unit, args=(u,), help="移除")
        st.button("清空備戰席", key="sm_clear_bench", on_click=clear, args=("bench",))
    else:
        html("<div class='muted'>把下面「點擊加入」切到備戰席，再點角色加入。</div>")

    # 人口
    sec("人口")
    p1, p2 = st.columns(2)
    p1.number_input("等級（場上人口）", 1, 10, key="sm_level", on_change=changed)
    p2.number_input("額外人口（旗手冠冕等）", 0, 3, key="sm_extra", on_change=changed)

    # 紋章
    n_emb = sum(ss.sm_emblems.values())
    sec(f"已有紋章　{n_emb} 枚")
    html("<div class='muted'>每枚讓對應羈絆 +1（K/DA 每枚 +1 星）；不檢查能否裝備。點名稱 +1、點 − 減 1。</div>")
    emb_traits = [t for t in R.traits.values() if t.emblem]
    for title, group in (("可合成", [t for t in emb_traits if t.craftable]),
                         ("不可合成", [t for t in emb_traits if not t.craftable])):
        if not group:
            continue
        html(f"<div class='muted' style='margin-top:.3rem'><b>{title}</b></div>")
        group = sorted(group, key=lambda t: t.name)
        for i in range(0, len(group), 2):
            cols = st.columns([4, 1, 4, 1])
            for j, t in enumerate(group[i:i + 2]):
                n = ss.sm_emblems.get(t.id, 0)
                cols[j * 2].button(tn(t.id) + (f" ×{n}" if n else ""), key=f"sm_emb_{t.id}",
                                   on_click=change_emblem, args=(t.id, 1), type="primary" if n else "secondary")
                cols[j * 2 + 1].button("−", key=f"sm_embm_{t.id}", on_click=change_emblem, args=(t.id, -1),
                                       disabled=n == 0)
    if n_emb:
        st.button("清除所有紋章", key="sm_clear_emb", on_click=clear, args=("emblems",))

    # 已解鎖
    locked_champs = [c.id for c in R.sorted_champs() if c.needs_unlock]
    sec(f"已解鎖角色　{len(ss.sm_unlocked)} 位")
    st.multiselect("需解鎖的角色預設不會被推薦；已在遊戲中解鎖的請選起來", locked_champs, key="sm_unlocked",
                   format_func=lambda u: f"{nm(u)}（{R.champs[u].cost}費）", on_change=changed,
                   placeholder="選擇已解鎖的角色…")
    with st.expander("各角色解鎖條件"):
        for u in locked_champs:
            html(f"<div class='muted'><b>{esc(nm(u))}</b>（{R.champs[u].cost} 費）：{esc(R.champs[u].unlock_text)}</div>")

# ---------------------------------------------------------------- 計算
team = Team(tuple(ss.sm_board), dict(ss.sm_stars), Counter(ss.sm_emblems),
            frozenset() if ss.sm_collab_skip else frozenset(ss.sm_collab))
board_cnt = count_traits(R, team)
collab = () if ss.sm_collab_skip else tuple(ss.sm_collab)


@st.cache_data(show_spinner="計算推薦陣容中…", max_entries=64)
def cached_solve(_mtime: float, board: tuple, bench: tuple, locked: tuple, n_slots: int, stars: tuple,
                 emblems: tuple, collab_units: tuple, unlocked: tuple):
    return solve(R, board=board, bench=bench, locked=locked, slots=n_slots, stars=dict(stars),
                 emblems=Counter(dict(emblems)), collab=collab_units, unlocked=unlocked)


plans = cached_solve(LOOKUP.stat().st_mtime, tuple(ss.sm_board), tuple(ss.sm_bench), tuple(ss.sm_locked), slots(),
                     tuple(sorted(ss.sm_stars.items())), tuple(sorted(ss.sm_emblems.items())), collab,
                     tuple(sorted(ss.sm_unlocked)))

# ---------------------------------------------------------------- 左欄：角色池（放最後，用到 board_cnt）
with left:
    sec("角色池")
    st.radio("點擊加入：", ["場上", "備戰席"], key="sm_target", horizontal=True)
    f1, f2 = st.columns(2)
    q = f1.text_input("搜尋角色或羈絆", key="sm_q", placeholder="搜尋角色或羈絆").strip().lower()
    trait_opts = sorted(R.traits, key=lambda t: (not (board_cnt.get(t, 0) > 0), -board_cnt.get(t, 0), tn(t)))

    def trait_label(t: str | None) -> str:
        if t is None:
            return "全部羈絆"
        n = board_cnt.get(t, 0)
        mark = "★ " if n and t in active_traits(R, board_cnt) else ("◆ " if n else "")
        return f"{mark}{tn(t)}" + (f" ({n})" if n else "")

    tf = f2.selectbox("羈絆", [None, *trait_opts], key="sm_tf", format_func=trait_label, label_visibility="collapsed")
    cost_f = st.radio("費用", ["全部", "1 費", "2 費", "3 費", "4 費", "5 費"], key="sm_cost", horizontal=True,
                      label_visibility="collapsed")
    shown = []
    for c in R.sorted_champs():
        if cost_f != "全部" and c.cost != int(cost_f[0]):
            continue
        if tf and tf not in c.traits:
            continue
        if q and q not in c.name.lower() and q not in c.en_name.lower() and \
                not any(q in x.lower() for x in c.all_traits):
            continue
        shown.append(c)
    html(f"<div class='muted'>{len(shown)} 位角色 · 🔒＝需解鎖 · ✓＝已在場上／備戰席</div>")
    for cost in range(1, 6):
        group = [c for c in shown if c.cost == cost]
        if not group:
            continue
        html(f"<div class='muted' style='margin-top:.3rem'><b>{cost} 費</b> · {len(group)}</div>")
        for i in range(0, len(group), 3):
            cols = st.columns(3)
            for j, c in enumerate(group[i:i + 3]):
                here = c.id in ss.sm_board or c.id in ss.sm_bench
                lock = c.needs_unlock and c.id not in unlocked_now
                label = ("✓ " if here else "") + nm(c.id) + (" 🔒" if lock else "")
                cols[j].button(label, key=f"sm_pool_{c.id}", on_click=add_unit, args=(c.id,),
                               help="・".join(c.all_traits) + (f"\n需解鎖：{c.unlock_text}" if c.needs_unlock else ""),
                               type="primary" if here else "secondary")

# ---------------------------------------------------------------- 右欄：結果
with right:
    act_now = active_traits(R, board_cnt)
    html(f"<div class='card'><div class='hdr'><div><b>目前場上啟動</b>{meter(len(act_now))}</div>"
         f"<div class='big'>{len(act_now)}<small>/{TARGET}</small></div></div>{trait_chips(board_cnt)}</div>")
    if not ss.sm_collab_skip and not ss.sm_collab:
        html("<div class='muted'>尚未設定本局合作，目前不計合作羈絆（左上設定或勾「略過合作」）。</div>")
    if ss.sm_board:
        st.code(encode_team_code(R, ss.sm_board), language=None)
        html("<div class='muted' style='margin-top:-.6rem'>↑ 目前場上的陣容碼，右上角可複製後貼回遊戲隊伍規劃器</div>")

    st.markdown("#### " + ("本局開局推薦" if not ss.sm_board and not ss.sm_bench else "推薦陣容"))
    if not plans:
        st.warning("找不到方案：人口太少或候選角色不足。試著提高等級／額外人口，或解鎖更多角色。")
    else:
        reached = [p for p in plans if p.n_active >= TARGET]
        if not reached:
            st.warning(f"以目前人口 {slots()} 格湊不到 {TARGET} 項，下面列出最接近的方案（可加紋章或額外人口）。")
        pages = (len(plans) + PER_PAGE - 1) // PER_PAGE
        page = min(ss.sm_page, pages - 1)
        for k, p in enumerate(plans[page * PER_PAGE:(page + 1) * PER_PAGE]):
            idx = page * PER_PAGE + k + 1
            tag = {u: ("場上", "keep") for u in p.keep}
            tag.update({u: ("備戰", "bench") for u in p.from_bench})
            tag.update({u: ("買", "buy") for u in p.buy})
            cards = "".join(unit_card(u, *tag[u], star=ss.sm_stars.get(u, 1), lock=u in ss.sm_locked) for u in p.units)
            ok = p.n_active >= TARGET
            html(f"<div class='card {'ok' if ok else ''}'><div class='hdr'><div><b>方案 {idx}</b>　"
                 f"<span class='muted'>場上留 {len(p.keep)}、備戰上 {len(p.from_bench)}、商店買 {len(p.buy)}</span><br>"
                 f"<span class='muted'>省事度成本 {p.effort:g}（買牌共 {p.gold} 金）· {len(p.units)} 人口</span></div>"
                 f"<div style='text-align:right'><div class='big'>{min(p.n_active, 99)}<small>/{TARGET}</small></div>"
                 f"<div class='muted'>{'已達解鎖門檻' if ok else '未達門檻'}</div></div></div>{meter(p.n_active)}"
                 f"<div class='units'>{cards}</div>{trait_chips(Counter(p.counts))}</div>")
            a, b = st.columns([1, 2])
            a.button("套用此方案", key=f"sm_apply_{idx}", on_click=apply_plan, args=(p.units,), type="primary",
                     help="把場上換成這組棋子")
            with b.expander("陣容碼／買到了"):
                st.code(encode_team_code(R, p.units), language=None)
                if p.buy:
                    html("<div class='muted'>買到後點名字，會先放進備戰席</div>")
                    for u in p.buy:
                        st.button(f"買到 {nm(u)}", key=f"sm_buy_{idx}_{u}", on_click=bought, args=(u,),
                                         disabled=u in ss.sm_bench)
        if pages > 1:
            nav = st.columns([1, 3, 1])
            nav[0].button("上一頁", key="sm_prev", on_click=set_page, args=(page - 1,), disabled=page == 0)
            nav[1].markdown(f"<div class='muted' style='text-align:center;padding-top:.4rem'>第 {page + 1} / {pages} 頁"
                            f"（共 {len(plans)} 套）</div>", unsafe_allow_html=True)
            nav[2].button("下一頁", key="sm_next", on_click=set_page, args=(page + 1,), disabled=page >= pages - 1)

    with st.expander("說明：省事度成本怎麼算"):
        html("<div class='muted'>場上已有的棋子 0、備戰席拿上來 0.5、商店買 1（4 費 +0.5、5 費 +1，比較難找）。"
             "先比能不能湊到 9 項，再比省事度、買牌金額。只算「非唯一」羈絆；海灘流行樂 3 名起算；"
             "K/DA 依星等加總；合作羈絆只有設定合作名單後才計算。需解鎖的角色要先在左欄選為已解鎖才會被推薦。</div>")

save_state()
