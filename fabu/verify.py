"""成片自检：视频参数、音量、逐段配音转写回文字和稿子对比（DeepSeek ASR）。

  python -m fabu.verify out/11-xiaohai-riji
"""
import difflib
import json
import os
import re
import subprocess
import sys
import wave
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fabu.ledger import LEDGER  # noqa: E402


def han(s):
    return re.sub(r"[^一-鿿0-9a-zA-Z]", "", s)


def asr(wav):
    import time
    for k in range(8):  # 走本机代理时偶尔断连接，重试几次
        try:
            with open(wav, "rb") as f:
                r = httpx.post("https://api.deepseek.com/v1/tools/asr", timeout=180,
                               headers={"Authorization": f"Bearer {os.environ['DEEPSEEK_API_KEY']}"},
                               files={"file": (Path(wav).name, f, "audio/wav")})
            r.raise_for_status()
            break
        except (httpx.TransportError, httpx.HTTPStatusError) as e:
            if k == 7 or (isinstance(e, httpx.HTTPStatusError) and e.response.status_code < 500):
                raise
            print(f"  ! 转写请求失败，{3 * (k + 1)} 秒后重试：{str(e)[:80]}")
            time.sleep(3 * (k + 1))
    with wave.open(str(wav), "rb") as w:
        LEDGER.add_asr(w.getnframes() / w.getframerate())
    return r.json()["text"]


def _cut(out, i):
    spans = json.loads((out / "build_narration.json").read_text(encoding="utf-8"))
    a, b = spans[i]
    dst = out / "build" / f"nar{i:02d}.wav"
    dst.parent.mkdir(exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(out / "build_narration.wav"), "-ss", f"{a:.3f}",
                    "-to", f"{b:.3f}", str(dst)], check=True)
    return dst


def still_windows(video, min_sec=0.8):
    """画面一动不动超过 min_sec 的时间段 [(开始秒, 时长秒)]。剪辑版要求正片里一个都没有。"""
    err = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(video), "-vf", f"freezedetect=n=0.003:d={min_sec}",
                          "-map", "0:v:0", "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    starts = [float(x) for x in re.findall(r"freeze_start: ([\d.]+)", err)]
    durs = [float(x) for x in re.findall(r"freeze_duration: ([\d.]+)", err)]
    return [[round(a, 2), round(d, 2)] for a, d in zip(starts, durs)]


def review_pack(out):
    """给审片的人（或另一个模型）准备材料：每秒一帧的总览图 + 每句口播的时间和画面处理方式。
    审片者只看这些和 docs/剪辑规范.md，不看制作过程。"""
    out = Path(out)
    for old in out.glob("抽帧_*.jpg"):
        old.unlink()
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(out / "video.mp4"), "-vf",
                    "fps=1,scale=270:480,tile=6x5:padding=4:color=white", "-q:v", "3", str(out / "抽帧_%d.jpg")], check=True)
    sheets = sorted(out.glob("抽帧_*.jpg"), key=lambda p: int(p.stem.split("_")[1]))
    md = ["# 审片包", "", "每张总览图 6 列 × 5 行，每格 1 秒，从左到右、从上到下；第 1 张第一格是第 0 秒，第 2 张从第 30 秒开始。", ""]
    md += [f"- {p.name}" for p in sheets]
    al = out / "对齐检查.txt"
    props = None
    pj = Path(__file__).resolve().parent.parent / "remotion" / "public" / out.name / "props.json"
    if pj.exists():
        props = json.loads(pj.read_text(encoding="utf-8"))
    if props:
        md += ["", "## 每句口播的时间（秒）", "", "| 开始 | 口播字幕 |", "|---|---|"]
        for c in props["captions"]:
            md.append(f"| {c['start']:.1f} | {''.join(p['t'] for p in c['parts'])} |")
        if props.get("spots"):
            md += ["", "## 圈出（口播点名时画面上框出来的区域）", ""]
            md += [f"- {sp['t0']:.1f}–{sp['t1']:.1f} 秒" for sp in props["spots"]]
        if props.get("notes"):
            md += ["", "## 字卡（口播说的事画面上没有时出的要点卡）", ""]
            md += [f"- {nt['t0']:.1f}–{nt['t1']:.1f} 秒：{nt['text']}" for nt in props["notes"]]
    if al.exists():
        md += ["", "## 每句和画面的对应（自动判断）", "", "```", al.read_text(encoding="utf-8").strip(), "```"]
    (out / "审片包.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"审片包：{out / '审片包.md'}（总览图 {len(sheets)} 张）")
    return sheets


def main(out_dir):
    out = Path(out_dir)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                            "stream=codec_name,width,height,sample_rate:format=duration", "-of", "json",
                            str(out / "video.mp4")], capture_output=True, text=True, check=True).stdout
    info = json.loads(probe)
    vol = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(out / "video.mp4"), "-af", "volumedetect", "-vn", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    mean = re.search(r"mean_volume: ([-\d.]+)", vol).group(1)
    peak = re.search(r"max_volume: ([-\d.]+)", vol).group(1)
    plan = json.loads((out / "audio_plan.json").read_text(encoding="utf-8"))
    rows, scores = [], []
    for i, seg in enumerate(plan):
        want = "".join(l["text"] for l in seg["lines"])
        seg_wav = out / "build" / f"seg{i:02d}.wav"
        if (out / "build_narration.wav").exists() and (Path(str(out)) / "build_narration.json").exists():
            seg_wav = _cut(out, i)
        got = asr(seg_wav)
        sc = difflib.SequenceMatcher(None, han(want), han(got)).ratio()
        scores.append(sc)
        rows.append({"seg": i + 1, "want": want, "asr": got, "match": round(sc, 3)})
    report = {"streams": info["streams"], "duration": float(info["format"]["duration"]),
              "mean_volume_db": float(mean), "max_volume_db": float(peak),
              "asr_match_avg": round(sum(scores) / len(scores), 3), "asr_match_min": round(min(scores), 3),
              "still_windows": still_windows(out / "video.mp4"), "segments": rows}
    (out / "verify.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"时长 {report['duration']:.1f}s  平均音量 {mean} dB  峰值 {peak} dB")
    for r in rows:
        print(f"  段{r['seg']} 一致度 {r['match']:.2f}  ASR：{r['asr']}")
    sw = report["still_windows"]
    print("画面死停超过 0.8 秒的地方：" + ("没有" if not sw else "；".join(f"{a} 秒起停了 {d} 秒" for a, d in sw)))
    print(f"配音转写与稿子平均一致度 {report['asr_match_avg']:.2f}（最低 {report['asr_match_min']:.2f}）")
    review_pack(out)
    return report


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from run import load_env
    load_env()
    main(sys.argv[1])
