---
name: video-analyse
description: 逐帧分析视频、排查格斗/游戏录像 Bug、拆解动作与 UI 动效、定位音画/音效/顿帧/HUD 文字事件，或使用本地 vtool CLI 精确抽帧看图时使用。主会话派发子代理前须先读 SKILL.md（含分片与子代理模型路由，勿跳过由子代理代读）。Analyse video frame by frame, debug combat or UI timing, locate motion/audio/HUD events using vtool; coordinator must read SKILL.md before dispatching subagents.
---

# video-analyse (`vtool`)

## 调度、子代理与汇报策略

- **按量分片（默认只读子代理隔离）**：
  - 1–3 条视频（或预计累计 `≤16` 张图）：委派 **1 个只读子代理**执行抽帧与看图（仅查 1–2 帧或无法派子代理时可直接执行）；
  - `≥4` 条视频且预计累计 `>18–20` 张图：拆为 **2 个并发只读子代理**（A/B 对照组如旧版/新版同名片段必须分进同一分片），将单子代理累计图数压在 20 张红线内。
- **子代理模型路由**：用户显式指定优先；Antigravity (`agy`) 默认用 `self` 子代理并传 `Model: "Gemini Helium (Low)"`（当前构建不支持时回退 `inherit`）；OpenCode (`opencode`) 默认用 `subagent` 工具并指定 `agent: "video-analyst"`（预设 `litellm/gpt-6.2-sol#medium`，若该 agent 未安装则回退继承主会话模型）；其他 Harness 默认继承主会话模型（`inherit` / 省略）。
- **落盘报告 + 极简交接**：子代理将完整逐帧诊断表、精确帧号/时间戳、截图目录与关键图路径写入独立报告文件（`agy` 写 `<artifact_dir>/scratch/video-report-<短名>.md`，其他写 `~/.cache/video-analyse/reports/...`），回传主会话仅给「报告路径 + 截图目录路径（`image_dir`）+ 1 句总结论 + 5–8 条单行关键发现（带精确 `f=` 与最关键 1–2 张原图路径）」。主会话直接附链接并基于摘要回复，**严禁重抄全文**；进入代码 Debug 时可按需回读报告指定段落、同目录邻近帧或 1:1 原图。
- **同回合纪律**：每轮简报与工具调用同回合发出，不做纯文本停顿。

## CLI 调用入口（零绝对路径）

优先调用本 `SKILL.md` 同级目录下的 `scripts/vtool`（系统 `PATH` 已安装 `vtool` 亦可直调），视频路径传绝对路径：

```bash
<skill_dir>/scripts/vtool <inspect|digest> <abs_video_path> [more_videos...] [options]
```

> `<skill_dir>` 为当前加载的 `SKILL.md` 所在目录；`scripts/vtool` 自动解析软链、补齐 `PATH` 并直调仓库内 `.venv/bin/vtool`。

## 看图与排障纪律

1. **路由**：`≤5s` 短片或已知位置直接 `inspect`（`>5s` 省略 `--at` 会报错）；长片或未知位置先 `digest` 取候选区间再 `inspect --at`。
2. **两级网格（防出图爆炸与细节压糊）**：
   - 批量同构短片先抽 1 帧（`--at 0f --raw`）确认布局与 ROI，再用单次批处理 `inspect <v1> <v2> ...` 按高密预设（如 `gemini` `4x4`）粗扫全片；**粗扫拼图必须用 `MediaResolution="medium"` 读取**（禁止默认 `high` 撑爆上下文），单轮 `read_file` 控制在 **4–8 张图**，避免单轮塞入 12+ 张高密拼图触发注意力稀释。
   - 精查选窗不能只看 `top_deltas`（全画幅最大变化段），须同时参考 `local_peaks`（低全画幅帧差的局部微动线索）与用户问题明确指向的阶段/局部区域；锁定可疑 10–18 帧局部窗口（如 `--at 0f:18f`）后，切 `--grid 3x2` 或 `--raw` 导出 2–4 张 1:1 原图按 `high` 复核（左右分屏对比裁 ROI 时保留双侧对照）。1–3 条视频默认对「问题指向/局部微动窗 + 峰值窗」都做局部 `--roi` 复核；≥4 条批量巡检仍守单子代理 ≤20 图红线，优先对用户点名重点关注或有 `local_peaks` 命中的视频补局部 `--roi` 复核窗。
3. **防盲试脚本**：默认凭 `--baseline` 虚线与 1:1 `--raw` 原图目视定案，禁止无故试错系统 `cv2`/`ffmpeg` 像素追踪脚本；仅当用户明确要求精确像素坐标曲线时，才用仓库内 Python 环境做轻量测量。
4. **按需 `--ask`**：主会话/子代理具备原生视频能力时无需 `--ask`；仅需外部视频模型做长片宏观定位且允许上传素材时使用。

## 命令一：`inspect`（原生逐帧出图与数值表）

支持传入**单个或多个视频路径**（多视频自动并行批处理）。

### `--at <expr>` 选择器语法
- 逗号 `,` 分段，冒号 `:` 起止，无冒号为单点；单位支持 `f`（帧号）、`s`、`ms`、`mm:ss.xxx`，可任意混用并与 `--before`/`--after` 叠加；空时间区间自动吸附最近帧并写 `warnings`。

| 参数 | 说明 | 默认值 |
| --- | --- | --- |
| `<video> [video...]` | 一个或多个视频绝对路径（多视频自动并行批处理） | 必填 |
| `--at <expr>` | 帧/时间选择器（如 `14.5s`、`864f:875f`、`0f:10f,14.2s:14.6s`） | `≤5s` 全片；`>5s` 必填 |
| `--before` / `--after <delta>` | 对每个选中段/点向前或向后外扩（支持 `f`/`s`/`ms`/`mm:ss`） | `0f` |
| `--roi <x1,y1,x2,y2>` | 归一化裁切区 `[0,1]`（原分辨率先裁后拼） | 全画幅 |
| `--raw` | 强制每帧导出独立 1:1 源分辨率 PNG | `≤4` 帧自动开启 |
| `--baseline <Nf>` | 叠加第 `N` 帧参考虚线（前景脚底 `y` 98% 分位 + 水平质心 `x`；复杂背景降级 25/50/75% 网格） | 关闭 |
| `--profile <name>` / `--grid <CxR>` | 覆盖拼图预设或网格（优先级：`--grid` > `--profile` > 环境变量 > `safe`） | 读环境变量，默认 `safe` |
| `--no-diff` / `--no-audio-peaks` | 关闭相邻帧差 `Δ` 或区间音频峰值 | 两者默认开启 |
| `--cfr <fps>` | 显式按固定帧率最近邻重采样（默认保留原始帧率与 PTS） | 关闭 |
| `--out-dir <dir>` | 指定缓存与出图目录 | 工作区 `.cache/video-analyse/<hash>/` |

```bash
# 先探 1 帧确认布局，再多视频并发粗扫（4x4）
<skill_dir>/scripts/vtool inspect /abs/clip1.mp4 --at 0f --raw
<skill_dir>/scripts/vtool inspect /abs/clip1.mp4 /abs/clip2.mp4 --roi 0.05,0.45,0.95,1.0 --profile gemini --no-audio-peaks

# 锁定局部 15 帧窗口切 3x2 + 基线精查，或导出 1:1 原图
<skill_dir>/scripts/vtool inspect /abs/clip1.mp4 --at 0f:15f --roi 0.05,0.45,0.95,1.0 --grid 3x2 --baseline 0f
<skill_dir>/scripts/vtool inspect /abs/clip1.mp4 --at 9f,10f,11f --roi 0.05,0.45,0.95,1.0 --raw
```

**stdout JSON（严格 `≤8KB` 摘要）**：单视频返回 `meta`、`profile`、`grid`、`max_edge`、`image_dir`（截图目录绝对路径）、`images[]`、`top_deltas[]`、`local_peaks[]`（通用空间分块局部微动峰值，含 `frame`/`t`/`roi`/`score`）、`audio_peaks[]`、`baseline`、`warnings[]`、`inspect_json_path`、`manifest_path`（完整 `frames[]` 落盘于 `inspect.json`，避免截断）；多视频返回 `items[]`（每项含同结构摘要与 `ok`/`error`）。

## 命令二：`digest`（重点提取与建索引）

| 参数 | 说明 | 默认值 |
| --- | --- | --- |
| `--ref-sfx <wav>` | 原版音效文件，抗 BGM + 变调短窗互相关定位（受击/弹反） | 关闭 |
| `--watch-roi <x1,y1,x2,y2>` | 监控归一化 ROI 的 RGB 帧间突变（血条/能量槽） | 关闭 |
| `--hitstop` | 格斗顿帧候选检测（连续 3–12 帧低帧差 + 邻近音频 onset） | 关闭 |
| `--ocr-roi <x1,y1,x2,y2>` | 变化驱动的高帧率局部文字索引（保留 2–5 帧瞬时闪现） | 关闭 |
| `--ocr-fast` | 与 `--ocr-roi` 联用，切换 Apple Vision `.fast`（仅英文/数字） | 关闭 |
| `--ask "<prompt>"` | 按需无头调用外部视频模型做宏观区间定位（默认零外部调用） | 关闭 |
| `--model <provider:name>` | 覆盖 `--ask` 后端（如 `gemini:gemini-helium`、`openai:MiniMax-M4`） | 读环境变量 |
| `--out-dir <dir>` | 指定 `manifest.json` 输出目录 | 同 `inspect` |

```bash
<skill_dir>/scripts/vtool digest /abs/match.mp4 --ref-sfx /abs/hit.wav --hitstop --watch-roi 0.05,0.03,0.45,0.09
<skill_dir>/scripts/vtool digest /abs/ref.mp4 --ask "标出连招起手、命中顿帧与 UI 动效区间"
```

**stdout JSON（严格 `≤4KB`）**：`meta`、`warnings[]`、`events[]`（`kind`/`t_start`/`t_end`/`start_frame`/`end_frame`/`score`/`text`）、`manifest_path`。

## 运行时环境变量速查

- `VTOOL_PROFILE`：`gemini`/`deepseek`/`qwen`（2048, `4x4`）、`gpt`/`grok`（2048, `4x3`）、`claude`/`kimi`（1568, `3x3`）、`minimax`（1288, `3x2`）、`safe`（默认 1280, `3x2`）；`VTOOL_MAX_EDGE` / `VTOOL_GRID` 单项微调；`VTOOL_INLINE_BUDGET_BYTES` 调整 `inspect` stdout 字节上限（默认 `8192`）。
- `VTOOL_OCR_ENGINE`：`auto`（macOS 优先 Apple Vision，非 macOS 走 RapidOCR）| `vision` | `rapid`。
- `VTOOL_ASK_MODEL` / `VTOOL_ASK_BASE_URL` / `VTOOL_ASK_API_KEY` / `VTOOL_ASK_DIALECT`（`video_url` | `input_video` | `frames_fallback`）。
