"""第 2 步：让 LLM 写讲解稿 + 三平台文案，输出 script.json。

提供方（--llm）：
  deepseek  DEEPSEEK_API_KEY，模型 deepseek-flash（OpenAI 兼容 /chat/completions）
  codex     本机 codex exec（ChatGPT 账号登录）
  file      只写出 prompt.md，等人或别的模型把 script.json 放进来（没有 key 时用）
"""
import json
import os
import re
import subprocess
from pathlib import Path

import httpx

from fabu.ledger import LEDGER

SCHEMA = r"""
只输出一个 JSON 对象，不要任何解释，不要 Markdown 代码块。结构：
{
  "hook": "开场大标题，整屏显示约 2 秒，≤14 字，说出观众看完能得到什么，不要「大家好」",
  "segments": [
    {"shot": "截图名（只能从下面的截图清单里选）", "text": "这一段的口播稿",
     "label": "这一段的小标题，2–6 个汉字，名词或动宾短语，不带标点（会显示成画面上的章节小标题）",
     "focus": ["b3", null, "卡:合并前书稿不会变"]}
  ],
  "keywords": ["6–10 个要在字幕里高亮的词"],
  "outro": "片尾卡上的一句话，≤16 字，比如去哪用、找谁要",
  "bilibili":     {"title": "≤40 字", "desc": "简介 80–200 字，可分行", "tags": ["≤10 个，不带 #"], "tid_hint": "建议分区，比如 知识/科学科普 或 生活/日常"},
  "xiaohongshu":  {"title": "≤20 字（平台硬上限）", "body": "正文 150–400 字，口语、分段，可以有少量 emoji", "tags": ["5–8 个话题，不带 #"]},
  "douyin":       {"title": "作品标题 ≤30 字", "desc": "作品描述 ≤100 字，末尾不用自己写 #", "tags": ["3–5 个话题，不带 #"]},
  "pinned_comment": "置顶评论：一句话说去哪玩，链接位置写成 {链接} 占位（发之前换成国内能打开的地址）"
}
"""

RULES = """
口播稿要求：
- 竖屏短视频，{length_rule}
- 一张截图一段：截图清单里的每一张截图都要用上，segments 的数量等于截图数量，按截图顺序一张一段（作者放每张截图，就是要讲这一步；跳过截图，那一步的画面就会被剪掉，口播只能空讲）。
- 第一段 3 秒内给钩子：说出观众自己的处境，不要"大家好""今天给大家介绍"。
- hook 是开场整屏的大标题（先于第一段出现约 2 秒），不是常驻字幕；≤14 字，说出观众看完能得到什么，不要跟第一段口播重复。
- 讲清三件事：这是什么、怎么玩（跟着截图顺序走）、玩完得到什么。最后一段一句收尾 + 去哪玩。
- 每段的 text 要和它配的截图对得上，观众是边看画面边听。
- 用说话的口气，短句，一句不超过 25 字，句末用。！？ 断开（配音和字幕按这三个标点切）。
- 不要夸张营销腔：不说"绝了""宝藏""神器""YYDS""家人们"，不用"不是……而是……"句式。
- 产品是作者自己做的小网页，用第一人称"我做了"。（作品说明里对口吻、对象另有要求的，以作品说明为准。）
- 不要念网址、文件扩展名（.pdf、.pptx）、代码和英文缩写的拼写；按钮叫「教师版.pdf」就说「教师版」。
画面配合（剪辑会按这些字段给特写，写错了画面就会对不上）：
- 讲解必须和画面上实际做的操作一致：截图下面写了「到这一步之前，画面上实际做了」的，口播里提到点了什么、填了什么，要和它对得上（比如实际填的是题号，就不要说页码）；画面上看不到的东西不要讲成「你看这里」。
- segments 必须按截图清单的先后顺序排，不能跳回前面的截图（画面是一条连着的录屏）。
- 每段写 label：2–6 个汉字的小标题，名词或动宾短语，不带标点，比如"选一个时刻""写修改意见"。
- 每段写 focus：数组，长度必须等于这一段 text 按 。！？ 切出来的句子数。每一项是这一句话正在讲的那个区块的 id，只能从这一段所配截图下面列出的区块里选；这句讲的是整个页面、或者清单里没有合适的区块，就写 null。截图下面没有区块清单时，全部写 null。选区块时挑最小的、正好是这句话在说的那一块（一个按钮、一张卡片、一个输入框），不要选把半个页面都包进去的大块；一段里至少有一句给出区块，别整段都是 null。口播也要配合：每段至少有一句话是指着画面上某个具体东西说的。
- 点名要用画面上的原名：说到画面上的卡片、按钮、选项时，用它在画面上写的原样名字（区块文字的第一截），比如画面上是「教学课件」就说「教学课件」，不要说成「做课件」「PPT」。剪辑会在说到这个名字的那一刻把它圈出来；列举几样东西时，每一样都用原名，就会一个个依次圈出来。说成别的叫法就圈不出来，观众会对不上。
- 画外话出字卡：一句话说的东西画面上没有（使用建议、规则、注意事项、下一步去哪做，比如「满意后把链接发到群里」「合并前书稿不会变」），这句的 focus 写成 "卡:要点"，要点 ≤12 个字，可以用一个逗号分成两行，比如 "卡:满意后，链接发群里互评"。剪辑会把录屏压淡、中间出这张字卡。不要把画外话硬配到画面上不相干的区块上。
- 字卡是兜底，不是主角：画面上有的东西（截图里看得到的页面、按钮、文字）一律用那张截图讲，不许用字卡代替；一段最多 1 张字卡，全片最多 {max_cards} 张。画外话太多就删掉不重要的，或者合并成一句。
- 流程不能跳步：作品说明里写了先后步骤的（比如「要邀请码 → 注册 → 登录」），口播必须按顺序把每一步都讲到，不能把两步并成一句带过。截图里有这一步的，就在那张截图对应的段落里讲；截图里没有的，用「卡:」字卡讲。
- keywords：6–10 个要在字幕里高亮的词。必须是口播稿里原样出现过的词，2–6 个字；优先选数字加量词（"6 道题"）、功能名、按钮名。
- outro：片尾卡上的一句话，≤16 字，告诉观众下一步去哪用、找谁要；同样遵守下面的链接规则，不写网址。
链接规则：作品放在 vercel.app 上，中国大陆打不开。视频（含 hook、outro）和文案里都不要写这个网址；告诉观众"链接放在评论区/简介"即可。作品说明或下面的"链接提醒"另有说法的，以它为准。
文案要求：三个平台各写各的，不要互相复制。B 站偏完整说明，小红书偏个人分享口吻，抖音最短。
"""


def length_range(n_shots):
    """口播总字数：一张截图 18–28 个汉字（约 4–6 秒），最少 150、最多 420。"""
    return max(150, 18 * n_shots), min(420, max(260, 28 * n_shots))


def max_cards(n_segments):
    return max(2, n_segments // 3)


def build_prompt(tour, shots, product_text):
    lines = [f"你是短视频编导。下面是我做的一个网页小作品「{tour['name']}」。请写一条竖屏讲解视频的口播稿和三平台发布文案。",
             "", "## 作品说明（作者写的）", product_text.strip()[:3500], "", "## 截图清单（按操作顺序）"]
    for s in shots:
        lines.append(f"- {s['name']}：{s['desc']}｜画面文字：{s['page_text'][:160]}")
        if s.get("did"):
            lines.append("    到这一步之前，画面上实际做了：" + "；".join(s["did"]))
        for b in s.get("blocks") or []:
            lines.append(f"    {b['id']} [{b['tag']}] {b.get('text', '')}".rstrip())
    if any(s.get("blocks") for s in shots):
        lines += ["", "（截图下面缩进的是这张画面里能给特写的区块：id [类型] 区块里的文字。focus 只能从对应截图的区块里选。）"]
    if tour.get("link_note"):
        lines += ["", "## 链接提醒", tour["link_note"]]
    n = len(shots)
    lo, hi = length_range(n)
    rule = (f"一共 {n} 张截图，一张截图约 4–6 秒，总时长约 {round(lo / 4.6)}–{round(hi / 4.6)} 秒，"
            f"全部 segments 的 text 加起来 {lo}–{hi} 个汉字。")
    lines += ["", "## 要求", RULES.replace("{length_rule}", rule).replace("{max_cards}", str(max_cards(n))), "## 输出格式", SCHEMA]
    return "\n".join(lines)


def _extract_json(text):
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("模型输出里找不到 JSON")
    return json.loads(m.group(0))


def _post_retry(url, tries=5, **kw):
    """走本机代理时偶尔会断 TLS 连接，等几秒重试。"""
    import time
    for k in range(tries):
        try:
            return httpx.post(url, **kw)
        except httpx.TransportError as e:
            if k == tries - 1:
                raise
            print(f"  ! 写稿请求失败，{4 * (k + 1)} 秒后重试：{str(e)[:80]}")
            time.sleep(4 * (k + 1))


def call_deepseek(prompt):
    key = os.environ["DEEPSEEK_API_KEY"]
    r = _post_retry("https://api.deepseek.com/chat/completions", timeout=120,
                   headers={"Authorization": f"Bearer {key}"},
                   json={"model": os.environ.get("DEEPSEEK_MODEL", "deepseek-flash"),
                         "messages": [{"role": "user", "content": prompt}], "stream": False})
    r.raise_for_status()
    data = r.json()
    LEDGER.add_llm(data.get("usage", {}))
    return data["choices"][0]["message"]["content"]


def call_codex(prompt, work):
    pf, of = work / "prompt.md", work / "codex_last.txt"
    with open(pf, "rb") as fin:
        subprocess.run(["codex", "exec", "--skip-git-repo-check", "-s", "read-only", "-o", str(of), "-"],
                       stdin=fin, check=True, timeout=600)
    return of.read_text(encoding="utf-8")


try:  # 和配音、字幕用同一个切句规则
    from fabu.tts import SENT_SPLIT
except Exception:
    SENT_SPLIT = re.compile(r"(?<=[。！？!?])")


def split_sentences(text):
    return [s.strip() for s in SENT_SPLIT.split(text or "") if s.strip()]


def _hanzi(s):
    return re.sub(r"[^一-鿿]", "", s or "")


def _is_card(f):
    return isinstance(f, str) and f[:2] in ("卡:", "卡：") and len(f.strip()) > 2


def _block_ids(shots):
    """{截图名: {区块 id}}；shots 可以是 dict 列表，也可以是旧调用方传的截图名集合（那时没有区块）。"""
    if not shots or isinstance(next(iter(shots)), str):
        return {n: set() for n in (shots or [])}
    return {s["name"]: {b["id"] for b in s.get("blocks") or []} for s in shots}


def validate(script, shot_names):
    """shot_names：截图名集合，或 shots 列表（带 blocks 时会顺带检查 focus 里的 id）。"""
    blocks = _block_ids(shot_names)
    shot_names = set(blocks)
    problems = []
    for i, seg in enumerate(script.get("segments", [])):
        if seg.get("shot") not in shot_names:
            problems.append(f"第 {i+1} 段用了不存在的截图 {seg.get('shot')}")
    total = sum(len(re.sub(r"[^一-鿿]", "", s["text"])) for s in script["segments"])
    n_shots = len(shot_names)
    lo, hi = length_range(n_shots)
    if not lo * 0.85 <= total <= hi * 1.1:
        problems.append(f"口播汉字数 {total}，不在 {lo}–{hi} 之间")
    used = {s.get("shot") for s in script.get("segments", [])}
    skipped = [n for n in shot_names if n not in used]
    if skipped:
        problems.append(f"这些截图没有用上（一张截图应该一段）：{skipped}")
    cards = [f for s in script.get("segments", []) for f in (s.get("focus") or []) if _is_card(f)]
    if len(cards) > max_cards(len(script.get("segments", []))):
        problems.append(f"字卡 {len(cards)} 张，超过 {max_cards(len(script.get('segments', [])))} 张（画面上有的东西不要用字卡讲）")
    xt = script["xiaohongshu"]["title"]
    if len(xt) > 20:
        problems.append(f"小红书标题 {len(xt)} 字，超过 20 字上限")
    pin = script.get("pinned_comment", "")
    if "评论区" in json.dumps(script["segments"], ensure_ascii=False) and "简介" in pin and "评论" not in pin:
        problems.append("口播说链接在评论区，置顶评论却说在简介，前后不一致")
    blob = json.dumps(script, ensure_ascii=False)
    if "vercel" in blob.lower():
        problems.append("稿子里出现了 vercel 网址（大陆打不开）")
    for i, seg in enumerate(script.get("segments", [])):
        label = seg.get("label")
        if label is None:
            problems.append(f"第 {i+1} 段没有 label（小标题）")
        elif not (2 <= len(_hanzi(label)) <= 6 and _hanzi(label) == re.sub(r"\s", "", label)):
            problems.append(f"第 {i+1} 段 label「{label}」不是 2–6 个汉字")
        n = len(split_sentences(seg.get("text", "")))
        focus = seg.get("focus")
        if not isinstance(focus, list):
            problems.append(f"第 {i+1} 段没有 focus")
            continue
        if len(focus) != n:
            problems.append(f"第 {i+1} 段 focus 有 {len(focus)} 项，句子有 {n} 句")
        ids = blocks.get(seg.get("shot"), set())
        bad = [f for f in focus if f is not None and f not in ids and not _is_card(f)]
        if bad:
            problems.append(f"第 {i+1} 段 focus 用了截图 {seg.get('shot')} 里没有的区块 {bad}")
    text_all = "".join(seg.get("text", "") for seg in script.get("segments", []))
    kws = script.get("keywords")
    if kws is not None:
        missing = [k for k in kws if not isinstance(k, str) or k not in text_all]
        if missing:
            problems.append(f"keywords 里这些词口播稿里没有原样出现：{missing}")
    hook = script.get("hook", "")
    if len(_hanzi(hook)) > 14:
        problems.append(f"hook {len(_hanzi(hook))} 个汉字，超过 14")
    outro = script.get("outro")
    if outro is not None and len(_hanzi(outro)) > 16:
        problems.append(f"outro {len(_hanzi(outro))} 个汉字，超过 16")
    if re.search(r"https?://|www\.|\.(com|cn|app|net|org)\b", (hook or "") + (outro or ""), re.I):
        problems.append("hook / outro 里出现了网址")
    return problems


def normalize(script, shots):
    """能修的就地修好，不让一条稿子因为画面字段写错而作废（旧稿子没有这些字段也照常通过）：
    focus 长度不对 → 补 null / 截掉；不存在的区块 id → null；没有 label → ""；口播里找不到的 keywords → 丢掉。"""
    blocks = _block_ids(shots)
    # 段落必须按录屏的先后顺序排（画面是一条连着的录屏，稿子倒着讲就对不上了）
    order = {s["name"]: i for i, s in enumerate(shots)} if shots and isinstance(shots[0], dict) else {}
    segs = script.get("segments", [])
    if order and [order.get(g.get("shot"), 1e9) for g in segs] != sorted(order.get(g.get("shot"), 1e9) for g in segs):
        print("  ! 稿子的段落顺序和录屏顺序不一致，已按录屏顺序重排")
        script["segments"] = sorted(segs, key=lambda g: order.get(g.get("shot"), 1e9))
    for seg in script.get("segments", []):
        if not isinstance(seg.get("label"), str):
            seg["label"] = ""
        seg["label"] = re.sub(r"[\s，。！？、,.!?：:；;「」\"'“”]", "", seg["label"])
        n = len(split_sentences(seg.get("text", "")))
        focus = seg.get("focus") if isinstance(seg.get("focus"), list) else []
        ids = blocks.get(seg.get("shot"), set())
        focus = [("卡:" + f[2:].strip()[:16]) if _is_card(f) else f if isinstance(f, str) and f in ids else None for f in focus[:n]]
        seg["focus"] = focus + [None] * (n - len(focus))
    text_all = "".join(seg.get("text", "") for seg in script.get("segments", []))
    kws = script.get("keywords") if isinstance(script.get("keywords"), list) else []
    seen = []
    for k in kws:
        if isinstance(k, str) and k.strip() and k.strip() in text_all and k.strip() not in seen:
            seen.append(k.strip())
    script["keywords"] = seen
    if not isinstance(script.get("outro"), str):
        script["outro"] = ""
    return script


CHECK = """你是审稿人。下面是一条讲解视频的口播稿（JSON）和每张截图的真实情况。请逐句核对口播：
1. 口播里说「点了什么、填了什么、选了什么」的，必须和该截图「到这一步之前，画面上实际做了」里写的一致（实际点的是 A 就不能说点 B，实际填的是题号就不能说页码）。
2. 口播里指着画面说的东西（按钮、卡片、数字、文件名），必须能在该截图的「画面说明」「画面文字」或区块里找到（PDF、图片里的内容只写在画面说明里，写了就算画面上有）；找不到的，改成画面上确实有的说法，或者改成不指着画面说的一般性提醒。
3. 画外话：一句话说的东西在该截图的画面文字里根本没有（建议、规则、注意事项、下一步去别处做的事），这句的 focus 必须是 "卡:要点"（要点 ≤12 字，可用一个逗号分两行）。反过来，画面上看得到的东西不许用字卡讲，改成对应区块 id。一段最多 1 张字卡，全片最多 {max_cards} 张；超了就删掉或合并不重要的画外话。
4. 点名用原名：口播提到画面上的卡片、按钮、选项时，要用该截图区块里写的原样名字；叫法不一样的改成原名（列举几样时每一样都要用原名）。
5. 流程不跳步：对照下面「作品说明」里写的先后步骤，口播必须按顺序讲到每一步；漏掉或并成一句带过的，在对应段落里补成单独一句（截图里没有这一步时，这句的 focus 写 "卡:要点"）。
6. 只改有问题的句子，其余原样保留；每段的 shot、label、三平台文案不要动。改了某段的句子数量时，同步改这段 focus 的长度（focus 一项对应一句，按 。！？ 切句）。改过的句子里如果有 keywords 里的词被改掉了，同步改 keywords。
只输出修正后的完整 JSON，不要解释，不要 Markdown 代码块。

## 作品说明
{product}

## 截图的真实情况（缩进的是区块：id [类型] 文字）
{facts}

## 口播稿
{script}
"""


def check_against_actions(script, shots, product_text=""):
    """让模型拿着真实操作记录、区块清单和作品说明把口播核对一遍：操作对不上、点名不用原名、画外话没出字卡、
    流程跳步，都在这里改。返回 (新稿, 改了几段)。"""
    facts = []
    for s in shots:
        facts.append(f"- {s['name']}｜画面说明：{s.get('desc', '')}｜画面文字：{s['page_text'][:240]}")
        if s.get("did"):
            facts.append("    到这一步之前，画面上实际做了：" + "；".join(s["did"]))
        for b in s.get("blocks") or []:
            facts.append(f"    {b['id']} [{b['tag']}] {b.get('text', '')[:40]}".rstrip())
    try:
        fixed = _extract_json(call_deepseek(CHECK.format(max_cards=max_cards(len(script.get("segments", []))),
                                                         product=(product_text or "（无）").strip()[:3000],
                                                         facts="\n".join(facts), script=json.dumps(script, ensure_ascii=False))))
    except Exception as e:  # 核对失败不影响出片
        print(f"  ! 口播核对没跑成：{str(e)[:80]}")
        return script, 0
    old_t = [g.get("text") for g in script.get("segments", [])]
    new_t = [g.get("text") for g in fixed.get("segments", [])]
    if len(old_t) != len(new_t) or [g.get("shot") for g in script["segments"]] != [g.get("shot") for g in fixed["segments"]]:
        print("  ! 口播核对改动了段落结构，没有采用")
        return script, 0
    changed = 0
    for g, fg in zip(script["segments"], fixed["segments"]):
        nt, nf = fg.get("text"), fg.get("focus")
        n_new = len(split_sentences(nt or ""))
        if not nt:
            continue
        if nt != g["text"]:
            if n_new != len(split_sentences(g["text"])) and not (isinstance(nf, list) and len(nf) == n_new):
                continue                                 # 句子数变了却没给对应的 focus，不敢用
            print(f"  口播核对改了一段：{g['text']}  →  {nt}")
            g["text"] = nt
            changed += 1
        if isinstance(nf, list) and len(nf) == len(split_sentences(g["text"])) and nf != g.get("focus"):
            for a, b in zip(g.get("focus") or [], nf):
                if a != b and _is_card(b):
                    print(f"  口播核对加了字卡：{b}")
            g["focus"] = nf
    if changed and isinstance(fixed.get("keywords"), list):
        script["keywords"] = fixed["keywords"]
    return script, changed


def write_script(tour, shots, product_text, out_dir, llm="deepseek"):
    out_dir = Path(out_dir)
    prompt = build_prompt(tour, shots, product_text)
    (out_dir / "prompt.md").write_text(prompt, encoding="utf-8")
    target = out_dir / "script.json"
    if llm == "deepseek":
        script = _extract_json(call_deepseek(prompt))
        script, _ = check_against_actions(script, shots, product_text)
        for _ in range(2):                                # 结构性问题（漏截图、字卡太多、字数不对）带着问题重写
            bad = [p for p in validate(script, shots) if any(k in p for k in ("没有用上", "字卡", "汉字数"))]
            if not bad:
                break
            print("  ! 稿子要重写：" + "；".join(bad))
            script = _extract_json(call_deepseek(prompt + "\n\n## 上一版稿子的问题（这次必须改掉）\n" + "\n".join(f"- {p}" for p in bad)))
            script, _ = check_against_actions(script, shots, product_text)
    elif llm == "codex":
        script = _extract_json(call_codex(prompt, out_dir))
    elif llm == "file":
        if not target.exists():
            raise SystemExit(f"已写出 {out_dir/'prompt.md'}；把模型按它生成的 JSON 存成 {target} 再重跑")
        script = _extract_json(target.read_text(encoding="utf-8"))
    else:
        raise ValueError(llm)
    problems = validate(script, shots)
    for p in problems:
        print("  ! 稿子检查：", p)
    script = normalize(script, shots)
    target.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    return script, problems
