"""把录屏事件变成逐帧的镜头、鼠标、字幕数据，交给 Remotion 的 Demo 合成。

镜头规则照 CursorCam（github.com/Avijit07x/cursorcam，src/camera/plan.ts）的公开算法移植：
- 只在点击、打字、指定了 zoom 的悬停时推近；推近倍数按目标框大小算（框太大就不推，最多 2 倍）；
- 2 秒内、同一片区域的下一步操作并进同一个镜头，不来回推拉；
- 镜头用临界阻尼平滑（位置 0.3 秒、缩放 0.36 秒，缩放在对数空间里插值），不会跳；
- 滚动时回到全景；翻页、跳过等待处硬切。
我们自己加的一条（针对用户 11-29 说的「无意义运镜」）：点了就翻页的点击不推近，镜头留在全景，只靠鼠标和点击波纹表现。

用法：python demo/plan.py out/demo/<名字> <版本名> [--no-zoom] [--max-zoom 2]
"""
import argparse, json, math, shutil
from pathlib import Path

FPS = 30
MIN_ZOOM, PAD, LEAD, JOIN_GAP, ZOOM_OUT = 1.3, 120, 0.9, 2.0, 0.3
DEAD_ZONE, ZOOMED = 0.7, 1.05
STEP = 1 / 120
MOVE_S, ZOOM_S = 0.3, 0.36
RIPPLE = 0.45
NAV_KEEP = 0.10       # 翻页：点击后留 0.1 秒，再硬切到新页面加载好
ACT_SEC = 4.6


def smooth_damp(cur, target, vel, st, dt):
    omega = 2 / st
    x = omega * dt
    decay = 1 / (1 + x + 0.48 * x * x + 0.235 * x * x * x)
    change = cur - target
    temp = (vel + omega * change) * dt
    return target + (change + temp) * decay, (vel - omega * temp) * decay


def zoom_for(r, vw, vh, max_zoom):
    fit = min(vw / (r[2] + 2 * PAD), vh / (r[3] + 2 * PAD))
    return 1.0 if fit < MIN_ZOOM else min(fit, max_zoom)


def union(a, b):
    x, y = min(a[0], b[0]), min(a[1], b[1])
    return [x, y, max(a[0] + a[2], b[0] + b[2]) - x, max(a[1] + a[3], b[1] + b[3]) - y]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("take"); ap.add_argument("version")
    ap.add_argument("--no-zoom", action="store_true"); ap.add_argument("--max-zoom", type=float, default=2.0)
    ap.add_argument("--nav-zoom", action="store_true", help="翻页的点击也推近（CursorCam 原样）")
    ap.add_argument("--format", default="landscape"); ap.add_argument("--bg", default="paper")
    ap.add_argument("--captions", default="acts", help="none / acts")
    ap.add_argument("--end", default="")
    ap.add_argument("--url", default="")
    ap.add_argument("--min-zoom", type=float, default=1.0, help="镜头最少放大多少倍（竖屏用 1.6，镜头常驻并跟着鼠标走）")
    ap.add_argument("--aspect", type=float, default=0, help="镜头取景框的高宽比，默认和页面一样")
    a = ap.parse_args()

    take = Path(a.take)
    data = json.loads((take / "events.json").read_text(encoding="utf-8"))
    vw, vh = data["viewport"]; dur = data["duration"]; ev = data["events"]
    aspect = a.aspect or vh / vw

    # ---------- 要剪掉的段：翻页加载、跳过的等待 ----------
    cuts_out, pills = [], []
    clicks = [e for e in ev if e["type"] == "click"]
    nav_loads = [e for e in ev if e["type"] == "nav"]
    for n in nav_loads:
        st = max([c["t"] for c in clicks if c["t"] <= n["t_start"] + 0.01] or [n["t_start"]])
        cuts_out.append((st + NAV_KEEP, n["t"]))
    cs = None
    for e in ev:
        if e["type"] == "cut" and e["phase"] == "start":
            cs = e["t"]
        elif e["type"] == "cut" and e["phase"] == "end" and cs is not None:
            cuts_out.append((cs, e["t"])); pills.append((e["t"], e["label"])); cs = None
    cuts_out.sort()
    merged = []
    for s, t in cuts_out:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], t))
        else:
            merged.append((s, t))
    keep, last = [], 0.0
    for s, t in merged:
        if s > last:
            keep.append((last, s))
        last = max(last, t)
    keep.append((last, dur))
    hard_cuts = [t for _, t in merged]   # 源时间：这些时刻镜头直接重置

    # ---------- 镜头焦点（CursorCam collectFocuses） ----------
    nav_click_ts = set()
    for n in nav_loads:
        cands = [c["t"] for c in clicks if c["t"] <= n["t_start"] + 0.01 and n["t_start"] - c["t"] < 1.2]
        if cands:
            nav_click_ts.add(max(cands))
    focuses, step, step_zoom, typing, step_focus = [], -1, None, None, []
    for e in ev:
        ty = e["type"]
        if ty == "step":
            if e["phase"] == "start":
                step, step_zoom, step_focus = e["index"], e.get("zoom"), []
            else:
                for f in step_focus:
                    if f["holds"]:
                        f["until"] = max(f["until"], e["t"])
        elif ty in ("click", "select"):
            if ty == "click" and e["t"] in nav_click_ts and not a.nav_zoom:
                continue
            if any(f["t"] == e["t"] for f in focuses):
                continue
            f = {"step": step, "t": e["t"], "until": e["t"], "rect": e["target"], "zoom": step_zoom, "holds": False}
            focuses.append(f); step_focus.append(f)
        elif ty == "hover" and isinstance(e.get("zoom"), (int, float)):
            f = {"step": step, "t": e["t"], "until": e["t"], "rect": e["target"], "zoom": e["zoom"], "holds": True}
            focuses.append(f); step_focus.append(f)
        elif ty == "typing":
            if e["phase"] == "start":
                typing = (e["t"], e["target"])
            elif typing:
                # 打字前那次点击已经算了一个焦点：并进来
                focuses[:] = [f for f in focuses if not (f["step"] == step and f["rect"] == typing[1] and not f["holds"])]
                f = {"step": step, "t": typing[0], "until": e["t"], "rect": typing[1], "zoom": step_zoom, "holds": False}
                focuses.append(f); step_focus.append(f); typing = None
    focuses.sort(key=lambda f: f["t"])

    def scene_of(t):
        return sum(1 for c in hard_cuts if c <= t)

    def scene_end(t):
        return next((c for c in hard_cuts if c > t), 1e9)

    shots, open_shot, open_scene, open_step = [], None, -1, -1
    if not a.no_zoom:
        for f in focuses:
            sc = scene_of(f["t"]); prev = open_shot if sc == open_scene else None
            same_step = f["step"] >= 0 and f["step"] == open_step; open_step = f["step"]
            z = f["zoom"] if isinstance(f["zoom"], (int, float)) else (1.0 if f["zoom"] is False else zoom_for(f["rect"], vw, vh, a.max_zoom))
            if z <= 1.0:
                open_shot = None
                continue
            end = min(f["until"], scene_end(f["t"]))
            joined = None
            if prev and (same_step or f["t"] - prev["last"] <= JOIN_GAP):
                r = union(prev["rect"], f["rect"])
                if r == prev["rect"]:   # 新目标就在当前镜头框里（比如依次指四张卡片）：镜头不动，只跟着鼠标平移
                    joined = {**prev, "last": max(prev["last"], f["until"]), "end": max(prev["end"], end)}
                elif r[2] <= vw / prev["zoom"] and r[3] <= vh / prev["zoom"]:
                    fit = zoom_for(r, vw, vh, max(prev["zoom"], z))
                    jz = min(prev["zoom"], z, fit)
                    if jz > 1.0:
                        joined = {**prev, "last": max(prev["last"], f["until"]), "end": max(prev["end"], end), "rect": r, "zoom": jz}
            if joined:
                shots[-1] = joined; open_shot = joined
                continue
            start = min(max(f["t"] - LEAD, prev["last"] + ZOOM_OUT), f["t"]) if prev else f["t"] - LEAD
            open_shot = {"start": start, "first": f["t"], "last": f["until"], "end": end, "rect": f["rect"], "zoom": z}
            open_scene = sc
            shots.append(open_shot)

    # ---------- 鼠标轨迹 ----------
    cur = [(e["t"], e["x"], e["y"]) for e in ev if e["type"] == "cursor"]
    presses = []
    down = None
    for e in ev:
        if e["type"] == "button":
            if e["phase"] == "down":
                down = e["t"]
            elif down is not None:
                presses.append((down, e["t"])); down = None
    import bisect
    cts = [c[0] for c in cur]

    def cursor_at(t):
        i = bisect.bisect_right(cts, t) - 1
        if i < 0:
            return cur[0][1], cur[0][2]
        c = cur[i]
        if i + 1 < len(cur) and cur[i + 1][0] - c[0] < 0.06:
            n = cur[i + 1]; k = (t - c[0]) / (n[0] - c[0])
            return c[1] + (n[1] - c[1]) * k, c[2] + (n[2] - c[2]) * k
        return c[1], c[2]

    scrolls, ss = [], None
    for e in ev:
        if e["type"] == "scroll":
            if e["phase"] == "start":
                ss = e["t"]
            elif ss is not None:
                scrolls.append((ss, e["t"])); ss = None

    def target_at(t):
        if a.min_zoom > 1.0:   # 竖屏：镜头常驻放大，任何时候都跟着鼠标（死区 0.7）
            cx, cy, z = target_wide(t)
            z = max(a.min_zoom, z)
            px, py = cursor_at(t)
            rx, ry = vw / z / 2 * DEAD_ZONE, vw / z * aspect / 2 * DEAD_ZONE
            cx = px - rx if px > cx + rx else px + rx if px < cx - rx else cx
            cy = py - ry if py > cy + ry else py + ry if py < cy - ry else cy
            return cx, cy, z
        return target_wide(t)

    def target_wide(t):
        wide = (vw / 2, vh / 2, 1.0)
        if any(s <= t <= e for s, e in scrolls):
            return wide
        sh = next((s for s in shots if s["start"] <= t <= s["end"]), None)
        if not sh:
            return wide
        cx, cy = sh["rect"][0] + sh["rect"][2] / 2, sh["rect"][1] + sh["rect"][3] / 2
        if sh["first"] <= t <= sh["last"] and sh["zoom"] > ZOOMED:
            px, py = cursor_at(t)
            rx, ry = vw / sh["zoom"] / 2 * DEAD_ZONE, vh / sh["zoom"] / 2 * DEAD_ZONE
            cx = px - rx if px > cx + rx else px + rx if px < cx - rx else cx
            cy = py - ry if py > cy + ry else py + ry if py < cy - ry else cy
        return cx, cy, sh["zoom"]

    # 临界阻尼，120Hz
    states, st, vel, ci = [], None, [0, 0, 0], 0
    t = 0.0
    while t <= dur + STEP:
        tg = target_at(t)
        cut = ci < len(hard_cuts) and hard_cuts[ci] <= t
        while ci < len(hard_cuts) and hard_cuts[ci] <= t:
            ci += 1
        if st is None or cut:
            st = list(tg); vel = [0, 0, 0]
        else:
            x, vel[0] = smooth_damp(st[0], tg[0], vel[0], MOVE_S, STEP)
            y, vel[1] = smooth_damp(st[1], tg[1], vel[1], MOVE_S, STEP)
            lz, vel[2] = smooth_damp(math.log(st[2]), math.log(tg[2]), vel[2], ZOOM_S, STEP)
            st = [x, y, math.exp(lz)]
        states.append(tuple(st))
        t += STEP

    def cam_at(t):
        i = min(len(states) - 1, max(0, int(t / STEP)))
        x, y, z = states[i]
        z = max(1.0, z)
        w = vw / z
        h = min(vh, w * aspect)
        left = min(max(x - w / 2, 0), vw - w)
        top = min(max(y - h / 2, 0), vh - h)
        return round(left + w / 2, 2), round(top + h / 2, 2), round(z, 4)

    acts = [(e["t"], e["text"], e.get("sub", "")) for e in ev if e["type"] == "act"]
    toasts = [(e["t"], e["text"]) for e in ev if e["type"] == "toast"]

    # ---------- 输出逐帧数据 ----------
    frames, segs, out_t = [], [], 0
    for s, e in keep:
        n = int(round((e - s) * FPS))
        if n <= 0:
            continue
        segs.append({"from": out_t, "dur": n, "src": round(s * FPS)})
        for k in range(n):
            ts = s + k / FPS
            x, y = cursor_at(ts)
            cx, cy, z = cam_at(ts)
            rip = [[round(c["x"], 1), round(c["y"], 1), round((ts - c["t"]) / RIPPLE, 3)] for c in clicks if 0 <= ts - c["t"] < RIPPLE]
            pressed = any(d <= ts <= u for d, u in presses)
            act = next(((at, tx, sb) for at, tx, sb in reversed(acts) if at <= ts), None)
            fr = {"s": round(ts, 3), "c": [cx, cy, z], "m": [round(x, 1), round(y, 1), 1 if pressed else 0]}
            if rip:
                fr["r"] = rip
            if act and a.captions != "none":
                fr["a"] = [act[1], act[2], round(ts - act[0], 3)]
            frames.append(fr)
        out_t += n
    # 跳过等待之后的小提示条，按输出时间放
    src2out = []
    for sg in segs:
        src2out.append((sg["src"] / FPS, sg["from"]))
    pill_out = []
    for pt, label in pills:
        o = next((fo for so, fo in src2out if abs(so - pt) < 0.05), None)
        if o is not None:
            pill_out.append({"from": o, "label": label})
    toast_out = []
    for tt, label in toasts:
        o = next((sg["from"] + int((tt - sg["src"] / FPS) * FPS) for sg in segs if sg["src"] / FPS <= tt < sg["src"] / FPS + sg["dur"] / FPS), None)
        if o is not None:
            toast_out.append({"from": o, "label": label})

    end_frames = int(2.8 * FPS) if a.end else 0
    slug = f"demo-{take.name}"
    pub = Path(__file__).resolve().parent.parent / "remotion" / "public" / slug
    pub.mkdir(parents=True, exist_ok=True)
    if not (pub / "rec.mp4").exists() or (pub / "rec.mp4").stat().st_size != (take / "rec.mp4").stat().st_size:
        shutil.copy(take / "rec.mp4", pub / "rec.mp4")
    W, H = (1920, 1080) if a.format == "landscape" else (1080, 1920)
    props = {"slug": slug, "viewport": [vw, vh], "frames": frames, "segs": segs, "pills": pill_out, "toasts": toast_out,
             "format": a.format, "bg": a.bg, "captions": a.captions, "end": a.end, "endFrames": end_frames, "url": a.url,
             "width": W, "height": H, "fps": FPS, "aspect": aspect, "durationInFrames": len(frames) + end_frames}
    out = take / f"props_{a.version}.json"
    out.write_text(json.dumps(props, ensure_ascii=False), encoding="utf-8")
    print(f"{a.version}: {len(frames) / FPS:.1f} 秒（原始 {dur:.1f}），推近镜头 {len(shots)} 个，硬切 {len(hard_cuts)} 处 -> {out}")
    for sh in shots:
        print(f"   推近 {sh['start']:.1f}–{sh['end']:.1f}s ×{sh['zoom']:.2f}")


if __name__ == "__main__":
    main()
