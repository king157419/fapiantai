# 点击演示视频（无声版）

给网页作品出「点击演示」视频：真实录屏 + 只在点击/打字时平滑推近 + 重画鼠标和点击波纹 + 少量步骤标题 + 结尾字卡。没有配音，不调用任何付费接口。

做法照搬公开的 AI 剪辑技能，不是自己发明的：
- 镜头算法：CursorCam（github.com/Avijit07x/cursorcam，`src/camera/plan.ts`）——只在点击、打字、指定悬停时推近，2 秒内同一片区域的操作并进一个镜头，镜头用临界阻尼平滑移动，滚动时回全景，翻页硬切。
- 版式：sergio-gimenez/demo-video-skill（HyperFrames）——窗口放在背景上、步骤标题少而短（约 5 秒、不编号、不放字幕）、跳过的等待用一个小提示条、结尾一张字卡。
- 我们只多加了一条：点了就翻页的点击不推近（用户嫌「无意义运镜」）。

## 三步

```bash
cd D:/desk/claudex/27
# 1. 录屏（要先把作品的网站跑起来）
PYTHONUTF8=1 D:/conda/miniconda3/python.exe demo/take.py demo/steps/<名字>.json out/demo/<名字>
# 2. 算镜头（同一段录屏可以算出好几个版本）
PYTHONUTF8=1 D:/conda/miniconda3/python.exe demo/plan.py out/demo/<名字> <版本名> [选项]
# 3. 渲染
cd remotion && npx remotion render src/index.jsx Demo ../out/demo/<名字>/<名字>_<版本名>.mp4 --props=../out/demo/<名字>/props_<版本名>.json --crf=18
```

`plan.py` 选项：`--bg paper|aurora`（清新纸色 / CursorCam 默认的蓝紫渐变）、`--captions acts|none`（要不要步骤标题）、`--format landscape|vertical`、`--no-zoom`（完全不推拉）、`--nav-zoom`（翻页的点击也推近，CursorCam 原样）、`--max-zoom 2`、`--end "主句｜副句"`（结尾字卡）。

## 写分镜步骤（`demo/steps/<名字>.json`）

```json
{"url": "http://127.0.0.1:18299/booksmith/login", "viewport": [1280, 800], "scale": 2,
 "never_click": ["打回重做", "注册并登录"],
 "steps": [
   {"act": "用邀请码注册", "sub": "邀请码、用户名、两遍密码"},
   {"click": "header a[href$='/register']"},
   {"type": "K7QM-2XPA-9WDN", "into": "input[name=code]"},
   {"hover": "form button.btn-primary", "zoom": 1.7, "pauseAfter": 1500},
   {"select": "第 1 章 大语言模型概述", "in": "select[name=chapter]"},
   {"scroll": {"to": "section.card:has-text('改动对比')", "block": "start"}, "pauseAfter": 2800},
   {"cut_start": true}, {"click": "nav a[href$='/tasks']"}, {"cut_end": "几分钟后 · 做完了"}
 ]}
```

- 动作：`click`、`hover`（可带 `zoom` 倍数、`frame` 选择器 = 悬停时框住的范围、`at` [横, 纵] 比例 = 鼠标停在元素的哪儿）、`type` + `into`（先点输入框再逐字打）、`select` + `in`（下拉框按文字选）、`scroll`（`to` 选择器 + `block` start/center，或 `by` 像素）、`pause`（毫秒）、`act` + `sub`（步骤标题，出现约 4.6 秒）、`cut_start` / `cut_end`（中间这段等待剪掉，`cut_end` 的文字做提示条）。
- 每步默认停 700 毫秒，`pauseAfter` 改（单位毫秒）。要观众看清的地方停 1500–2800。
- 会改真实数据的按钮（提交注册、删除、打回、发布）不要点：`hover` 到它上面就行，并写进 `never_click`。
- 选择器先用 Playwright 打开页面查清再写，不要猜。运行时打印「第 N 步没做成」就是选择器错了，修好再录。
- 窗口顶栏写「BookSmith 教材协作」，不显示网址（内部工具不对外放网址）。

## BookSmith 演示网站

本机演示实例（假流水线，不花钱）：`D:/tmp/bsdemo/`。`seed2.py` 重置演示数据（王同学有一条做完、待审核的「书稿维护」任务 #3，可以打回；邀请码 K7QM-2XPA-9WDN），`run.py` 启动在 `http://127.0.0.1:18299/booksmith`。演示账号：王同学 / demo-pass-2026（只在本机演示数据里）。

## 交片

不自己给自己打分。把几个版本放在一起交给用户看，说清每版差在哪。

## 踩过的坑

- 查页面结构、写选择器：直接写一个 Python + Playwright 小脚本跑（`channel="chrome"`、`args=["--no-proxy-server"]`），不要用代理工具自带的浏览器子任务或后台任务（Antigravity 11-29 卡死 38 分钟一个文件没写）。
- `goto` / 等页面一律用 `wait_until="load"`，不要用 `networkidle`：任务页有实时进度连接，永远等不到「网络空闲」。
- `pauseAfter`、`pause` 单位是毫秒。
- 已经查好的 BookSmith 选择器都在 `demo/steps/booksmith.json` 里，可以直接用（分镜顺序、停留、推近要自己设计）。
- Antigravity 无人值守出一条片约 35 分钟（11-29 实测：写分镜 + 录三遍 + 渲染）。从 C:/Users/king 运行：`agy -p "<任务>" --add-dir D:/desk/claudex/27 --add-dir D:/tmp --settings <文件> --model gemini-4-carbon-high --print-timeout 3000s`，设置文件写 `{"enableTerminalSandbox": false, "permissions": {"allow": ["command(*)", "read_file(D:/desk/claudex/27)", "write_file(...)"]}}`——只对这一次生效，不改它的全局设置。
