"""第 4 步（剪辑版，默认）：把真实录屏剪成一条「像人剪出来的」竖屏讲解视频，交给 Remotion 渲染。

和旧版（remotion_build.py：一个版式从头放到尾）的区别，都是通用规则，不用每条片子手调：
  - 剪掉空等：录屏里没有动作、画面也没变的时间全部剪掉；操作（点击、打字、滚动）太长就加速。
  - 画面先走、人声后到：每段开头先看到操作，再听到讲解。
  - 两种景别：全景（看到整个屏幕）和特写（卡片变高、推到正在讲的那一块，字能看清）。
    翻页用硬切，同一页里用推近；特写里内容放不下就慢慢平移。
  - 镜头永远在动：任何停留都带一点很慢的推进（约每秒 0.6%），不会出现一动不动的画面。
  - 特写对准哪里：点击位置、打字的输入框、稿子里每句话标的区块（record.py 采集、写稿模型选）、tour 里的 clip。
  - 字幕一次一小句、不带标点，按配音里的停顿对时间；关键词换强调色。
  - 开场大字、章节小标题、分段进度条、片尾卡；背景音乐在人说话时自动压低。

镜头和声音的数值参考了两个开源剪辑技能的公开规则（video-shotcraft，Apache-2.0；video-talkcraft 只借鉴思路，
代码和文字都是自己写的），见 vendor/ref 和 docs/剪辑规范.md。
"""
import json
import math
import random
import re
import shutil
import struct
import subprocess
import wave
from pathlib import Path

from fabu.remotion_build import CHROME, FPS, RDIR, add_click_sfx, srt_time

ROOT = Path(__file__).resolve().parent.parent
PAPER_RGB = (244, 238, 226)

# ---- 版式（1080×1920；抖音/小红书底部约 320px 会被平台界面盖住，右边缘是点赞栏） ----
STAGE_CX, STAGE_CY = 540, 878
TIGHT_W, TIGHT_H = 1020, 1056      # 特写时录屏画面最多占多大（不含窗口标题栏）
MIN_H = 800                        # 特写卡片最矮多高（太矮了卡片外面会显得空，章节标题也会跟着乱跳）
CAP_Y = 1486                       # 字幕顶边
BAR_H = 44                         # 桌面录屏外面包的窗口标题栏
MOVE_SEC = 0.78                    # record.py 里鼠标移动一次的时长
INTRO, OUTRO = 1.6, 2.3            # 开场大字、片尾卡（秒）
PUSH = 0.5                         # 推近 / 拉远用多久
DRIFT = 0.009                      # 特写停留时每秒缓慢推进的比例
DRIFT_WIDE = 0.014                 # 全景停留时推得明显一些（最多推到 1.16 倍）
MIN_REFRAME = 1.5                  # 两次换特写之间至少隔多久
LONG_HOLD = 4.4                    # 同一个特写超过这么久，中途加一次跳切


# ------------------------------------------------------------------ 录屏分析
def frame_changes(rec_mp4):
    """每一帧相对上一帧变了多少（0–1）。只返回有变化的帧 [(秒, 分数)]，结果缓存在 rec/changes.json。"""
    rec_mp4 = Path(rec_mp4)
    cache = rec_mp4.with_name("changes.json")
    stamp = int(rec_mp4.stat().st_mtime)
    if cache.exists():
        d = json.loads(cache.read_text(encoding="utf-8"))
        if d.get("stamp") == stamp:
            return [tuple(x) for x in d["changes"]]
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(rec_mp4), "-vf",
         "scale=320:-1,select='gt(scene,0.012)',metadata=print:file=-", "-an", "-f", "null", "-"],
        capture_output=True, text=True).stdout
    ch, t = [], None
    for line in out.splitlines():
        m = re.search(r"pts_time:([\d.]+)", line)
        if m:
            t = float(m.group(1))
        m = re.search(r"scene_score=([\d.]+)", line)
        if m and t is not None:
            ch.append((round(t, 3), round(float(m.group(1)), 4)))
    cache.write_text(json.dumps({"stamp": stamp, "changes": ch}), encoding="utf-8")
    return ch


ACT = ("move", "click", "key", "type", "scroll")


def _ev_span(e):
    t = e["t"]
    if e["type"] == "move":
        return [t - 0.05, t + MOVE_SEC + 0.05]
    if e["type"] == "click":
        return [t - 0.1, t + 0.45]
    if e["type"] in ("type", "scroll"):
        return [t - 0.15, e.get("t_end", t + 0.8) + 0.25]
    return [t - 0.1, t + 0.6]


def page_cut_after(t, changes, limit=2.5, thr=0.1):
    """点击之后画面第一次明显变化的时刻（翻页、弹层、切换标签）。没有就返回 None。"""
    for ct, sc in changes:
        if t + 0.02 < ct <= t + limit and sc >= thr:
            return ct, sc
    return None


def mark_page_cuts(events, changes):
    """给每个点击标上它引起的翻页时刻 e["_pc"] = (秒, 分数) 或 None。
    为了打字而点输入框的那一下不算（它后面的画面变化是页面滚动和光标，不是翻页）。"""
    evs = sorted([e for e in events if e["type"] in ACT], key=lambda e: e["t"])
    for i, e in enumerate(evs):
        e["_pc"] = None
        if e["type"] != "click":
            continue
        nxt = evs[i + 1] if i + 1 < len(evs) else None
        if e.get("for") == "type" or (nxt and nxt["type"] == "type" and nxt["t"] - e["t"] < 1.2):
            continue
        limit = min(2.5, (nxt["t"] - e["t"] + 0.6) if nxt else 2.5)   # 不把下一个操作引起的变化算到这次点击头上
        e["_pc"] = page_cut_after(e["t"], changes, limit=limit)


def plan_footage(events, changes, rec_dur, used):
    """给每个用到的镜头分一截录屏。段落分界放在「翻到这一页的那一帧」：
      pre  翻到这页之后、截图之前的操作（去掉空等）
      post 截图之后的画面（原速，放不完就定格）
      exit 离开这一页之前的操作（打字、点按钮），接在这一段末尾；它的最后一下点击正好接上下一段的翻页
    中间如果隔着稿子没讲的页面，那些页面上的操作直接不要。"""
    shots = [e for e in events if e["type"] == "shot"]
    acts = sorted([e for e in events if e["type"] in ACT], key=lambda e: e["t"])
    us = sorted([s for s in shots if s["name"] in used], key=lambda s: s["t"])

    def spans(t0, t1):
        out = []
        for a in acts:
            if t0 <= a["t"] <= t1:
                sp = _ev_span(a)
                end, cap = sp[1], sp[1] + 3.0
                if a["type"] == "click":
                    pc = a.get("_pc")
                    if pc:
                        end = max(end, pc[0] + 0.3)
                for ct, _sc in changes:              # 操作引起的画面变化（滚动、展开）跟到停下来
                    if end - 0.05 <= ct <= min(end + 0.4, cap):
                        end = ct + 0.25
                out.append([max(t0, sp[0]), min(end, t1)])
        out.sort()
        merged = []
        for x, y in out:
            if y <= x:
                continue
            if merged and x - merged[-1][1] < 0.45:
                merged[-1][1] = max(merged[-1][1], y)
            else:
                merged.append([x, y])
        return [[round(x, 3), round(y, 3)] for x, y in merged]

    plan, starts, exits, on_cut = {}, [], [], []
    for i, s in enumerate(us):
        if i == 0:
            starts.append(0.0)
            on_cut.append(False)
            continue
        prev_t = us[i - 1]["t"]
        cuts = []
        for a in acts:
            if a["type"] == "click" and prev_t < a["t"] <= s["t"]:
                pc = a.get("_pc")
                if pc and pc[0] <= s["t"] + 0.3:
                    cuts.append(pc[0])
        first = [a["t"] for a in acts if prev_t < a["t"] <= s["t"]]
        if cuts:
            starts.append(cuts[-1] - 0.02)
            on_cut.append(True)
            exits.append(spans(min(first) - 0.25, cuts[-1] - 0.03) if len(cuts) == 1 else [])
        else:
            starts.append(max(0.0, min(first) - 0.25) if first else s["t"] - 0.3)
            on_cut.append(False)
            exits.append([])
    exits.append([])
    tail = [a["t"] for a in acts if us and a["t"] > us[-1]["t"]]
    end_all = (min(tail) - 0.1) if tail else rec_dur
    for i, s in enumerate(us):
        st = starts[i]
        pre = spans(st, s["t"] + 0.2)
        if on_cut[i]:                                 # 新页面刚出现的那几帧要放
            pre = ([[round(st, 3), round(st + 0.45, 3)]] + pre) if not pre or pre[0][0] > st + 0.45 else [[round(st, 3), pre[0][1]]] + pre[1:]
        after = [a["t"] for a in acts if a["t"] > s["t"]]
        post_end = (min(after) - 0.3) if after else end_all
        if i + 1 < len(us):
            post_end = min(post_end, starts[i + 1])
        post0 = max(s["t"] - 0.25, pre[-1][1]) if pre else (0.0 if i == 0 else s["t"] - 0.25)
        plan[s["name"]] = {"start": st, "on_cut": on_cut[i], "pre": pre, "post": [round(post0, 3), round(max(post_end, post0 + 0.2), 3)],
                           "exit": exits[i], "shot_t": s["t"], "clip": s.get("clip"), "blocks": s.get("blocks") or []}
    return plan


# ------------------------------------------------------------------ 配音整轨 + 字幕分块
def _tempo(path, tempo):
    if abs(tempo - 1) < 0.005:
        return Path(path)
    dst = Path(path).with_suffix(f".t{int(round(tempo * 100))}.wav")
    if not dst.exists() or dst.stat().st_mtime < Path(path).stat().st_mtime:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(path), "-af", f"atempo={tempo}",
                        "-ar", "24000", "-ac", "1", str(dst)], check=True)
    return dst


def _read(path):
    with wave.open(str(path), "rb") as w:
        n, rate = w.getnframes(), w.getframerate()
        return w.readframes(n), n / rate, rate


def _pauses(data, rate):
    """这句配音里的停顿：[(中点秒, 时长秒)]。"""
    n = len(data) // 2
    samp = struct.unpack(f"<{n}h", data)
    hop = rate // 100
    rms = [math.sqrt(sum(v * v for v in samp[i:i + hop]) / hop) for i in range(0, n - hop, hop)]
    if not rms:
        return []
    thr = max(110, 0.07 * sorted(rms)[int(len(rms) * 0.9)])
    out, run = [], None
    for i, v in enumerate(rms + [1e9]):
        if v < thr:
            run = i if run is None else run
        elif run is not None:
            if i - run >= 5 and run > 3 and i < len(rms) - 3:
                out.append(((run + i) / 200, (i - run) / 100))
            run = None
    return out


PUNCT = "，。！？、：；,.!?:;「」『』“”\"'（）() "


def _units(s):
    u = 0.0
    for c in s:
        if c in PUNCT:
            continue
        u += 1.0 if (ord(c) > 127 or c.isdigit()) else 0.36
    return u


def _legal_break(s, i):
    a, b = s[i - 1], s[i]
    if a.isascii() and b.isascii() and (a.isalnum() or a in "./") and (b.isalnum() or b in "./"):
        return False
    return b not in "，。！？、：；）」』”"


def _mid_split(p, max_u):
    """太长的一截从靠近中间、读起来不别扭的地方断开。"""
    out = []
    while _units(p) > max_u:
        n = 2 if _units(p) <= max_u * 2 else math.ceil(_units(p) / max_u)
        half = _units(p) / n
        best, cost, acc = None, 1e9, 0.0
        for i in range(1, len(p)):
            acc += _units(p[i - 1])
            if not _legal_break(p, i) or acc > max_u:
                continue
            c = abs(acc - half) + (0 if p[i - 1] in "，、：；的了" or p[i] in "和就再也把在用" else 3.0)
            if c < cost:
                best, cost = i, c
        if best is None:
            break
        out.append(p[:best])
        p = p[best:]
    out.append(p)
    return out


def split_chunks(text, max_u=16.0):
    """一句话切成几小块字幕：先按逗号、冒号切；顿号列举尽量留在同一块；短尾巴并到前一块；太长的从中间断。"""
    text = re.sub(r"(?<=\d)[:：](?=\d)", "∶", text)       # 07:40 这种时间里的冒号不是断句的地方
    clauses = [c for c in re.split(r"(?<=[，；：,;:])", text) if c.strip()]
    out = []
    for c in clauses:
        if _units(c) <= max_u:
            out.append(c)
            continue
        items = [x for x in re.split(r"(?<=、)", c) if x.strip()]
        if len(items) > 1:                              # 列举太长：按顿号分成差不多长的几行
            rows = math.ceil(_units(c) / max_u)
            per, cur = _units(c) / rows, ""
            for it in items:
                if cur and _units(cur) + _units(it) > max(per + 1.5, 0) and _units(cur) >= per * 0.6:
                    out.append(cur)
                    cur = it
                else:
                    cur += it
            if cur:
                out.append(cur)
        else:
            out.extend(_mid_split(c, max_u))
    merged = []
    for c in out:
        prev = merged[-1] if merged else None
        if prev and not prev.rstrip().endswith(("：", ":")) and _units(prev) + _units(c) <= max_u - 1                 and (_units(c) < 4.5 or _units(prev) < 4.5 or _units(prev) + _units(c) <= 10.5):
            merged[-1] += c
        else:
            merged.append(c)
    final = []
    for c in merged:
        final.extend(_mid_split(c, max_u))
    return [c.replace("∶", ":") for c in final]


def mark_keywords(text, keywords):
    """把一小块字幕拆成 [{t, k}]，k=True 的是要强调的词。一块最多强调一处，多了等于没强调。"""
    hit = None
    for kw in sorted(set(keywords), key=len, reverse=True):
        m = re.search(re.escape(kw), text)
        if m and (hit is None or m.start() < hit[0]):
            hit = (m.start(), m.end())
    if not hit:
        return [{"t": text, "k": False}]
    a, b = hit
    return [p for p in ({"t": text[:a], "k": False}, {"t": text[a:b], "k": True}, {"t": text[b:], "k": False}) if p["t"]]


def build_narration(plan, leads, tails, dst, tempo, keywords):
    """拼整轨配音。返回 段列表（每句的时间）、字幕块、总时长。"""
    rate = 24000
    out, t, segs, caps = [], 0.0, [], []

    def sil(sec):
        out.append(b"\x00\x00" * int(rate * sec))
        return int(rate * sec) / rate

    rnd = random.Random(11)
    for si, seg in enumerate(plan):
        s0 = t
        t += sil(leads[si])
        lines = []
        for li, ln in enumerate(seg["lines"]):
            data, dur, _ = _read(_tempo(ln["file"], tempo))
            out.append(data)
            chunks = split_chunks(ln["text"])
            total = sum(_units(c) + 0.5 for c in chunks)
            est, acc = [], 0.0
            for c in chunks[:-1]:
                acc += _units(c) + 0.5
                est.append(dur * acc / total)
            pauses, used, cuts = _pauses(data, rate), set(), []
            for e in est:                               # 估出来的断点吸附到最近的停顿上
                cand = [(abs(p[0] - e), j) for j, p in enumerate(pauses) if j not in used and abs(p[0] - e) < 0.32]
                if cand:
                    j = min(cand)[1]
                    used.add(j)
                    cuts.append(pauses[j][0])
                else:
                    cuts.append(e)
            edges = [0.0] + sorted(cuts) + [dur]
            spans, c0 = [], 0
            for ci, c in enumerate(chunks):
                spans.append([c0, c0 + len(c), round(t + edges[ci], 3), round(t + edges[ci + 1], 3)])
                c0 += len(c)
            for ci, c in enumerate(chunks):
                show = re.sub(r"[，。、；：,.;:]+$", "", c.strip())
                show = re.sub(r"[，、；]|：(?!\d)", " ", show)
                caps.append({"start": round(t + edges[ci], 3), "end": round(t + edges[ci + 1], 3), "seg": si,
                             "parts": mark_keywords(show, keywords)})
            lines.append({"text": ln["text"], "start": round(t, 3), "end": round(t + dur, 3), "spans": spans})
            t += dur
            if li < len(seg["lines"]) - 1:
                t += sil((0.34 if ln["text"].endswith(("？", "！", "?", "!")) else 0.24) + rnd.uniform(-0.03, 0.04))
        t += sil(tails[si])
        segs.append({"shot": seg["shot"], "start": round(s0, 3), "end": round(t, 3), "lines": lines})
    t += sil(OUTRO + 0.5)
    with wave.open(str(dst), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(out))
    return segs, caps, t


def char_time(line, idx):
    """这句话里第 idx 个字大约在什么时候说出来（按字幕小块的真实时间，块内按字数摊）。"""
    for c0, c1, t0, t1 in line.get("spans") or []:
        if c0 <= idx < c1:
            seg = line["text"][c0:c1]
            u_all = max(0.5, _units(seg))
            return t0 + (t1 - t0) * _units(line["text"][c0:idx]) / u_all
    return line["start"] + (line["end"] - line["start"]) * idx / max(1, len(line["text"]))


GENERIC_NAMES = {"全部", "任务", "新建", "我的", "首页", "返回", "更多", "确定", "取消", "设置", "说明", "状态"}


def block_name(bl):
    """区块在画面上叫什么：取区块文字的第一截（卡片标题、按钮上的字）。太长、太短、太泛的不算名字。"""
    txt = (bl.get("text") or "").strip()
    if bl.get("tag") in ("nav", "image", "text") or not txt:
        return None
    txt = re.sub(r"^[＋+#·\-–—>›→•●○\s]+", "", txt)        # 「＋ 新建任务」这种前面的符号不算名字
    if not txt:
        return None
    first = re.split(r"\s+", txt)[0]
    first = re.sub(r"^[＋+#\d.·\-–—>›→]+", "", first).strip("：:，,。.")
    first = re.sub(r"\.(pdf|pptx?|docx?|xlsx?|png|jpe?g|md|txt|zip)$", "", first, flags=re.I)   # 口播不念扩展名
    n = len(re.sub(r"[^一-鿿A-Za-z0-9]", "", first))
    if n < 2 or n > 10 or (n < 3 and bl.get("tag") != "button"):
        return None
    if first in GENERIC_NAMES:
        return None
    return first


ENUM_HEAD = re.compile(r"^(?:[一二三四五六七八九十]|[A-Da-d]|\d{1,2}[:：]\d{2}|\d+)[、.．:：)）\s]+")


def block_names(bl):
    """一个区块能被口播叫到的几种说法：标题（block_name），再加上选项、按钮里的短句
    （去掉「一」「A.」「07:40」这类序号后，按标点切出来的 3–10 字小句，比如「去了再说」）。"""
    out = []
    nm = block_name(bl)
    if nm:
        out.append(nm)
    if bl.get("tag") in ("button", "field", "card", "li", "label", "option"):
        txt = ENUM_HEAD.sub("", (bl.get("text") or "").strip())
        for cl in re.split(r"[，,。.！!？?；;、\s「」“”\"'（）()…]+", txt):
            n = len(re.sub(r"[^一-鿿A-Za-z0-9]", "", cl))
            if 3 <= n <= 10 and cl not in GENERIC_NAMES and cl not in out:
                out.append(cl)
    return out[:4]


STOP_GRAMS = {"可以", "这里", "一个", "就是", "我们", "你们", "然后", "直接", "不用", "如果", "时候", "这个", "那个", "什么", "已经"}


def page_overlap(sentence, page_text):
    """这句话里的词有多少在画面文字里出现（按相邻两个汉字算）。很低说明说的东西画面上没有。"""
    hz = re.sub(r"[^一-鿿]", "", sentence)
    grams = {hz[i:i + 2] for i in range(len(hz) - 1)} - STOP_GRAMS
    if not grams:
        return 1.0
    return sum(1 for g in grams if g in page_text) / len(grams)


# ------------------------------------------------------------------ 主流程
def build_props(tour, script, plan, out_dir):
    out_dir = Path(out_dir)
    rec = json.loads((out_dir / "rec" / "events.json").read_text(encoding="utf-8"))
    vw, vh = rec["viewport"]
    events = rec["events"]
    slug = out_dir.name
    pub = RDIR / "public" / slug
    if pub.exists():
        shutil.rmtree(pub)
    pub.mkdir(parents=True)
    shutil.copy2(out_dir / "rec" / "rec.mp4", pub / "rec.mp4")
    changes = frame_changes(out_dir / "rec" / "rec.mp4")
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width",
                            "-of", "csv=p=0", str(pub / "rec.mp4")], capture_output=True, text=True).stdout.strip()
    dsf = (int(probe) / vw) if probe else 1.5            # 录屏清晰度倍数

    tour_shots = {s["shot"]: s for s in tour.get("steps", []) if "shot" in s}
    shot_meta = {}
    sj = out_dir / "shots.json"
    if sj.exists():
        for s in json.loads(sj.read_text(encoding="utf-8")):
            shot_meta[s["name"]] = s
    used = [sg["shot"] for sg in script["segments"]]
    mark_page_cuts(events, changes)
    foot = plan_footage(events, changes, rec["duration"], set(used))

    # ---- 景别 ----
    phone = vh > vw * 1.3
    bar = 0 if phone else BAR_H
    tight_h = TIGHT_H + (BAR_H if phone else 0)
    k = min(TIGHT_W / vw, tight_h / vh)                # 录屏 CSS 像素 → 画面像素（全景时）
    wide = {"s": 1.0, "x": vw / 2, "y": vh / 2, "w": round(vw * k), "h": round(vh * k)}
    s_cover = max(TIGHT_W / (k * vw), tight_h / (k * vh))
    s_max = max(s_cover, min(3.2, dsf * 1.3 / k))
    s_read = max(s_cover, min(s_max, 1.8 / k))
    visw_cover = TIGHT_W / (k * s_cover)               # 特写最松的时候能看到多宽

    def clampc(st, cx, cy, s=None):
        s = st["s"] if s is None else s
        visw, vish = st["w"] / (k * s), st["h"] / (k * s)
        return {**st, "s": round(s, 4), "x": round(min(max(cx, visw / 2), vw - visw / 2), 1),
                "y": round(min(max(cy, vish / 2), vh - vish / 2), 1)}

    S_MEAN = 1.3                                        # 推近不到这个倍数就没意义

    def win(bx, by, bw, bh, s):
        """以这块区域为准的一个镜头：卡片高度贴着内容，最矮 MIN_H，最高 tight_h。"""
        h = int(round(max(MIN_H, min(tight_h, k * s * bh))))
        s = max(s, h / (k * vh))
        return clampc({"s": s, "x": 0, "y": 0, "w": TIGHT_W, "h": h}, bx + bw / 2, by + bh / 2)

    def frame(box, pad=0.07, kids=None):
        """把一块区域拍成一个或几个特写，返回 [(起点, 终点), ...]。
        - 宽度放得下：整块放进去，卡片高度跟着它走；比最高的卡片还高，就从上往下慢慢移。
        - 太宽（推近后一行字会被切掉）：里面是一排小块（kids）就分组依次扫过去；否则贴着左上角看。"""
        bx, by, bw, bh = box
        px, py = max(14, bw * pad), max(14, bh * pad)
        bx, by, bw, bh = bx - px, by - py, bw + 2 * px, bh + 2 * py
        s_w = TIGHT_W / (k * bw)
        if s_w >= S_MEAN:
            s = min(s_max, s_w)
            if k * s * bh > tight_h * 1.04:
                vish = tight_h / (k * s)
                base = {"s": s, "x": 0, "y": 0, "w": TIGHT_W, "h": tight_h}
                return [(clampc(base, bx + bw / 2, by + vish / 2), clampc(base, bx + bw / 2, by + bh - vish / 2))]
            a = win(bx, by, bw, bh, s)
            return [(a, a)]
        row = sorted([kb for kb in (kids or []) if kb[2] <= TIGHT_W / (k * 1.5)], key=lambda kb: kb[0])
        if len(row) >= 2 and max(kb[1] + kb[3] / 2 for kb in row) - min(kb[1] + kb[3] / 2 for kb in row) < bh * 0.3:
            groups, cur = [], []
            for kb in row:
                if cur and kb[0] + kb[2] - cur[0][0] > TIGHT_W / (k * 1.5) - 28:
                    groups.append(cur)
                    cur = []
                cur.append(kb)
            groups.append(cur)
            out = []
            for g in groups:
                gx, gw = g[0][0] - 14, g[-1][0] + g[-1][2] - g[0][0] + 28
                gy = min(kb[1] for kb in g) - 14
                gh = max(kb[1] + kb[3] for kb in g) - gy + 14
                a = win(gx, gy, gw, gh, min(s_max, TIGHT_W / (k * gw)))
                out.append((a, a))
            return out
        s = 1.45
        visw = TIGHT_W / (k * s)
        a = win(bx, by, visw, min(bh, tight_h / (k * s)), s)
        return [(a, a)]

    def around(x, y, s=None):
        s = s or s_read
        h = int(tight_h * 0.78)                       # 点击特写用中等高度的卡片
        return clampc({"s": max(s, h / (k * vh)), "x": 0, "y": 0, "w": TIGHT_W, "h": h}, x, y)

    def sees(st, x, y, m=0.16):
        visw, vish = st["w"] / (k * st["s"]), st["h"] / (k * st["s"])
        return abs(x - st["x"]) < visw * (0.5 - m) and abs(y - st["y"]) < vish * (0.5 - m)

    # ---- 每段开头、结尾各留多久给操作 ----
    def dur(spans):
        return sum(b - a for a, b in spans)

    leads, tails = [], []
    for i, sg in enumerate(plan):
        f = foot[sg["shot"]]
        leads.append(INTRO - 0.25 if i == 0 else round(min(1.5, 0.32 + dur(f["pre"]) * 0.3), 2))
        tails.append(round(0.12 + min(1.0, dur(f["exit"]) * 0.25), 2))
    keywords = [kw for kw in list(script.get("keywords") or []) + list(tour.get("keywords") or []) if kw]
    if not keywords:                                    # 没给关键词就强调数字
        keywords = sorted(set(re.findall(r"\d+(?:\.\d+)?[一-鿿]?", " ".join(s["text"] for s in script["segments"]))))
    tempo = float(tour.get("tempo", 1.04))
    segs, caps, total = build_narration(plan, leads, tails, pub / "narration.wav", tempo, keywords)
    shutil.copy2(pub / "narration.wav", out_dir / "build_narration.wav")
    (out_dir / "build_narration.json").write_text(json.dumps([[sg["start"], sg["end"]] for sg in segs]), encoding="utf-8")

    cam, cursor, clicks, keys, punches, typing = [], [], [], [], [], []
    spots, notes, align = [], [], []                    # 圈出来的东西、画外话字卡、每句话和画面的对应情况
    state = dict(wide)
    last_t = [-1.0]
    interest = [vw / 2, vh / 2]                         # 最近一次操作的位置：全景久停时朝这里缓推
    jumpcut = [True]                                    # 打字过程中不跳切（字正在出来，切了反而乱）

    def put(t, st, e):
        t = max(t, last_t[0] + 1 / FPS)
        cam.append({"t": round(t, 3), "e": e, **{kk: st[kk] for kk in ("s", "x", "y", "w", "h")}})
        last_t[0] = t
        state.clear()
        state.update({kk: st[kk] for kk in ("s", "x", "y", "w", "h")})
        return t

    def is_wide():
        return state["h"] == wide["h"] and state["s"] < 1.2

    def hold(t):
        """停到 t；停得久就带一点缓慢的推进，镜头不死停。全景推得明显一些，并朝最近操作的位置靠。"""
        d = t - last_t[0]
        if not cam or d <= 1.5 / FPS:
            return
        if d <= 0.8:
            put(t, dict(state), "hold")
        elif state["h"] == wide["h"]:
            s2 = min(1.16, state["s"] * (1 + DRIFT_WIDE * d))
            g = min(1.0, (s2 - 1) / 0.16) * 0.8
            put(t, clampc(state, state["x"] + (interest[0] - state["x"]) * g, state["y"] + (interest[1] - state["y"]) * g, s2), "drift")
        elif d > LONG_HOLD and jumpcut[0]:
            # 同一个特写停太久：中途来一两次「跳切」（硬切推近一点，再切回来），人剪片子时常这么做
            n = max(2, round(d / 3.3))
            base, t_a = dict(state), last_t[0]
            for q in range(1, n):
                tq = t_a + d * q / n
                put(tq - 1 / FPS, clampc(state, state["x"], state["y"], state["s"] * (1 + DRIFT * d / n)), "drift")
                near = q % 2 == 1
                s2 = min(s_max * 1.12, base["s"] * 1.2) if near else base["s"]
                cx = base["x"] + (interest[0] - base["x"]) * (0.35 if near else 0)
                cy = base["y"] + (interest[1] - base["y"]) * (0.35 if near else 0)
                put(tq, clampc(base, cx, cy, s2), "cut")
                punches.append(round(tq, 3))
            put(t, clampc(state, state["x"], state["y"], state["s"] * (1 + DRIFT * d / n)), "drift")
        else:
            put(t, clampc(state, state["x"], state["y"], min(state["s"] * (1 + DRIFT * d), state["s"] * 1.08)), "drift")

    def push(t, st, d=PUSH):
        hold(t)
        return put(max(t, last_t[0]) + d, st, "push")

    def cut(t, st):
        hold(t - 1 / FPS)
        t = put(t, st, "cut")
        punches.append(round(t, 3))
        return t

    put(0, wide, "cut")
    reframed = [-9.0]
    for i, sg in enumerate(segs):
        f = foot[sg["shot"]]
        a = sg["start"]
        b = segs[i + 1]["start"] if i + 1 < len(segs) else sg["lines"][-1]["end"] + 0.45
        narr0, narr1 = sg["lines"][0]["start"], sg["lines"][-1]["end"]
        speech = narr1 - narr0
        pre_d, exit_d = dur(f["pre"]), dur(f["exit"])
        rp = min(3.0, max(1.0, pre_d / max(0.4, (narr0 - a) + 0.45 * speech)))
        rx = min(3.0, max(1.0, exit_d / max(0.4, (b - narr1) + 0.35 * speech)))
        need = pre_d / rp + exit_d / rx
        if need > (b - a) * 0.9:                         # 操作比这段话长太多：两头一起再快一点
            rp, rx = min(3.6, rp * need / ((b - a) * 0.9)), min(3.6, rx * need / ((b - a) * 0.9))
        if max(rp, rx) > 2.4:
            print(f"  ! 第 {i + 1} 段「{sg['shot']}」的操作有 {pre_d + exit_d:.1f} 秒，讲解只有 {speech:.1f} 秒，"
                  f"操作被加速到 {max(rp, rx):.1f} 倍；可以把这段讲解写长一点")
        clips, o = [], a
        for r0, r1 in f["pre"]:
            clips.append({"o": round(o, 3), "r0": r0, "r1": r1, "rate": round(rp, 3)})
            o += (r1 - r0) / rp
        t_state = o                                      # 从这一刻起，画面就是截图时的样子
        xs = max(o + 0.2, b - exit_d / rx) if exit_d else b    # 离开这页的操作从这里开始
        r0, r1 = f["post"]
        clips.append({"o": round(o, 3), "r0": r0, "r1": round(min(r1, r0 + max(0.2, xs - o)), 3), "rate": 1.0})
        o = xs
        for r0, r1 in f["exit"]:
            clips.append({"o": round(o, 3), "r0": r0, "r1": r1, "rate": round(rx, 3)})
            o += (r1 - r0) / rx
        sg["clips"] = clips

        def to_out(rt, clips=clips):
            for c in clips:
                if rt < c["r0"]:
                    return c["o"]
                if rt <= c["r1"]:
                    return c["o"] + (rt - c["r0"]) / c["rate"]
            c = clips[-1]
            return c["o"] + (c["r1"] - c["r0"]) / c["rate"]

        seg_end_rec = clips[-1]["r1"]
        if i and f["on_cut"]:
            cut(a, wide)                                 # 翻页：硬切到全景，先交代这是哪
            interest[:] = [vw / 2, vh / 2]
        busy = [max(a, last_t[0])]

        def follow(evs):
            """跟着操作走：点哪推哪，打字推到输入框，滚动退回全景。"""
            for e in evs:
                te = to_out(e["t"])
                if e["type"] == "move":
                    cursor.append({"t": round(te, 3), "x": e["x"], "y": e["y"], "m": 1})
                    cursor.append({"t": round(to_out(e["t"] + MOVE_SEC), 3), "x": None, "y": None})
                elif e["type"] == "click":
                    cursor.append({"t": round(te, 3), "x": e["x"], "y": e["y"]})
                    clicks.append(round(te, 3))
                    interest[:] = [e["x"], e["y"]]
                    rushed = is_wide() and punches and te - punches[-1] < 1.7   # 刚切过镜又要点：留在全景，不来回晃
                    if not rushed and (is_wide() or not sees(state, e["x"], e["y"])):
                        push(max(busy[0], te - 0.8), around(e["x"], e["y"]), 0.5)
                    busy[0] = te + 0.4
                    pc = e.get("_pc")
                    if pc and pc[0] < seg_end_rec - 0.05 and (pc[1] >= 0.3 or not sees(state, e["x"], e["y"], 0.0)):
                        busy[0] = cut(max(to_out(pc[0]), te + 0.1), wide) + 0.7      # 这一段中途翻页（少见）
                elif e["type"] == "type":
                    box = e.get("box") or [e["x"] - 200, e["y"] - 30, 400, 60]
                    interest[:] = [box[0] + box[2] / 2, box[1] + box[3] / 2]
                    s_t = min(s_read, max(1.45, TIGHT_W / (k * (box[2] + 48))))       # 小输入框也不推太近，留点上下文
                    tw_ = TIGHT_W / (k * s_t)                                       # 输入框比画面宽：贴着左边看，字从左往右出来
                    tgt = win(box[0] - 24, box[1] - vh * 0.09, min(box[2] + 48, tw_), box[3] + vh * 0.18, s_t)
                    # 已经在特写里、输入框看得见，就不动镜头（连着填几个框时不来回晃）
                    if is_wide() or not sees(state, min(box[0] + 140, box[0] + box[2] / 2), box[1] + min(box[3], 80) / 2, 0.05):
                        push(max(busy[0], te - 0.6), tgt, 0.45)
                    te2 = to_out(e.get("t_end", e["t"] + 1))
                    typing.append([round(te, 3), round(te2, 3)])
                    jumpcut[0] = False
                    hold(te2 + 0.15)
                    jumpcut[0] = True
                    busy[0] = te2 + 0.2
                elif e["type"] == "scroll":
                    if not is_wide():
                        push(max(busy[0], te - 0.3), wide, 0.4)   # 滚动时退回全景，看得出是在往下翻
                    busy[0] = to_out(e.get("t_end", e["t"] + 0.8)) + 0.15
                elif e["type"] == "key":
                    label = {"ArrowRight": "→", "ArrowLeft": "←", "Escape": "Esc"}.get(e["key"], e["key"])
                    keys.append({"t": round(te, 3), "label": label})
                    busy[0] = te + 0.5

        acts = [e for e in events if e["type"] in ACT]
        follow([e for e in acts if f["start"] <= e["t"] <= f["shot_t"]])

        # ---- 讲解阶段：讲到哪一块，镜头就在哪一块 ----
        t0 = max(busy[0], t_state)
        blocks = {bl["id"]: bl["box"] for bl in (f["blocks"] or shot_meta.get(sg["shot"], {}).get("blocks") or [])}
        foc = list(script["segments"][i].get("focus") or [])
        blist = f["blocks"] or shot_meta.get(sg["shot"], {}).get("blocks") or []
        names = []                                        # [(名字, box)]，长名字优先匹配
        for bl in blist:
            if bl["box"][2] * bl["box"][3] >= vw * vh * 0.5:
                continue
            for nm in block_names(bl):
                if nm not in [n for n, _ in names]:
                    names.append((nm, list(bl["box"])))
        names.sort(key=lambda nb: -len(nb[0]))
        page_text = shot_meta.get(sg["shot"], {}).get("page_text", "")
        named_once = {}                                   # 名字 → 上次圈完的时间；隔 2 秒以上再说到就再圈一次
        items = []                                        # [(开始时间, box 或 None, 是否是一组点名)]
        for li, ln in enumerate(sg["lines"]):
            bid = foc[li] if li < len(foc) else None
            note = bid[2:].strip() if isinstance(bid, str) and bid[:2] in ("卡:", "卡：") else None
            box = blocks.get(bid) if bid and not note else None
            if box and box[2] * box[3] > vw * vh * 0.7:
                box = None
            # 口播里说到画面上某样东西的名字：说到的那一刻把它圈出来（同一段里一个名字只圈一次）
            hits, taken = [], []
            for nm, nb in ([] if note else names):         # 出字卡的句子不圈（录屏被压淡了，圈了也看不见）
                if nm in named_once and ln["start"] - named_once[nm] < 2.0:
                    continue
                pos = ln["text"].find(nm)
                while pos >= 0 and any(a <= pos < b for a, b in taken):
                    pos = ln["text"].find(nm, pos + 1)
                if pos < 0 or any(h[2] == nb for h in hits):
                    continue
                taken.append((pos, pos + len(nm)))
                hits.append((pos, nm, nb))
            hits.sort()
            for hi, (pos, nm, nb) in enumerate(hits):
                ts = char_time(ln, pos) - 0.12
                nxt = char_time(ln, hits[hi + 1][0]) - 0.12 if hi + 1 < len(hits) else None
                te = nxt if nxt else min(ln["end"] + 0.25, max(ts + 1.1, char_time(ln, pos + len(nm)) + 0.7))
                s0 = max(ts, t0)
                spots.append({"t0": round(s0, 3), "t1": round(max(te, s0 + 0.7), 3), "box": nb})
                named_once[nm] = max(te, s0 + 0.7)
            group = len(hits) >= 2
            if group:
                bs = [h[2] for h in hits]
                ux, uy = min(b[0] for b in bs), min(b[1] for b in bs)
                box = [ux, uy, max(b[0] + b[2] for b in bs) - ux, max(b[1] + b[3] for b in bs) - uy]
            elif hits:
                hb = hits[0][2]
                inside = box and box[0] <= hb[0] + 2 and box[1] <= hb[1] + 2 and box[0] + box[2] >= hb[0] + hb[2] - 2 and box[1] + box[3] >= hb[1] + hb[3] - 2
                if not inside:
                    box = list(hb)                       # 名字比模型选的区块更可靠
            if note:
                # 字卡最多停 2.6 秒：要点看一眼就懂，停久了就成了 PPT（之后字幕继续，画面回到录屏）
                notes.append({"t0": round(ln["start"] - 0.08, 3), "t1": round(min(ln["end"] + 0.18, ln["start"] + 2.6), 3), "text": note[:16]})
            ov = page_overlap(ln["text"], page_text)
            kind = "字卡" if note else "圈出" if hits else "特写" if box else "全景"
            align.append({"seg": i + 1, "shot": sg["shot"], "text": ln["text"], "kind": kind,
                          "names": [h[1] for h in hits], "overlap": round(ov, 2)})
            items.append([max(t0, ln["start"] - 0.25), list(box) if box else None, group])
        clip = (tour_shots.get(sg["shot"]) or {}).get("clip") or f.get("clip")
        if clip and not any(it[1] for it in items):
            items = [[t0, list(clip), False]]
        all_boxes = list(blocks.values())

        def kids_of(bx):
            out = []
            for kb in all_boxes:
                if kb == bx or kb[2] * kb[3] > bx[2] * bx[3] * 0.6:
                    continue
                ix = max(0, min(kb[0] + kb[2], bx[0] + bx[2]) - max(kb[0], bx[0]))
                iy = max(0, min(kb[1] + kb[3], bx[1] + bx[3]) - max(kb[1], bx[1]))
                if ix * iy > kb[2] * kb[3] * 0.8:
                    out.append(kb)
            return out

        def fallback_box():
            """这句话没标区块：与其一直停在看不清字的全景，不如给这页最主要的一块一个特写。"""
            best, score = None, 0
            for bl in (f["blocks"] or shot_meta.get(sg["shot"], {}).get("blocks") or []):
                bx = bl["box"]
                area = bx[2] * bx[3] / (vw * vh)
                if bl.get("tag") in ("nav", "button") or not (0.04 <= area <= 0.5):
                    continue
                d = math.hypot(bx[0] + bx[2] / 2 - interest[0], bx[1] + bx[3] / 2 - interest[1]) / math.hypot(vw, vh)
                sc = area * (1.3 if bl.get("tag") in ("form", "table", "card") else 1.0) - d * 0.15
                if sc > score:
                    best, score = list(bx), sc
            return best

        merged = []                                       # 相邻两句讲同一块就并成一个镜头
        for t, bx, grp in items:
            if merged and merged[-1][1] == bx:
                continue
            merged.append([t, bx, grp])
        auto_used = False
        for j, (t, bx, grp) in enumerate(merged):
            t_next = min(merged[j + 1][0], xs) if j + 1 < len(merged) else xs
            if t >= xs - 0.8 or t_next - t < 1.6:          # 停不到 1.6 秒的特写不推（推进去马上又拉出来，显得慌）
                continue
            if bx is None and t_next - t > 2.6 and not auto_used:
                bx = fallback_box()
                if bx:
                    auto_used = True
                    t = max(t, last_t[0] + 0.9)           # 先让全景站一下
            if bx is None:                                # 讲整页：全景
                if not is_wide() and t_next - t > 1.2:
                    push(t, wide, 0.55)
                    reframed[0] = last_t[0]
                continue
            interest[:] = [bx[0] + bx[2] / 2, bx[1] + bx[3] / 2]
            if grp:
                # 一句话点了好几样：镜头把它们一起框住（框不住就退到全景），靠圈出来一个个指，镜头不跟着来回跑
                pw, ph = bx[2] * 1.08 + 28, bx[3] * 1.12 + 28
                s_u = min(s_max, TIGHT_W / (k * pw), tight_h / (k * ph))
                if s_u < 1.12:
                    if not is_wide():
                        push(max(t - 0.3, last_t[0]), wide, 0.45)
                        reframed[0] = last_t[0]
                    continue
                g_ = win(bx[0] - 14, bx[1] - 14, bx[2] + 28, bx[3] + 28, s_u)
                arrive = push(max(t - 0.3, last_t[0] + (0.6 if is_wide() else 0)), g_, 0.45)
                reframed[0] = arrive
                continue
            steps = frame(bx, kids=kids_of(bx))
            while len(steps) > 1 and (t_next - t) / len(steps) < 1.1:
                steps = steps[:-1]
            per = (t_next - t) / len(steps)
            for n, (p0, p1) in enumerate(steps):
                ts, te_ = t + n * per, t + (n + 1) * per
                if is_wide():
                    arrive = push(max(ts, last_t[0] + 0.6), p0, PUSH)   # 全景至少停一下再推近
                elif abs(state["x"] - p0["x"]) < 60 and abs(state["y"] - p0["y"]) < 60 and abs(state["s"] / p0["s"] - 1) < 0.1 and abs(state["h"] - p0["h"]) < 80:
                    arrive = max(ts, last_t[0])
                elif n == 0 and ts - reframed[0] < MIN_REFRAME:
                    break                                              # 换得太勤反而乱
                elif n > 0 or sees(state, p0["x"], p0["y"], 0.0):
                    arrive = push(ts, p0, 0.45)                        # 离得近、或者一排里的下一组：滑过去
                else:
                    arrive = cut(ts, p0)                               # 离得远：直接切
                reframed[0] = arrive
                if p1 != p0 and te_ - arrive > 1.4:
                    hold(arrive + 0.3)
                    put(te_ - 0.2, p1, "pan")                          # 比画面高：从上往下慢慢移

        # ---- 离开这一页之前的操作 ----
        if f["exit"]:
            busy[0] = max(busy[0], last_t[0])
            follow([e for e in acts if f["exit"][0][0] <= e["t"] <= f["exit"][-1][1]])
    outro_at = segs[-1]["lines"][-1]["end"] + 0.45
    hold(outro_at + OUTRO)

    # ---- 鼠标轨迹：补全「移动到哪」 ----
    pts = []
    for j, c in enumerate(cursor):
        if c["x"] is None:
            nx = next((d for d in cursor[j + 1:] if d["x"] is not None and not d.get("m")), None)
            if nx is None or nx["t"] - c["t"] > 0.5:
                nx = next((d for d in reversed(cursor[:j]) if d["x"] is not None), None)
            if nx:
                pts.append({"t": c["t"], "x": nx["x"], "y": nx["y"]})
        else:
            pts.append({"t": c["t"], "x": c["x"], "y": c["y"]})
    pts.sort(key=lambda c: c["t"])
    cursor = []
    for c in pts:
        c = {"t": c["t"], "x": round(c["x"], 1), "y": round(c["y"], 1)}
        if cursor and c["t"] <= cursor[-1]["t"]:
            cursor[-1] = {**c, "t": cursor[-1]["t"]}
        else:
            cursor.append(c)
    if not cursor:
        cursor = [{"t": -99, "x": vw * 0.6, "y": vh * 0.55}]

    add_click_sfx(pub / "narration.wav", clicks)

    # ---- 定格图（一截录屏放完、下一截还没开始时停在最后一帧）和每段的虚化背景 ----
    from PIL import Image, ImageFilter

    def still(rt, name):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{max(0.0, rt):.3f}", "-i", str(pub / "rec.mp4"),
                        "-frames:v", "1", "-q:v", "2", str(pub / name)], check=True)
        return name

    for i, sg in enumerate(segs):
        seg_to = int(round((segs[i + 1]["start"] if i + 1 < len(segs) else total) * FPS))
        for j, c in enumerate(sg["clips"]):
            c["from"] = int(round(c["o"] * FPS))
            c["trim"] = int(round(c["r0"] * FPS))
            c["frames"] = max(1, int(round((c["r1"] - c["r0"]) / c["rate"] * FPS)))
        for j, c in enumerate(sg["clips"]):
            slot = (sg["clips"][j + 1]["from"] if j + 1 < len(sg["clips"]) else seg_to) - c["from"]
            if slot > c["frames"] + 1:
                c["hold"] = still(c["r1"] - 1.5 / FPS, f"hold{i:02d}_{j}.jpg")
        post = next(c for c in sg["clips"] if c["rate"] == 1.0 and c["r0"] == foot[sg["shot"]]["post"][0])
        im = Image.open(pub / still(post["r1"] - 1.5 / FPS, f"end{i:02d}.jpg")).convert("RGB")
        sc = max(270 / im.width, 480 / im.height)
        im = im.resize((math.ceil(im.width * sc), math.ceil(im.height * sc)))
        x0, y0 = (im.width - 270) // 2, (im.height - 480) // 2
        im = im.crop((x0, y0, x0 + 270, y0 + 480)).filter(ImageFilter.GaussianBlur(26))
        Image.blend(im, Image.new("RGB", im.size, PAPER_RGB), 0.66).save(pub / f"bg{i:02d}.jpg", quality=88)
        sg["bgImg"] = f"bg{i:02d}.jpg"
        sg["label"] = (script["segments"][i].get("label") or (tour_shots.get(sg["shot"]) or {}).get("label") or "").strip()

    # ---- 背景音乐（assets/bgm/ 里放了才有；tour 里 "bgm": false 可以关）----
    bgm = None
    bdir = ROOT / "assets" / "bgm"
    want = tour.get("bgm", "default")
    if want and bdir.exists():
        audio = sorted(p for p in bdir.iterdir() if p.suffix.lower() in (".mp3", ".m4a", ".wav", ".ogg"))
        cands = [p for p in audio if p.stem == want] or (([p for p in audio if p.stem.startswith("default")] or audio) if want == "default" else [])
        if cands:
            src = cands[0]
            shutil.copy2(src, pub / ("bgm" + src.suffix.lower()))

            def mean_db(p):
                err = subprocess.run(["ffmpeg", "-hide_banner", "-t", "90", "-i", str(p), "-af",
                                      "silenceremove=stop_periods=-1:stop_threshold=-45dB:stop_duration=0.2,volumedetect", "-f", "null", "-"],
                                     capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
                m = re.search(r"mean_volume:\s*(-?[\d.]+)", err)
                return float(m.group(1)) if m else -20.0

            diff = mean_db(pub / "narration.wav") - mean_db(src)
            # 人说话时音乐比人声低约 22 dB，没人说话时（开场、片尾）低约 12 dB
            bgm = {"src": "bgm" + src.suffix.lower(), "name": src.name,
                   "duck": round(10 ** ((diff - 22) / 20), 4), "open": round(10 ** ((diff - 12) / 20), 4)}

    voice = [[ln["start"], ln["end"]] for sg in segs for ln in sg["lines"]]
    total = max(total, outro_at + OUTRO)
    props = {
        "slug": slug, "fps": FPS, "durationInFrames": int(round(total * FPS)) + 1,
        "title": tour["name"], "hook": script.get("hook", ""), "outro": script.get("outro") or tour.get("outro") or "",
        "footer": tour.get("footer", ""), "viewport": [vw, vh], "k": round(k, 5), "bar": bar, "phone": phone,
        "stage": {"cx": STAGE_CX, "cy": STAGE_CY, "capY": CAP_Y}, "wide": wide,
        "segments": [{kk: sg[kk] for kk in ("start", "end", "label", "clips", "bgImg")} for sg in segs],
        "captions": caps, "voice": voice, "camera": cam, "cursor": cursor, "clicks": clicks, "keys": keys,
        "punches": punches, "typing": typing, "intro": INTRO, "outroAt": round(outro_at, 3), "bgm": bgm,
        "spots": spots, "notes": notes,
    }
    report_alignment(align, out_dir)
    (pub / "props.json").write_text(json.dumps(props, ensure_ascii=False, indent=1), encoding="utf-8")
    srt = [(c["start"], c["end"], "".join(p["t"] for p in c["parts"])) for c in caps]
    return props, pub / "props.json", srt


def report_alignment(align, out_dir):
    """每句口播在画面上对应什么。全景、又和画面文字几乎不重合的句子，很可能是「说的东西画面上没有」。"""
    rows, warn = [], []
    for a in align:
        flag = ""
        if a["kind"] == "全景" and a["overlap"] < 0.3:
            flag = "  ← 画面上可能没有这句说的东西：改稿，或在 focus 里写「卡:要点」出字卡"
            warn.append(a)
        nm = f"（圈出：{'、'.join(a['names'])}）" if a["names"] else ""
        rows.append(f"第{a['seg']}段 [{a['kind']}] 重合{a['overlap']:.2f} {a['text']}{nm}{flag}")
    Path(out_dir, "对齐检查.txt").write_text("\n".join(rows) + "\n", encoding="utf-8")
    n_spot = sum(len(a["names"]) for a in align)
    print(f"  对齐：{len(align)} 句，圈出 {n_spot} 处，字卡 {sum(a['kind'] == '字卡' for a in align)} 张；明细在 对齐检查.txt")
    for a in warn:
        print(f"  ! 第 {a['seg']} 段这句画面上可能没有对应：{a['text']}")
    return warn


def loudnorm(video):
    """响度统一到 -15 LUFS，画面不重编码。"""
    tmp = Path(video).with_suffix(".ln.mp4")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-c:v", "copy",
                    "-af", "loudnorm=I=-15:TP=-1.5:LRA=11", "-ar", "48000", "-c:a", "aac", "-b:a", "192k",
                    "-movflags", "+faststart", str(tmp)], check=True)
    tmp.replace(video)


def render(tour, script, plan, out_dir, frames=None):
    """frames=(起, 止) 只渲染一段（调试用）。"""
    out_dir = Path(out_dir)
    props, props_file, srt = build_props(tour, script, plan, out_dir)
    final = (out_dir / ("video.mp4" if not frames else "part.mp4")).resolve()
    cmd = ["npx", "remotion", "render", "src/index.jsx", "Edit", str(final), f"--props={props_file}",
           "--codec=h264", "--crf=18", "--concurrency=75%", "--log=warn"]
    if frames:
        cmd.append(f"--frames={frames[0]}-{frames[1]}")
    if Path(CHROME).exists():
        cmd.append(f"--browser-executable={CHROME}")
    subprocess.run(cmd, cwd=RDIR, check=True, shell=True)
    loudnorm(final)
    if not frames:
        (out_dir / "video.srt").write_text(
            "".join(f"{i + 1}\n{srt_time(a)} --> {srt_time(b)}\n{t}\n\n" for i, (a, b, t) in enumerate(srt)), encoding="utf-8")
    print(f"  成片（剪辑版）{final}  共 {props['durationInFrames'] / FPS:.1f} 秒，{len(props['punches'])} 次切镜，"
          f"背景音乐：{props['bgm']['name'] if props['bgm'] else '无'}")
    return final
