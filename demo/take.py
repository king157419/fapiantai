"""点击演示录屏（照 CursorCam / demo-video-skill 的公开做法）：
真浏览器、2 倍清晰度录屏；鼠标由我们按弧线缓动移动并逐点记录；记下每次点击、打字、悬停、滚动、翻页的时间和目标框。
后面 plan.py 只根据这些事件决定镜头（只在点击 / 打字 / 指定悬停时推近，同一片区域内不动，翻页硬切）。

用法：python demo/take.py demo/steps/<名字>.json out/demo/<名字>
"""
import asyncio, base64, bisect, json, math, random, shutil, subprocess, sys, time
from pathlib import Path
from playwright.async_api import async_playwright

MOVE_BASE, MOVE_PER_PX, MOVE_MIN, MOVE_MAX = 0.25, 0.00045, 0.28, 0.9   # 秒，CursorCam 的取值
TYPE_DELAY, FAST_DELAY, FAST_AFTER = 0.055, 0.012, 40
ARC = 0.08
PAUSE_AFTER = 700   # 毫秒（和 CursorCam 一样）
import os
DEBUG = os.environ.get('TAKE_DEBUG')


def ease(t):  # easeInOutCubic
    return 4 * t * t * t if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


async def main(steps_path, out_dir):
    spec = json.loads(Path(steps_path).read_text(encoding="utf-8"))
    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    fdir = out / "frames"
    if fdir.exists():
        shutil.rmtree(fdir)
    fdir.mkdir()
    W, H = spec.get("viewport", [1280, 800]); dsf = spec.get("scale", 2)
    never = spec.get("never_click", [])
    frames, events = [], []
    cur = [W * 0.55, H * 0.6]

    async with async_playwright() as pw:
        b = await pw.chromium.launch(channel=os.environ.get("TAKE_CHANNEL", "chrome") or None, args=["--no-proxy-server", "--disable-gpu"])
        page = await b.new_page(viewport={"width": W, "height": H}, device_scale_factor=dsf, locale="zh-CN")
        print("打开页面", flush=True)
        await page.goto(spec["url"], wait_until="load")
        print("页面已打开", flush=True)
        await page.wait_for_timeout(600)
        cdp = await page.context.new_cdp_session(page)

        async def ack(sid):
            try:
                await cdp.send("Page.screencastFrameAck", {"sessionId": sid})
            except Exception:
                pass

        def on_frame(p):
            f = fdir / f"{len(frames):05d}.jpg"
            f.write_bytes(base64.b64decode(p["data"]))
            frames.append((time.time(), f.name))
            asyncio.ensure_future(ack(p["sessionId"]))
        cdp.on("Page.screencastFrame", on_frame)
        await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 90, "maxWidth": W * dsf, "maxHeight": H * dsf})
        await page.wait_for_timeout(800)
        t0 = time.time()

        def now():
            return round(time.time() - t0, 3)

        def log(**e):
            events.append({"t": now(), **e})
        log(type="cursor", x=cur[0], y=cur[1])

        async def move_to(x, y):
            nonlocal cur
            fx, fy = cur
            d = math.hypot(x - fx, y - fy)
            if d < 1:
                return
            dur = min(MOVE_MAX, max(MOVE_MIN, MOVE_BASE + d * MOVE_PER_PX))
            nx, ny = (-(y - fy) / d, (x - fx) / d)
            sgn = -1 if x >= fx else 1
            cx, cy = (fx + x) / 2 + nx * d * ARC * sgn, (fy + y) / 2 + ny * d * ARC * sgn
            st = time.time()
            while True:
                p = min(1.0, (time.time() - st) / dur); t = ease(p)
                ax, ay = fx + (cx - fx) * t, fy + (cy - fy) * t
                bx, by = cx + (x - cx) * t, cy + (y - cy) * t
                px, py = ax + (bx - ax) * t, ay + (by - ay) * t
                if DEBUG: print("      mv", round(px), round(py), now(), flush=True)
                await page.mouse.move(px, py)
                log(type="cursor", x=round(px, 1), y=round(py, 1))
                if p >= 1:
                    break
                await asyncio.sleep(0.016)
            cur = [x, y]

        async def rect_of(loc):
            bb = await loc.bounding_box(timeout=5000)
            return [round(bb["x"], 1), round(bb["y"], 1), round(bb["width"], 1), round(bb["height"], 1)]

        async def smooth_scroll(dy):
            if abs(dy) < 2:
                return
            log(type="scroll", phase="start")
            dur = min(1.4, max(0.45, 0.3 + abs(dy) * 0.0006)); n = max(1, int(dur / 0.016)); sent = 0
            y0 = await page.evaluate("window.scrollY")
            for i in range(1, n + 1):   # 逐帧精确滚动（鼠标滚轮会被浏览器再平滑一次，越滚越过头）
                await page.evaluate("y => window.scrollTo({top: y, behavior: 'instant'})", y0 + dy * ease(i / n))
                await asyncio.sleep(0.016)
            await page.wait_for_timeout(250)
            log(type="scroll", phase="end")

        async def reveal(loc, block="center"):
            bb = await loc.bounding_box(timeout=5000)
            top, bot = bb["y"], bb["y"] + bb["height"]
            visible = 70 <= top and bot <= H - 20
            if block == "if-needed" and visible:
                return
            if block == "start":
                dy = top - 90
            else:
                dy = (top + bot) / 2 - H / 2
            await smooth_scroll(dy)

        async def after_click(url0):
            try:
                await page.wait_for_url(lambda u: u != url0, timeout=700)
            except Exception:
                return
            ts = now()
            await page.wait_for_load_state("load")
            await page.wait_for_timeout(200)
            await page.wait_for_timeout(250)
            log(type="nav", phase="load", t_start=ts)

        for i, st in enumerate(spec["steps"]):
            log(type="step", phase="start", index=i, zoom=st.get("zoom"))
            print(f"  [{now():6.1f}s] 第 {i} 步 {list(st)[0]}", flush=True)
            pause_after = st.get("pauseAfter", PAUSE_AFTER)
            try:
                if "act" in st:
                    log(type="act", text=st["act"], sub=st.get("sub", "")); pause_after = st.get("pauseAfter", 0)
                elif "toast" in st:
                    log(type="toast", text=st["toast"]); pause_after = st.get("pauseAfter", 0)
                elif "cut_start" in st:
                    log(type="cut", phase="start"); pause_after = 0
                elif "cut_end" in st:
                    log(type="cut", phase="end", label=st["cut_end"]); pause_after = 0
                elif "pause" in st:
                    await page.wait_for_timeout(st["pause"]); pause_after = 0
                elif "goto" in st:
                    ts = now()
                    await page.goto(st["goto"], wait_until="load")
                    log(type="nav", phase="load", t_start=ts)
                elif "scroll" in st:
                    sc = st["scroll"]
                    if "to" in sc:
                        await reveal(page.locator(sc["to"]).first, sc.get("block", "center"))
                    else:
                        await smooth_scroll(sc["by"])
                elif "click" in st or "hover" in st:
                    sel = st.get("click") or st.get("hover")
                    if "click" in st and any(n in sel for n in never):
                        print("  ! 拒绝点击", sel)
                        continue
                    loc = page.locator(sel).first
                    await reveal(loc, "if-needed")
                    r = await rect_of(loc)
                    x, y = r[0] + r[2] / 2, r[1] + r[3] / 2
                    if "at" in st:
                        x, y = r[0] + r[2] * st["at"][0], r[1] + r[3] * st["at"][1]
                    print("    移动前", now(), r, flush=True)
                    await move_to(x, y)
                    print("    移动后", now(), flush=True)
                    if "hover" in st:
                        frame = st.get("frame")
                        if frame:   # 悬停时要框住的范围（比如四张卡片一起）
                            r = await rect_of(page.locator(frame).first)
                        log(type="hover", target=r, zoom=st.get("zoom"))
                    else:
                        await page.wait_for_timeout(200)
                        url0 = page.url
                        log(type="button", phase="down"); await page.mouse.down()
                        await page.wait_for_timeout(70); await page.mouse.up(); log(type="button", phase="up")
                        log(type="click", x=round(x, 1), y=round(y, 1), target=r)
                        await after_click(url0)
                elif "select" in st:
                    loc = page.locator(st["in"]).first
                    await reveal(loc, "if-needed"); r = await rect_of(loc)
                    await move_to(r[0] + min(r[2] * 0.3, 160), r[1] + r[3] / 2)
                    log(type="click", x=cur[0], y=cur[1], target=r)
                    await loc.select_option(label=st["select"])
                    log(type="select", target=r)
                elif "type" in st:
                    loc = page.locator(st["into"]).first
                    await reveal(loc, "if-needed"); r = await rect_of(loc)
                    x, y = r[0] + min(r[2] * 0.25, 120), r[1] + min(r[3] / 2, 24)
                    await move_to(x, y)
                    await page.wait_for_timeout(150)
                    log(type="button", phase="down"); await page.mouse.down(); await page.wait_for_timeout(60)
                    await page.mouse.up(); log(type="button", phase="up")
                    log(type="click", x=round(x, 1), y=round(y, 1), target=r)
                    await page.wait_for_timeout(200)
                    text = st["type"]; delay = FAST_DELAY if len(text) > FAST_AFTER else TYPE_DELAY
                    log(type="typing", phase="start", target=r)
                    for ch in text:
                        await page.keyboard.type(ch)
                        await asyncio.sleep(delay * random.uniform(0.6, 1.4))
                    log(type="typing", phase="end", target=r)
                await page.wait_for_timeout(int(pause_after))
            except Exception as e:
                print(f"  ! 第 {i} 步没做成 {st}: {str(e).splitlines()[0]}")
            log(type="step", phase="end", index=i)
        await page.wait_for_timeout(300)
        t_end = time.time()
        await cdp.send("Page.stopScreencast")
        await b.close()

    frames.sort(); ts = [f[0] for f in frames]
    n = int((t_end - t0) * 30) + 1
    proc = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", "30", "-c:v", "mjpeg", "-i", "-",
                             "-vf", "format=yuv420p", "-c:v", "libx264", "-crf", "14", "-preset", "medium", "-g", "30", "-r", "30",
                             str(out / "rec.mp4")], stdin=subprocess.PIPE)
    cache = {}
    for k in range(n):
        j = max(0, bisect.bisect_right(ts, t0 + k / 30) - 1); name = frames[j][1]
        if name not in cache:
            cache.clear(); cache[name] = (fdir / name).read_bytes()
        proc.stdin.write(cache[name])
    proc.stdin.close()
    assert proc.wait() == 0
    shutil.rmtree(fdir)
    (out / "events.json").write_text(json.dumps({"viewport": [W, H], "scale": dsf, "duration": round(t_end - t0, 3), "events": events},
                                                ensure_ascii=False), encoding="utf-8")
    print(f"录屏 {t_end - t0:.1f} 秒，{len(events)} 个事件 -> {out}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
