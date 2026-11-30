"""第 1 步（录屏版）：按 tour 真实操作一遍，用 Chrome 的录屏接口（CDP Page.startScreencast）录下整个过程，
同时记下每次鼠标移动、点击、按键的时间和坐标，给 Remotion 画鼠标轨迹和「点哪放大哪」用。

输出 out/<作品>/rec/
  rec.mp4      录屏，恒定 30fps（原始帧只在画面变化时才来，这里按时间戳补齐）
  events.json  {"viewport": [w, h], "events": [{t, type: move|click|key|shot|type|scroll, x, y, key, name, desc, clip, ...}]}
               shot 事件多一个 blocks：画面里值得给特写的区块 [{id, text, tag, box: [x, y, w, h]}]（视口 CSS 像素，和点击坐标同一套）
               type 事件：{t, t_end, x, y, box, text}（密码框 text 为空）；scroll 事件：{t, t_end}
  shots/       每个 shot 节点的高清截图（写稿时给模型看画面文字用）
"""
import asyncio
import base64
import json
import shutil
import subprocess
import time
from pathlib import Path

from playwright.async_api import async_playwright

from fabu.capture import _resolve_url

import random as _random
_rnd = _random.Random(7)
MOVE_SEC = 0.75     # 鼠标从上一个位置滑到目标用多久（录屏里这段时间画面不动，鼠标由 Remotion 画）
IDLE_AFTER_SHOT = 7.0  # 每个镜头点完之后停多久，留出配音的时间（播放器这类画面会继续动）

# 在页面里找出「值得给特写的区块」：表单、表格、卡片、图、按钮、标题、成段文字。
# 只要可见、在视口里、没被弹层盖住的；框几乎重合的留一个，被几个小块铺满的大外壳丢掉，最多 16 个，从上到下排。
# 出任何错都返回 []，不影响录屏。
BLOCKS_JS = r"""
() => {
  try {
    const W = window.innerWidth, H = window.innerHeight, VA = W * H;
    const CARD_RE = /card|panel|item|tile|box|section|module|modal|dialog/i;
    const BTN_RE = /\b(btn|button|cta)\b|btn-|-btn|button-/i;
    const MEDIA = new Set(["IMG", "CANVAS", "IFRAME", "EMBED", "VIDEO", "SVG", "FIGURE", "OBJECT"]);
    const cls = (e) => (typeof e.className === "string" ? e.className : (e.getAttribute && e.getAttribute("class")) || "");
    const txt = (e) => {
      let s = "";
      if (e.tagName.toUpperCase() === "LABEL") {      // 表单项：只取标签自己的字，不要下拉框里所有选项的字
        const own = [];
        for (const n of e.childNodes) {
          if (n.nodeType === 3) own.push(n.textContent);
          else if (n.nodeType === 1 && !/^(INPUT|SELECT|TEXTAREA|OPTION)$/i.test(n.tagName) && !n.querySelector("select,textarea")) own.push(n.innerText || "");
        }
        const ctl = e.querySelector("select");
        const val = ctl && ctl.selectedIndex >= 0 ? ctl.options[ctl.selectedIndex].text : (e.querySelector("input,textarea") || {}).value || "";
        return (own.join(" ").replace(/\s+/g, " ").trim() + (val ? " " + val : "")).slice(0, 40);
      }
      try { s = (e.innerText || e.textContent || "").replace(/\s+/g, " ").trim(); } catch (_) {}
      if (!s) s = (e.getAttribute && (e.getAttribute("alt") || e.getAttribute("aria-label") || e.getAttribute("title"))) || "";
      return s.slice(0, 40);
    };
    const kind = (e) => {
      const t = e.tagName.toUpperCase(), c = cls(e), role = (e.getAttribute("role") || "").toLowerCase();
      if (t === "FORM" || t === "FIELDSET") return "form";
      if (t === "TABLE" || role === "table" || role === "grid") return "table";
      if (/^H[1-6]$/.test(t)) return "heading";
      if (MEDIA.has(t)) return "image";
      if (t === "BUTTON" || role === "button" || role === "tab" || (t === "INPUT" && /submit|button/i.test(e.type))) return "button";
      if (t === "LABEL" && e.querySelector("input:not([type=hidden]),select,textarea")) return "field";
      if (t === "TEXTAREA" || t === "SELECT") return "form";
      if (t === "A" && BTN_RE.test(c)) return "button";
      if (t === "NAV" || role === "navigation") return "nav";
      if (t === "DIALOG" || role === "dialog") return "section";
      if (t === "LI" || t === "ARTICLE") return "card";
      if (t === "SECTION" || t === "ASIDE" || t === "MAIN") return "section";
      if (t === "P" || t === "BLOCKQUOTE" || t === "PRE") return "text";
      if (CARD_RE.test(c)) return /section|module|panel|modal|dialog/i.test(c) ? "section" : "card";
      // 没有语义标签、类名也看不出来的：看长相。有背景图 = 图；有阴影 / 边框 / 自己的底色 = 卡片
      if (t === "DIV" || t === "A" || t === "LABEL" || t === "HEADER" || t === "FOOTER") {
        const s = getComputedStyle(e);
        if (/url\(/.test(s.backgroundImage)) return "image";
        if (s.boxShadow !== "none") return "card";
        const bw = ["Top", "Right", "Bottom", "Left"].filter((k) => parseFloat(s["border" + k + "Width"]) > 0 && s["border" + k + "Style"] !== "none").length;
        if (bw >= 3 || (bw >= 1 && parseFloat(s.borderRadius) > 0)) return "card";
        if (bw === 1 && parseFloat(s.borderLeftWidth) >= 2) return "card";  // 左边一道竖线的引用/提示框
        const bg = s.backgroundColor;
        if (bg && bg !== "transparent" && !/rgba\([^)]*,\s*0\)/.test(bg) && e.parentElement) {
          const pb = getComputedStyle(e.parentElement).backgroundColor;
          if (pb !== bg) return "card";
        }
      }
      return null;
    };
    const visible = (e) => {
      for (let a = e, d = 0; a && a.nodeType === 1 && d < 40; a = a.parentElement, d++) {
        const s = getComputedStyle(a);
        if (s.display === "none" || s.visibility === "hidden" || parseFloat(s.opacity) < 0.05) return false;
      }
      return true;
    };
    // 可见框：先裁到视口，再裁到每一层 overflow 不是 visible 的祖先（弹层里的滚动区）
    const visBox = (e) => {
      const r = e.getBoundingClientRect();
      let x0 = Math.max(0, r.left), y0 = Math.max(0, r.top), x1 = Math.min(W, r.right), y1 = Math.min(H, r.bottom);
      for (let a = e.parentElement, d = 0; a && a !== document.body && a !== document.documentElement && d < 40; a = a.parentElement, d++) {
        const s = getComputedStyle(a);
        if (/(hidden|auto|scroll|clip)/.test(s.overflow + s.overflowX + s.overflowY)) {
          const q = a.getBoundingClientRect();
          x0 = Math.max(x0, q.left); y0 = Math.max(y0, q.top); x1 = Math.min(x1, q.right); y1 = Math.min(y1, q.bottom);
        }
        if (s.position === "fixed") break;
      }
      return x1 - x0 > 0 && y1 - y0 > 0 ? [x0, y0, x1 - x0, y1 - y0] : null;
    };
    // 没被别的东西盖住（弹层打开时，背后的内容会被丢掉）
    const onTop = (e, b) => {
      const [x, y, w, h] = b;
      const pts = [[0.5, 0.5], [0.25, 0.25], [0.75, 0.25], [0.25, 0.75], [0.75, 0.75]];
      let hit = 0;
      for (const [px, py] of pts) {
        const el = document.elementFromPoint(x + w * px, y + h * py);
        if (el && (el === e || e.contains(el) || (el.contains(e) && kind(el) === null && !MEDIA.has(e.tagName.toUpperCase())))) hit++;
      }
      return hit >= 2;
    };
    const all = document.querySelectorAll("label,[role=tab],h1,h2,h3,h4,h5,h6,form,fieldset,table,[role=table],[role=grid],figure,img,canvas,iframe,embed,video,svg,object,button,[role=button],input[type=submit],textarea,select,a,nav,[role=navigation],dialog,[role=dialog],section,article,aside,main,li,p,blockquote,pre,div,[class]");
    const seen = new Set(), cands = [];
    for (const e of all) {
      if (seen.has(e) || cands.length > 1500) continue;
      seen.add(e);
      const tag = kind(e);
      if (!tag) continue;
      if (e.tagName.toUpperCase() === "SVG" && e.closest("button,a")) continue;
      const b = visBox(e);
      if (!b) continue;
      const area = b[2] * b[3], minSide = Math.min(b[2], b[3]);
      const minArea = tag === "button" ? 0.0025 : tag === "heading" || tag === "field" ? 0.006 : 0.015;
      const minS = tag === "button" || tag === "heading" || tag === "field" ? 26 : 40;
      if (area < minArea * VA || area > 0.65 * VA || minSide < minS) continue;
      if (tag === "image" && (b[2] < 120 || b[3] < 80)) continue;
      const text = txt(e);
      if (tag === "text" && text.length < 12) continue;
      let tg = tag;
      if ((tag === "card" || tag === "section") && !text) {
        if (!e.querySelector("img,canvas,svg,video,iframe")) continue;
        tg = "image";
      }
      // 贴着顶边、横跨整屏的矮条 = 顶栏
      const raw = e.getBoundingClientRect();
      if ((tg === "card" || tg === "section") && Math.abs(raw.top) <= 2 && raw.width >= 0.95 * W && raw.height < 0.15 * H) tg = "nav";
      if (!visible(e) || !onTop(e, b)) continue;
      const pri = { form: 6, table: 6, image: 5, card: 4, section: 3, nav: 2, button: 3, field: 3, heading: 2, text: 1 }[tg];
      cands.push({ e, tag: tg, text, box: b, area, pri });
    }
    const iou = (a, b) => {
      const x0 = Math.max(a[0], b[0]), y0 = Math.max(a[1], b[1]);
      const x1 = Math.min(a[0] + a[2], b[0] + b[2]), y1 = Math.min(a[1] + a[3], b[1] + b[3]);
      const i = Math.max(0, x1 - x0) * Math.max(0, y1 - y0);
      return i / (a[2] * a[3] + b[2] * b[3] - i);
    };
    const inside = (c, p) => {  // c 的面积有多少在 p 里
      const a = c.box, b = p.box;
      const x0 = Math.max(a[0], b[0]), y0 = Math.max(a[1], b[1]);
      const x1 = Math.min(a[0] + a[2], b[0] + b[2]), y1 = Math.min(a[1] + a[3], b[1] + b[3]);
      return Math.max(0, x1 - x0) * Math.max(0, y1 - y0) / c.area;
    };
    // 1) 框几乎一样的只留一个：语义更强的优先，同级留里面那层（更贴内容）
    cands.sort((a, b) => b.pri - a.pri || a.area - b.area);
    let kept = [];
    for (const c of cands) if (!kept.some((k) => iou(k.box, c.box) > 0.8)) kept.push(c);
    // 2) 大外壳：自己很大，而里面已有 ≥2 个块铺满了它的大半 → 丢掉外壳
    kept = kept.filter((p) => {
      if (p.tag === "form" || p.tag === "table" || p.tag === "image") return true;
      const kids = kept.filter((c) => c !== p && c.area < p.area * 0.7 && inside(c, p) > 0.9 && c.tag !== "heading" && c.tag !== "button");
      if (kids.length < 2) return true;
      const cover = kids.reduce((s, c) => s + c.area, 0) / p.area;
      return !(p.area > 0.3 * VA && cover > 0.45) && !(kids.length >= 4 && cover > 0.75 && p.area > 0.15 * VA);
    });
    // 3) 卡片里只占一大半的那块（没字的配图、正文段落、标题）跟卡片重复：留卡片，丢里面那块
    kept = kept.filter((c) => {
      if (!((c.tag === "image" && !c.text) || c.tag === "text" || c.tag === "heading")) return true;
      return !kept.some((p) => p !== c && (p.tag === "card" || p.tag === "button") && (p.text || c.tag !== "image") && p.area < (c.tag === "image" ? 3 : 2.2) * c.area && inside(c, p) > 0.9);
    });
    // 4) 最多 22 个：先按重要度+面积挑，再按从上到下、从左到右排
    if (kept.length > 22) {
      kept.sort((a, b) => b.pri - a.pri || b.area - a.area);
      kept = kept.slice(0, 22);
    }
    kept.sort((a, b) => (Math.abs(a.box[1] - b.box[1]) > 12 ? a.box[1] - b.box[1] : a.box[0] - b.box[0]));
    return kept.map((c, i) => ({ id: "b" + (i + 1), text: c.text, tag: c.tag, box: c.box.map((v) => Math.round(v)) }));
  } catch (err) {
    return [];
  }
}
"""


async def collect_blocks(page):
    try:
        blocks = await page.evaluate(BLOCKS_JS)
        return blocks if isinstance(blocks, list) else []
    except Exception:
        return []


async def _field_info(loc, selector):
    """输入框的位置和是不是密码框。拿不到位置就返回 None。"""
    try:
        box = await loc.bounding_box(timeout=4000)
    except Exception:
        box = None
    secret = "pass" in selector.lower()
    try:
        secret = secret or await loc.evaluate(
            "e => (e.type || '').toLowerCase() === 'password' || /pass/i.test(e.name || '') || /pass/i.test(e.id || '')")
    except Exception:
        pass
    return box, secret


def record(tour_path, out_dir):
    return asyncio.run(_record(tour_path, out_dir))


async def _launch(pw):
    for ch in ("chrome", "msedge", None):
        try:
            return await (pw.chromium.launch(channel=ch) if ch else pw.chromium.launch())
        except Exception:
            continue
    raise RuntimeError("找不到可用的浏览器")


async def _record(tour_path, out_dir):
    tour = json.loads(Path(tour_path).read_text(encoding="utf-8"))
    out_dir = Path(out_dir)
    rec = out_dir / "rec"
    if rec.exists():
        shutil.rmtree(rec)
    frames_dir = rec / "frames"
    frames_dir.mkdir(parents=True)
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    w, h = tour.get("viewport", [390, 844])
    w0, h0 = tour.get("viewport", [390, 844])
    dsf = tour.get("scale") or (3 if h0 > w0 * 1.3 else 2 if w0 <= 1000 else 1.5)   # 手机页面特写要放大两倍多，录 3 倍才不糊
    mobile = w < 600
    never = tour.get("never_click", [])
    frames, events, meta = [], [], []
    cursor = [w * 0.62, h * 0.55]

    async with async_playwright() as pw:
        browser = await _launch(pw)
        page = await browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=dsf,
                                is_mobile=mobile, has_touch=mobile, locale="zh-CN")
        await page.goto(_resolve_url(tour, tour_path), wait_until="networkidle")
        await page.wait_for_timeout(tour.get("boot_wait", 800))
        cdp = await page.context.new_cdp_session(page)

        async def _ack(sid):
            try:
                await cdp.send("Page.screencastFrameAck", {"sessionId": sid})
            except Exception:  # 浏览器关掉后还没发出去的确认，忽略
                pass

        def on_frame(p):
            f = frames_dir / f"{len(frames):05d}.jpg"
            f.write_bytes(base64.b64decode(p["data"]))
            # 用收到这一帧时的系统时间，和点击事件用同一个时钟（Chrome 自带的时间戳跟系统时钟差约 1 秒）
            frames.append((time.time(), f.name))
            asyncio.ensure_future(_ack(p["sessionId"]))

        cdp.on("Page.screencastFrame", on_frame)
        await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 92,
                                          "maxWidth": int(w * dsf), "maxHeight": int(h * dsf), "everyNthFrame": 1})
        await page.wait_for_timeout(1200)
        t0 = time.time()

        def now():
            return round(time.time() - t0, 3)

        did = []   # 上一个镜头之后做了哪些操作
        skipped = 0
        for step in tour["steps"]:
            try:
                if "click" in step:
                    if any(n in step["click"] for n in never):
                        print(f"  ! 拒绝点击（在 never_click 里）：{step['click']}")
                        continue
                    loc = page.locator(step["click"]).first
                    box = await loc.bounding_box(timeout=4000)
                    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                    try:   # 被点的东西上面写着什么：给写稿模型看，讲解才对得上实际操作
                        lab = " ".join(((await loc.inner_text(timeout=1500)) or "").split())[:20]
                    except Exception:
                        lab = ""
                    events.append({"t": now(), "type": "move", "x": cursor[0], "y": cursor[1]})
                    await page.wait_for_timeout(int(MOVE_SEC * 1000))
                    events.append({"t": now(), "type": "click", "x": x, "y": y, "label": lab})
                    await loc.click(timeout=4000)
                    cursor = [x, y]
                    did.append(f"点了「{lab}」" if lab else "点了一下")
                elif "key" in step:
                    if step["key"] in tour.get("never_key", []):
                        print(f"  ! 拒绝按键（在 never_key 里）：{step['key']}")
                        continue
                    events.append({"t": now(), "type": "key", "key": step["key"], "x": cursor[0], "y": cursor[1]})
                    await page.keyboard.press(step["key"])
                elif "scroll" in step:
                    # 平滑滚动：写选择器 = 把那个元素滚到画面中间（弹层里的滚动也行）；写数字 = 整页往下滚这么多像素
                    events.append({"t": now(), "type": "move", "x": cursor[0], "y": cursor[1]})
                    ev = {"t": now(), "t_end": None, "type": "scroll"}
                    if isinstance(step["scroll"], str):
                        await page.locator(step["scroll"]).first.evaluate(
                            "(e, b) => e.scrollIntoView({behavior: 'smooth', block: b})", step.get("block", "center"))
                    else:
                        await page.evaluate("(d) => window.scrollBy({top: d, behavior: 'smooth'})", step["scroll"])
                    await page.wait_for_timeout(step.get("ms", 1100))
                    ev["t_end"] = now()
                    events.append(ev)
                elif "type" in step:
                    loc = page.locator(step["type"]).first
                    try:  # 先滚到看得见，记下的框才和画面一致（fill 自己也会滚）
                        await loc.scroll_into_view_if_needed(timeout=4000)
                    except Exception:
                        pass
                    box, secret = await _field_info(loc, step["type"])
                    try:
                        is_select = (await loc.evaluate("e => e.tagName")) == "SELECT"
                    except Exception:
                        is_select = False
                    if is_select:
                        # 下拉框：点一下，再选中那一项（按值、按文字、按包含的文字依次试）
                        if box:
                            fx, fy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                            events.append({"t": now(), "type": "move", "x": cursor[0], "y": cursor[1]})
                            await page.wait_for_timeout(int(MOVE_SEC * 1000))
                            events.append({"t": now(), "type": "click", "x": fx, "y": fy, "for": "type"})
                            cursor = [fx, fy]
                        want = step["text"]
                        try:
                            await loc.select_option(value=want, timeout=2500)
                        except Exception:
                            try:
                                await loc.select_option(label=want, timeout=2500)
                            except Exception:
                                val = await loc.evaluate("(e, w) => { const o = [...e.options].find(o => o.text.includes(w)); return o ? o.value : null; }", want)
                                if val is None:
                                    raise RuntimeError(f"下拉框里没有带「{want}」的选项")
                                await loc.select_option(value=val, timeout=2500)
                        await page.wait_for_timeout(350)
                        did.append(f"在下拉框里选了「{want[:30]}」")
                        continue
                    if box and not step.get("fill"):
                        # 像人一样：先把鼠标移到输入框点一下，再一个字一个字打（剪辑时会自动加速）
                        fx = box["x"] + min(box["width"] * 0.3, 120)
                        fy = box["y"] + min(box["height"] / 2, 26)
                        events.append({"t": now(), "type": "move", "x": cursor[0], "y": cursor[1]})
                        await page.wait_for_timeout(int(MOVE_SEC * 1000))
                        events.append({"t": now(), "type": "click", "x": fx, "y": fy, "for": "type"})
                        try:
                            await loc.click(timeout=3000, position={"x": fx - box["x"], "y": fy - box["y"]})
                        except Exception:
                            pass
                        cursor = [fx, fy]
                        await page.wait_for_timeout(240)
                    ev = {"t": now(), "t_end": None, "type": "type"}
                    if box:
                        ev.update(x=box["x"] + box["width"] / 2, y=box["y"] + box["height"] / 2,
                                  box=[round(box["x"], 1), round(box["y"], 1), round(box["width"], 1), round(box["height"], 1)])
                    ev["text"] = "" if secret else step["text"][:60]
                    typed = False
                    if not step.get("fill"):
                        try:
                            await loc.fill("", timeout=4000)
                            per = max(28, min(105, 2600 / max(1, len(step["text"]))))   # 一个输入框最多打 2.6 秒左右
                            for ch in step["text"]:
                                await loc.press_sequentially(ch, timeout=3000)
                                await page.wait_for_timeout(int(per * _rnd.uniform(0.55, 1.5)))
                            typed = True
                        except Exception:
                            typed = False
                    if not typed:
                        await loc.fill(step["text"], timeout=4000)
                    ev["t_end"] = now()
                    events.append(ev)  # 填成功了才记（events 仍按开始时间排序）
                    did.append("输入了密码" if secret else f"输入了「{step['text'][:50]}」")
                elif "wait" in step:
                    await page.wait_for_timeout(step["wait"])
                elif "shot" in step:
                    f = shots_dir / f"{step['shot']}.png"
                    if step.get("clip"):
                        x, y, cw, ch = step["clip"]
                        await page.screenshot(path=str(f), clip={"x": x, "y": y, "width": cw, "height": ch})
                    else:
                        await page.screenshot(path=str(f))
                    text = " ".join((await page.evaluate("document.body.innerText"))[:600].split())
                    blocks = await collect_blocks(page)
                    events.append({"t": now(), "type": "shot", "name": step["shot"], "desc": step.get("desc", ""),
                                   "clip": step.get("clip"), "x": cursor[0], "y": cursor[1], "blocks": blocks})
                    meta.append({"name": step["shot"], "file": f.name, "desc": step.get("desc", ""), "page_text": text,
                                 "blocks": blocks, "did": did})
                    did = []
                    await page.wait_for_timeout(int(step.get("idle", IDLE_AFTER_SHOT) * 1000))
            except Exception as e:
                shown = {**step, "text": "***"} if "type" in step else step  # 输入的内容（可能是密码）不打印
                skipped += 1
                print(f"  ! 跳过一步 {shown}: {str(e).splitlines()[0]}")
        await page.wait_for_timeout(500)
        t_end = time.time()
        await cdp.send("Page.stopScreencast")
        await browser.close()

    # 帧时间戳 → 恒定 30fps 视频：在 30fps 的时间网格上，每格取「此刻最新到达的那一帧」，按顺序喂给 ffmpeg。
    # （不用 concat 的 duration：它会把短于 1/25 秒的帧拉长，画面越来越晚于鼠标事件）
    frames.sort()
    n_out = int((t_end - t0) * 30) + 1
    ts_list = [ts for ts, _ in frames]
    import bisect
    proc = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", "30", "-c:v", "mjpeg",
                             "-i", "-", "-vf", f"scale={int(w * dsf) // 2 * 2}:{int(h * dsf) // 2 * 2}:flags=lanczos,format=yuv420p",
                             "-c:v", "libx264", "-crf", "16", "-preset", "medium", "-r", "30", "rec.mp4"], cwd=rec, stdin=subprocess.PIPE)
    cache = {}
    for kf in range(n_out):
        t = t0 + kf / 30
        i = max(0, bisect.bisect_right(ts_list, t) - 1)
        name = frames[i][1]
        if name not in cache:
            cache.clear()
            cache[name] = (frames_dir / name).read_bytes()
        proc.stdin.write(cache[name])
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg 合录屏失败")
    shutil.rmtree(frames_dir)
    if skipped:
        print(f"  !! 有 {skipped} 步没做成（上面的「跳过一步」）。页面和 tour 对不上，成片会讲错，先修 tour 再出片。")
    (rec / "events.json").write_text(json.dumps({"viewport": [w, h], "duration": round(t_end - t0, 3),
                                                 "events": events}, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "shots.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  录屏 {t_end - t0:.1f} 秒，原始帧 {len(frames)} 张，事件 {len(events)} 个 -> {rec}")
    return tour, meta
