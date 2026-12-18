"""把簡報頁、AI 語音旁白、面板自動操作錄影合成一支三分鐘內的 Demo 影片。

用法（在專案根目錄，面板要先開著：啟動面板.bat）：
    video\\.venv\\Scripts\\python.exe video\\make_video.py            # 全部重做
    video\\.venv\\Scripts\\python.exe video\\make_video.py tts        # 只重做語音（改了 narration.py 之後）
    video\\.venv\\Scripts\\python.exe video\\make_video.py stills     # 只重做簡報畫面
    video\\.venv\\Scripts\\python.exe video\\make_video.py demo       # 只重錄面板操作（會呼叫一次 Gemini）
    video\\.venv\\Scripts\\python.exe video\\make_video.py compose    # 只重新合成

步驟：
  tts      用 edge-tts（微軟的語音合成服務，需要網路）把 narration.py 每一句念成語音
  stills   用無頭瀏覽器把 video/deck 的簡報頁畫成 1920x1080 的圖，下方加字幕
  demo     用無頭瀏覽器照腳本操作面板，逐格擷取畫面；每一步的長度配合那一句旁白
  compose  把畫面接起來、把每句語音放到對的時間點，輸出 video/TFT_demo.mp4

旁白是 AI 語音合成，不是真人錄音；影片或簡報裡要註明。
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
_pw = HERE / ".venv" / "pw-browsers"
if _pw.exists():
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_pw))

import imageio_ffmpeg  # noqa: E402
import numpy as np  # noqa: E402

from narration import LINES, RATE, VOICE  # noqa: E402

BUILD = HERE / "build"
AUDIO, STILLS, DEMO, SEG = BUILD / "audio", BUILD / "stills", BUILD / "demo", BUILD / "seg"
DECK = HERE / "deck"
OUT = HERE / "TFT_demo.mp4"
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
PANEL = "http://localhost:8501"
FPS, SR = 30, 48000
W, H = 1920, 1080
LEAD, TAIL = 0.30, 0.40          # 每句旁白前後留白（秒）
LIMIT = 180.0                    # 作業規定：三分鐘內

# 簡報裡的圖片（/_blob/<id>）對應到 video/deck/img 的檔案
BLOBS = {"330070b36371c7b95e04f79d16534f4c": "panel.png", "b448dc2e8868546ec49c8fbcf2667a15": "coach.png",
         "f724b2af159227e49e9888016768684c": "forecast.png", "b0a545477f626c2b0a6395a4128ce192": "smeech.png"}


def ff(*args: object, cwd: Path | None = None) -> str:
    """執行 ffmpeg；失敗就丟出它的錯誤訊息。回傳 stderr（查長度用）。"""
    r = subprocess.run([FFMPEG, "-y", "-hide_banner", *map(str, args)], capture_output=True, cwd=cwd)
    err = r.stderr.decode("utf-8", "replace")
    if r.returncode != 0:
        raise RuntimeError("ffmpeg 失敗：\n" + err[-1500:])
    return err


def media_seconds(path: Path) -> float:
    r = subprocess.run([FFMPEG, "-hide_banner", "-i", str(path)], capture_output=True)
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr.decode("utf-8", "replace"))
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def wav_seconds(line_id: str) -> float:
    with wave.open(str(AUDIO / f"{line_id}.wav")) as w:
        return w.getnframes() / w.getframerate()


def caption(line: tuple) -> str:
    return line[3] or line[2]


# ====================================================================== 1. 語音

async def make_tts() -> None:
    import edge_tts
    AUDIO.mkdir(parents=True, exist_ok=True)
    trim = ("silenceremove=start_periods=1:start_threshold=-45dB,areverse,"
            "silenceremove=start_periods=1:start_threshold=-45dB,areverse")      # 去掉頭尾的空白
    for line_id, _scene, say, _show in LINES:
        mp3, wav, key = AUDIO / f"{line_id}.mp3", AUDIO / f"{line_id}.wav", AUDIO / f"{line_id}.txt"
        sig = f"{VOICE}|{RATE}|{say}"
        if wav.exists() and key.exists() and key.read_text(encoding="utf-8") == sig:
            continue                                   # 這句沒改過，不用重新合成
        await edge_tts.Communicate(say, VOICE, rate=RATE).save(str(mp3))
        ff("-i", mp3, "-ac", 1, "-ar", SR, "-af", trim, wav)
        key.write_text(sig, encoding="utf-8")
    total = sum(wav_seconds(x[0]) for x in LINES)
    print(f"語音：{len(LINES)} 句，共 {total:.1f} 秒（不含句間留白）")


# ====================================================================== 2. 簡報畫面

STILL_CSS = """
* { margin: 0 }
html, body { background: #000; width: 1920px; height: 1080px; overflow: hidden }
body { font: 32px/1.2 sans-serif }
body > section { display: none; width: 1920px !important; height: 1080px !important; overflow: hidden !important;
  box-sizing: border-box !important; position: relative; isolation: isolate }
body > section.on { display: block }
aside, .foot { display: none !important }
h1 { font-size: 96px; font-weight: 600 } h2 { font-size: 64px; font-weight: 600 } h3 { font-size: 44px; font-weight: 600 }
p, li, h1, h2, h3, td, th { overflow-wrap: break-word; text-wrap: pretty }
table { width: 100%; border-collapse: separate; border-spacing: 0; border: solid #0003; border-width: 2px 0 0 2px }
th, td { padding: .35em .6em; text-align: left; border: solid #0003; border-width: 0 2px 2px 0 }
x-shape { display: block }
"""
STILL_CSS_AFTER = """
* { animation: none !important }
x-shape[kind="arrow-right"] { clip-path: polygon(0 28%, 58% 28%, 58% 0, 100% 50%, 58% 100%, 58% 72%, 0 72%) }
#cap { position: fixed; left: 0; right: 0; bottom: 0; background: rgba(10,14,24,.95); border-top: 3px solid #C8AA6E;
  color: #fff; font: 500 40px/1.4 'Noto Sans TC', 'Microsoft JhengHei', sans-serif; padding: 20px 90px; text-align: center; text-wrap: balance }
#tag { position: fixed; right: 48px; top: 40px; font: 400 24px/1.2 'Noto Sans TC', 'Microsoft JhengHei', sans-serif;
  color: #C9D0DC; background: rgba(255,255,255,.08); border: 1px solid #3A4560; padding: 8px 18px; border-radius: 8px; display: none }
"""


def build_still_page() -> Path:
    deck = json.loads((DECK / "deck.json").read_text(encoding="utf-8"))
    css = (DECK / "deck.css").read_text(encoding="utf-8")
    body = ""
    for sid in deck["order"]:
        h = (DECK / "slides" / f"{sid}.html").read_text(encoding="utf-8")
        for blob, name in BLOBS.items():
            h = h.replace(f"/_blob/{blob}", f"../deck/img/{name}")
        body += h
    href = next(iter(deck["faces"].values()))["href"]
    page = (f'<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8"><link rel="stylesheet" href="{href}">'
            f"<style>{STILL_CSS}</style><style>{css}</style><style>{STILL_CSS_AFTER}</style></head>"
            f'<body>{body}<div id="tag">旁白：AI 語音合成</div><div id="cap"></div></body></html>')
    BUILD.mkdir(parents=True, exist_ok=True)
    out = BUILD / "slides.html"
    out.write_text(page, encoding="utf-8")
    return out


async def make_stills() -> None:
    from playwright.async_api import async_playwright
    STILLS.mkdir(parents=True, exist_ok=True)
    src = build_still_page()
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page(viewport={"width": W, "height": H})
        await page.goto(src.as_uri(), wait_until="networkidle")
        await page.evaluate("document.fonts.ready")
        for line in LINES:
            line_id, scene = line[0], line[1]
            if not scene.startswith("slide:"):
                continue
            await page.evaluate(
                """([sid, cap, tag]) => {
                    document.querySelectorAll('body > section').forEach(s => s.classList.toggle('on', s.id === sid));
                    document.getElementById('cap').textContent = cap;
                    document.getElementById('tag').style.display = tag ? 'block' : 'none';
                    // 簡報裡還沒填的欄位（[YouTube 連結]、[姓名・學號]）不放進影片；填好之後重跑就會出現
                    document.querySelectorAll('.linkbox').forEach(b => {
                        b.style.visibility = /\\[.*\\]|YouTube/.test(b.textContent) ? 'hidden' : 'visible'; });
                }""", [scene.split(":", 1)[1], caption(line), scene == "slide:cover"])
            await page.wait_for_timeout(150)
            await page.screenshot(path=str(STILLS / f"{line_id}.png"))
        await browser.close()
    print(f"簡報畫面：{len(list(STILLS.glob('*.png')))} 張")


# ====================================================================== 3. 面板錄影

OVERLAY_JS = """
(() => {
  const init = () => {
    if (document.getElementById('__cap')) return;
    const cap = document.createElement('div'); cap.id = '__cap';
    cap.style.cssText = 'position:fixed;left:0;right:0;bottom:0;z-index:2147483646;background:rgba(10,14,24,.95);' +
      'color:#fff;font:500 26px/1.4 "Noto Sans TC","Microsoft JhengHei",sans-serif;padding:12px 56px;text-align:center;' +
      'pointer-events:none;border-top:2px solid #c8aa6e;min-height:36px;text-wrap:balance';
    cap.textContent = sessionStorage.getItem('__cap') || '';
    document.body.appendChild(cap);
    const cur = document.createElement('div'); cur.id = '__cur';
    cur.style.cssText = 'position:fixed;left:-50px;top:-50px;width:26px;height:26px;margin:-13px 0 0 -13px;border-radius:50%;' +
      'background:rgba(255,214,102,.5);border:2px solid #fff;box-shadow:0 0 0 2px rgba(0,0,0,.55);z-index:2147483647;' +
      'pointer-events:none;transition:transform .14s';
    document.body.appendChild(cur);
    document.addEventListener('mousemove', e => { cur.style.left = e.clientX + 'px'; cur.style.top = e.clientY + 'px'; }, true);
    document.addEventListener('mousedown', () => { cur.style.transform = 'scale(1.9)'; setTimeout(() => cur.style.transform = '', 200); }, true);
    window.__setCap = t => { sessionStorage.setItem('__cap', t); cap.textContent = t; };
  };
  if (document.body) init(); else document.addEventListener('DOMContentLoaded', init);
})();
"""


async def record_demo() -> float:
    """照腳本操作面板。每一步先換字幕、做動作，再等到那一句旁白念完。畫面用瀏覽器的 screencast 逐格存檔。"""
    from playwright.async_api import async_playwright
    lines = {x[0]: x for x in LINES if x[1] == "demo"}
    if DEMO.exists():
        shutil.rmtree(DEMO)
    DEMO.mkdir(parents=True)
    frames: list[tuple[str, float]] = []
    steps: list[dict] = []

    async with async_playwright() as p:
        browser = await p.chromium.launch()
        ctx = await browser.new_context(viewport={"width": 1280, "height": 720}, device_scale_factor=1.5, locale="zh-TW")
        page = await ctx.new_page()
        page.set_default_timeout(20000)
        await page.add_init_script(OVERLAY_JS)
        await page.goto(PANEL)
        await page.get_by_text("局內狀態").first.wait_for()
        await page.wait_for_timeout(2500)                   # 等圖示載完

        cdp = await ctx.new_cdp_session(page)

        def on_frame(ev: dict) -> None:
            name = f"f{len(frames):05d}.jpg"
            (DEMO / name).write_bytes(base64.b64decode(ev["data"]))
            frames.append((name, time.time()))
            asyncio.ensure_future(cdp.send("Page.screencastFrameAck", {"sessionId": ev["sessionId"]}))

        cdp.on("Page.screencastFrame", on_frame)

        async def glide(loc, dx: float = 0.5, dy: float = 0.5, scroll: bool = True) -> tuple[float, float]:
            if scroll:
                await loc.scroll_into_view_if_needed()
            box = await loc.bounding_box()
            x, y = box["x"] + box["width"] * dx, box["y"] + box["height"] * dy
            await page.mouse.move(x, y, steps=20)
            return x, y

        async def click(loc) -> None:
            x, y = await glide(loc)
            await page.wait_for_timeout(200)
            await page.mouse.click(x, y)
            await page.wait_for_timeout(500)

        async def fill(label: str, text: str) -> None:
            await click(page.get_by_label(label, exact=True))
            await page.keyboard.press("Control+A")
            await page.keyboard.type(text, delay=120)
            await page.keyboard.press("Enter")
            await page.wait_for_timeout(600)

        async def step(line_id: str, action) -> None:
            await page.evaluate("t => window.__setCap(t)", caption(lines[line_id]))
            st = time.time()
            steps.append({"id": line_id, "t": st})
            await action()
            left = wav_seconds(line_id) + LEAD + TAIL - (time.time() - st)
            if left > 0:
                await page.wait_for_timeout(int(left * 1000))

        # ---- 每一步的動作（編號對應 narration.py）
        async def a09() -> None:        # 輸入回合、等級、金幣、血量
            for label, text in (("回合", "3-2"), ("等級", "6"), ("金幣", "30"), ("血量", "72")):
                await fill(label, text)

        async def a10() -> None:        # 點散件
            # 先把散件那幾排捲到字幕上方（滑鼠要先離開數字欄位，滾輪才會捲頁面），點完再捲回最上面
            await glide(page.get_by_text("點名稱 +1").first, scroll=False)
            await page.mouse.wheel(0, 140)
            await page.wait_for_timeout(350)
            for name in ("暴風之劍", "反曲弓", "女神之淚", "鎖子甲"):
                await click(page.get_by_role("button", name=name, exact=True))
            await page.mouse.wheel(0, -400)
            await page.wait_for_timeout(350)

        async def a11() -> None:        # 指給觀眾看：預估名次、每隻主力的抽牌機率
            await glide(page.get_by_text("預估名次", exact=True).first, scroll=False)
            await page.wait_for_timeout(1800)
            await glide(page.get_by_text(re.compile(r"(再刷|現在刷)，")).first, dx=0.45, scroll=False)
            await page.wait_for_timeout(1500)

        async def a12() -> None:        # 按 AI 教練；忙線就再按一次
            btn = page.get_by_role("button", name=re.compile("AI 教練解說"))
            ok = page.get_by_text(re.compile("已核對")).first
            for _ in range(3):
                await click(btn)
                for _ in range(160):
                    if await ok.is_visible():
                        return
                    if await page.get_by_text(re.compile("^⚠️")).first.is_visible():
                        break
                    await page.wait_for_timeout(250)
            raise RuntimeError("AI 教練三次都沒有回覆（Gemini 忙線），等一下再重錄：make_video.py demo")

        async def a13() -> None:        # 指向核對結果
            await glide(page.get_by_text(re.compile("已核對")).first, dx=0.3, scroll=False)
            await page.wait_for_timeout(1500)

        async def a14() -> None:        # 換情境：血量 72 → 20
            await fill("血量", "20")
            await page.wait_for_timeout(700)
            # 滑鼠停在數字欄位上時滾輪不會捲頁面：先移到右欄的陣容分頁上，再往下捲到看得到整張預估卡
            await glide(page.get_by_role("tab").first, scroll=False)
            for _ in range(3):
                await page.mouse.wheel(0, 120)
                await page.wait_for_timeout(250)
            await page.wait_for_timeout(500)
            await glide(page.get_by_text("預估名次", exact=True).first, scroll=False)
            await page.wait_for_timeout(1200)
            await glide(page.get_by_text(re.compile(r"(再刷|現在刷)，")).first, dx=0.45, scroll=False)

        async def a15() -> None:        # 第二頁：斯米奇 9 羈絆查詢
            await page.mouse.wheel(0, -3000)
            await page.wait_for_timeout(500)
            await click(page.get_by_role("link", name=re.compile("斯米奇 9 羈絆查詢")))
            await page.get_by_text("本局開局推薦").first.wait_for()
            await page.mouse.wheel(0, -3000)                # 換頁後回到最上面，標題才不會被切掉
            await page.wait_for_timeout(900)
            await glide(page.get_by_text(re.compile(r"^方案 1")).first, scroll=False)
            await page.wait_for_timeout(1500)
            for _ in range(3):
                await page.mouse.wheel(0, 110)
                await page.wait_for_timeout(450)
            await glide(page.get_by_role("button", name="套用此方案").first, scroll=False)

        await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 92, "maxWidth": W, "maxHeight": H,
                                                "everyNthFrame": 2})
        await page.wait_for_timeout(400)
        for line_id, action in (("09", a09), ("10", a10), ("11", a11), ("12", a12), ("13", a13), ("14", a14),
                                ("15", a15)):
            await step(line_id, action)
        end = time.time()
        await cdp.send("Page.stopScreencast")
        await browser.close()

    (DEMO / "meta.json").write_text(json.dumps({"frames": frames, "steps": steps, "end": end}), encoding="utf-8")
    print(f"面板錄影：{len(frames)} 格，{end - steps[0]['t']:.1f} 秒")
    slow = 0.0
    for a, b in zip(steps, steps[1:] + [{"t": end}]):
        print(f"  第 {a['id']} 句的畫面 {b['t'] - a['t']:.1f} 秒（旁白 {wav_seconds(a['id']):.1f} 秒）")
        slow = max(slow, (b["t"] - a["t"]) - (wav_seconds(a["id"]) + LEAD + TAIL))
    return slow                 # 畫面比旁白多拖了幾秒（最久的那一步）；Gemini 忙線時「按 AI 教練」那步會拖很久


# ====================================================================== 4. 合成

def compose() -> None:
    if SEG.exists():
        shutil.rmtree(SEG)
    SEG.mkdir(parents=True)
    x264 = ("-c:v", "libx264", "-crf", 18, "-preset", "medium", "-pix_fmt", "yuv420p", "-r", FPS)
    segs: list[str] = []
    events: list[tuple[float, str]] = []        # (開始秒數, 旁白編號)
    t = 0.0
    demo_done = False
    for line in LINES:
        line_id, scene = line[0], line[1]
        if scene.startswith("slide:"):
            n = round((LEAD + wav_seconds(line_id) + TAIL) * FPS)
            seg = SEG / f"s{line_id}.mp4"
            ff("-loop", 1, "-framerate", FPS, "-i", STILLS / f"{line_id}.png", "-frames:v", n,
               "-vf", f"scale={W}:{H}", "-tune", "stillimage", *x264, seg)
            events.append((t + LEAD, line_id))
            t += media_seconds(seg)
            segs.append(seg.name)
        elif not demo_done:                     # 面板錄影整段只放一次，裡面每一步的旁白各自對時間
            demo_done = True
            meta = json.loads((DEMO / "meta.json").read_text(encoding="utf-8"))
            start, end = meta["steps"][0]["t"], meta["end"]
            fr = [(name, ts - start) for name, ts in meta["frames"]]
            before = [f for f in fr if f[1] <= 0]
            fr = ([(before[-1][0], 0.0)] if before else []) + [f for f in fr if f[1] > 0]
            lst = ["ffconcat version 1.0"]
            for (name, ts), nxt in zip(fr, [f[1] for f in fr[1:]] + [end - start]):
                lst += [f"file '{name}'", f"duration {max(nxt - ts, 0.001):.4f}"]
            lst.append(f"file '{fr[-1][0]}'")
            (DEMO / "frames.txt").write_text("\n".join(lst), encoding="utf-8")
            seg = SEG / "demo.mp4"
            ff("-f", "concat", "-safe", 0, "-i", "frames.txt", "-frames:v", round((end - start) * FPS),
               "-vf", f"fps={FPS},scale={W}:{H}:flags=lanczos", *x264, seg, cwd=DEMO)
            for s in meta["steps"]:
                events.append((t + (s["t"] - start) + LEAD, s["id"]))
            t += media_seconds(seg)
            segs.append(seg.name)

    (SEG / "list.txt").write_text("\n".join(f"file '{s}'" for s in segs), encoding="utf-8")
    ff("-f", "concat", "-safe", 0, "-i", "list.txt", "-c", "copy", "video.mp4", cwd=SEG)
    total = media_seconds(SEG / "video.mp4")

    track = np.zeros(int((total + 0.5) * SR), dtype=np.float32)       # 整支影片的聲音：每句旁白放到自己的時間點
    for at, line_id in events:
        with wave.open(str(AUDIO / f"{line_id}.wav")) as w:
            clip = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
        i = int(at * SR)
        track[i:i + len(clip)] += clip[:max(0, len(track) - i)]
    track = np.clip(track[:int(total * SR)], -1, 1)
    with wave.open(str(SEG / "audio.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((track * 32767).astype(np.int16).tobytes())

    ff("-i", SEG / "video.mp4", "-i", SEG / "audio.wav", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-ac", 2,
       "-movflags", "+faststart", OUT)
    final = media_seconds(OUT)
    print(f"完成：{OUT}  長度 {int(final // 60)} 分 {final % 60:.1f} 秒，{OUT.stat().st_size / 1e6:.1f} MB")
    for at, line_id in events:
        print(f"  {int(at // 60)}:{at % 60:04.1f}  第 {line_id} 句")
    if final > LIMIT:
        print(f"⚠ 超過三分鐘 {final - LIMIT:.1f} 秒：縮短 narration.py 的句子，或把 RATE 調快")


def main() -> None:
    what = sys.argv[1] if len(sys.argv) > 1 else "all"
    if what in ("tts", "all"):
        asyncio.run(make_tts())
    if what in ("stills", "all"):
        asyncio.run(make_stills())
    if what in ("demo", "all"):
        for attempt in range(4):               # 有哪一步比旁白多等超過 3.5 秒（通常是 Gemini 忙線），就整段重錄
            slow = asyncio.run(record_demo())
            if slow <= 3.5:
                break
            print(f"有一步多等了 {slow:.1f} 秒，重錄（第 {attempt + 2} 次）")
            time.sleep(8)
    if what in ("compose", "all"):
        compose()


if __name__ == "__main__":
    main()
