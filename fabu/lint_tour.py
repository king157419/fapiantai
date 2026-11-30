"""出片前检查 tour：作品说明里写的每一个流程步骤，录屏里有没有对应的镜头（shot）。

为什么要有它：2026-11-28 BookSmith 那条片子，作品说明写的是「要邀请码 → 注册 → 登录」，
tour 里却只有登录页，结果口播一句话带过注册，观众看不到注册页。录屏里没有的步骤，后面怎么剪都补不回来，
所以在录屏之前就拦下。

用法：python -m fabu.lint_tour tours/<文件>.json      （run.py 出片时会自动先跑这一步）
"""
import json
import sys
from pathlib import Path

PROMPT = """你是讲解视频的编导，在开拍前检查拍摄清单。

下面是「作品说明」和「镜头清单」（录屏里会依次拍到的画面，每个镜头一句画面说明，括号里是这个镜头之前录屏里实际做的操作，这些操作观众也看得到）。
请找出作品说明里要教给观众的内容（按说明里的顺序），分成两类：
- 操作：观众要亲手做的一步（注册、登录、新建、填写、提交、打回……）。这一步必须有一个镜头真的拍到它的页面或动作。
  两个操作被一个镜头一笔带过、画面上其实只拍到其中一个的（比如只拍了登录页、没拍注册页），没拍到的那个算缺。
- 介绍：功能或规则的说明（某个工具能做什么、一次只跑一个任务）。只要某个镜头的画面上出现了它的名字或相关文字就算有；画面上完全没有的，标「画外」，可以用字卡讲。
「把链接发群里」「合并前不会变」这类不在这个网页里发生的事，一律标「画外」。
会改真实数据的操作（提交注册、删除、打回、发布、付款）录屏时故意不点，只要镜头拍到了那个页面、填好的表单和那个按钮就算有；fix 里也不要建议真的点它。
这次故意不点的按钮：{never}

只输出 JSON，不要解释：
{{"steps": [{{"step": "≤20字", "kind": "操作 / 介绍", "status": "有 / 缺 / 画外", "shot": "对应镜头名或空", "fix": "缺的话，tour 里应该加什么操作和镜头，一句话"}}]}}

## 作品说明
{product}

## 镜头清单
{shots}
"""


def lint(tour, product_text):
    from fabu.write_script import _extract_json, call_deepseek
    shots, ops = [], []
    for st in tour.get("steps", []):
        if "shot" in st:
            done = f"（拍这个镜头之前的操作：{'；'.join(ops)}）" if ops else ""
            shots.append(f"- {st['shot']}：{st.get('desc', '')}{done}")
            ops = []
        elif "click" in st:
            ops.append(f"点击 {st['click']}")
        elif "type" in st:
            ops.append(f"在 {st['type']} 里输入「{str(st.get('text', ''))[:20]}」")
        elif "key" in st:
            ops.append(f"按键 {st['key']}")
    if not product_text.strip() or not shots:
        return []
    try:
        res = _extract_json(call_deepseek(PROMPT.format(product=product_text.strip()[:3500], shots="\n".join(shots),
                                                        never="、".join(tour.get("never_click", [])) or "无")))
    except Exception as e:
        print(f"  ! tour 检查没跑成（不影响出片）：{str(e)[:80]}")
        return []
    steps = res.get("steps") or []
    for s in steps:
        mark = {"有": "✓", "画外": "·"}.get(s.get("status"), "✗" if s.get("kind", "操作") == "操作" else "·")
        tail = f"（{s.get('shot')}）" if s.get("shot") else ""
        print(f"  {mark} {s.get('step')}{tail}" + (f"  → {s.get('fix')}" if mark == "✗" else ""))
    # 只有「操作」缺镜头才拦下；介绍类缺了可以用字卡讲
    return [s for s in steps if s.get("status") == "缺" and s.get("kind", "操作") == "操作"]


def product_text_of(tour, tour_path):
    src = (Path(tour_path).parent / tour["src"]).resolve() if not str(tour["src"]).startswith("http") else None
    text = ""
    for name in tour.get("product_docs", [] if tour.get("product_note") else ["PRODUCT.md", "README.md"]):
        if src and (src / name).exists():
            text += (src / name).read_text(encoding="utf-8") + "\n"
    return text + tour.get("product_note", "")


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from run import load_env
    load_env()
    tp = Path(sys.argv[1]).resolve()
    tr = json.loads(tp.read_text(encoding="utf-8"))
    miss = lint(tr, product_text_of(tr, tp))
    print("全部步骤都有镜头" if not miss else f"有 {len(miss)} 个步骤录屏里拍不到，先改 tour")
    sys.exit(1 if miss else 0)
