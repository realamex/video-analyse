# video-analyse (`vtool`)

[English](README.md)

面向格斗游戏逐帧 Debug、参考视频动作/UI 动效拆解与通用录屏排查的 **Agent Skill + 本地 Python CLI** 工具（零 MCP 依赖）。

> 核心思路：严格遵循源视频原始帧率与原生 PTS——用 `digest` 提取音画重点与索引，用 `inspect` 按需（或对短片直接）原生逐帧输出胶片条 / 1:1 原图与数值表，交由主会话模型结合代码定案。

## 目录结构

```text
video-analyse/
├── README.md                 # 英文主文档
├── README.zh-CN.md           # 中文参考文档（本文件）
├── pyproject.toml            # uv 依赖（锁定 Python 3.12）与 vtool 命令入口
├── docs/
│   ├── DESIGN.md             # 架构与双命令接口契约
│   └── IMPLEMENTATION.md     # 施工细节、排雷兜底与验收清单
├── skills/
│   └── video-analyse/
│       ├── SKILL.md          # Agent Skill 定义（软链至 ~/.agents/skills/video-analyse，零绝对路径）
│       └── scripts/
│           └── vtool         # 薄 POSIX wrapper：解析软链与 PATH，直调 .venv/bin/vtool
├── scripts/
│   └── bench/                # 多客户端（agy/opencode/grok）无头并发矩阵评测与指标提取
└── src/
    └── video_analyse/        # Python 实现
```

## 安装与全局 Skill 挂载

> **适配范围说明**：目前仅适配并验证了 **macOS + Antigravity CLI (`agy`) + OpenCode**；其余系统（Linux / Windows）与其他 Harness（Claude Code、Grok Build、Codex 等）未做充分测试，可能需要自行排查跑通。

### 1. 前置依赖与本地环境
- 先安装 [`uv`](https://docs.astral.sh/uv/)（`brew install uv` 或 `curl -LsSf https://astral.sh/uv/install.sh | sh`）；执行 `uv sync` 会自动拉取 **Python 3.12**（锁定版本以规避 Python 3.13 + `librosa 1.1.0` 的已知 `SIGSEGV`，无需手动安装 Python）。
- 无需额外安装系统 `ffmpeg`（`av` 自带 FFmpeg wheel；拼图渲染纯走 `Pillow`，不依赖 Homebrew `ffmpeg drawtext`）。Linux 极简环境使用 `--ref-sfx` 时可能需要系统库 `libsndfile1`。
- `skills/video-analyse/scripts/vtool` 为 POSIX `/bin/sh` 包装脚本（原生 Windows 建议走 WSL，或直接调用 `.venv\Scripts\vtool.exe`）。

```bash
cd ~/video-analyse
uv sync                      # 安装核心依赖（PyAV / Pillow / librosa / 双协议 SDK；macOS 自动装 Apple Vision OCR）
# 按需安装可选扩展：
# uv sync --extra ocr-rapid  # Linux/Windows 必装，或 macOS 遇到艺术字体时的 RapidOCR 兜底
# uv sync --extra asr        # mlx-whisper 语音词级时间戳（Apple Silicon）
# uv sync --extra sep        # audio-separator 强 BGM 音轨分离（锁定 samplerate>=0.2.4）
```

### 2. 挂载全局 Skill（软链保持单一真源，零硬编码路径）
```bash
# 通用全局目录（已在 Antigravity CLI 与 OpenCode 下验证）
ln -s <repo>/skills/video-analyse ~/.agents/skills/video-analyse

# 若使用 Claude Code 且未自动扫描 ~/.agents/skills，可额外补软链：
# ln -s <repo>/skills/video-analyse ~/.claude/skills/video-analyse

# 可选：若希望在终端直接输入 vtool，可将仓库内可执行入口软链至 ~/.local/bin
# 注意（macOS）：请确保 ~/.local/bin 在 PATH 中排在 /usr/bin 之前，以免命中系统自带的 /usr/bin/vtool Mach-O 工具
# （Agent 通过 skills/video-analyse/scripts/vtool 调用时会自动跳过 /usr/bin/vtool）。
# ln -s <repo>/.venv/bin/vtool ~/.local/bin/vtool
```

### 3. 可选：为 OpenCode 配置独立视频分析子代理（`video-analyst`）
`SKILL.md` 默认让 OpenCode 调 `agent: "video-analyst"`（未配置时自动回退继承主会话模型）。如需指定独立视觉模型，可创建 `~/.config/opencode/agents/video-analyst.md`：

```markdown
---
description: 专用于 video-analyse 的默认只读视频逐帧分析子代理。
mode: subagent
hidden: true
model: <provider>/<your-vision-model>
permissions:
  - { action: subagent, resource: "*", effect: deny }
  - { action: edit, resource: "*", effect: deny }
  - { action: edit, resource: ".cache/video-analyse/*", effect: allow }
  - { action: write, resource: "*", effect: deny }
  - { action: write, resource: ".cache/video-analyse/*", effect: allow }
---

按 `video-analyse` Skill 使用 `vtool` 完成视频抽帧、看图与逐帧分析，仅将报告写入 `~/.cache/video-analyse/` 目录。
```

## 部署配置（按主力模型逐模型对齐）

工具**默认零配置即可纯本地运行**（回退至 `safe` 预设：≤1280px、`3×2`）。为了在不触发各家模型视觉压缩红线的前提下最大化单页信息密度，建议部署时通过 `VTOOL_PROFILE` 逐模型对齐，将对应配置写入 `~/.zshrc`：

### 预设档位一览（`VTOOL_PROFILE`）

| `VTOOL_PROFILE` | 最大长边 | 默认分页 | 原生视频能力 | 适用主力模型与说明 |
| --- | --- | --- | --- | --- |
| `gemini` | `2048px` | `4×4` (16格) | 有（音画） | Gemini 4（Antigravity / Gemini API），日常可不走 `--ask` |
| `claude` | `1568px` | `3×3` (9格) | 无 | Claude 系列，精准卡在 1568px 缩放红线内；长片推荐配 `--ask` |
| `gpt` | `2048px` | `4×3` (12格) | 无 | GPT / Astra，长片推荐配 `--ask` |
| `grok` | `2048px` | `4×3` (12格) | 无（仅读图） | Grok 4.7（单图 `high` ≤25MiB），长片推荐配 `--ask` |
| `deepseek` | `2048px` | `4×4` (16格) | 无（仅读图） | DeepSeek V4.1 Flash 1214（支持 `original`/`high` 读图），长片推荐配 `--ask` |
| `qwen` | `2048px` | `4×4` (16格) | 有（无独立音频） | Qwen 4（`qwen4-max/plus/flash`），日常可不走 `--ask` |
| `kimi` | `1568px` | `3×3` (9格) | 有（1M 上下文） | Kimi K3.2 Flash（注：API 拒收公网 URL，需 base64 或 `ms://`） |
| `minimax` | `1288px` | `3×2` (6格) | 有（无声画面） | MiniMax M4 / M3.1-Flash，精准卡在 `high` 档 1288px 红线内 |
| `safe`（默认） | `1280px` | `3×2` (6格) | — | 未配置或混合多模型切换时的安全最大公约数 |

> 如需微调，可用 `VTOOL_MAX_EDGE` 与 `VTOOL_GRID`（如 `3x2`、`4x3`）单独覆盖预设中的某一项。

### 模板 A：主力具备原生视频能力（Gemini 4 / Qwen 4 / Kimi 3.2）
日常可直接使用主会话自身能力看片，仅在需要无头批量探路时走 `--ask`：
```bash
export VTOOL_PROFILE="gemini"                 # 或 qwen / kimi
export VTOOL_ASK_MODEL="gemini:gemini-helium" # 可选：无头探路默认走 Helium
# 需已配置 GEMINI_API_KEY
```

### 模板 B：主力仅具备读图能力（Claude / GPT / Grok 4.7 / DeepSeek 1214）
长片宏观音画探路通过 `--ask` 委托给外部视频模型，主会话拿到时间戳后直接 `inspect` 逐帧看图：
```bash
export VTOOL_PROFILE="claude"                 # 或 gpt / grok / deepseek
export VTOOL_ASK_MODEL="gemini:gemini-helium" # 委托 Gemini 处理长视频音画探路
export GEMINI_API_KEY="your-gemini-key"
```

### 模板 C：主力为 MiniMax（M4 / M3.1-Flash）或走 OpenAI 兼容视频接口
```bash
export VTOOL_PROFILE="minimax"                # ≤1288px, 3×2
export VTOOL_ASK_MODEL="openai:MiniMax-M4"
export VTOOL_ASK_BASE_URL="https://api.minimax.cn/v1"
export VTOOL_ASK_API_KEY="your-minimax-key"
export VTOOL_ASK_DIALECT="video_url"          # 可选: video_url | input_video | frames_fallback
```

### 模板 D：使用第三方中转网关（若网关静默丢弃视频块）
```bash
export VTOOL_PROFILE="safe"
export VTOOL_ASK_MODEL="openai:your-vlm-model"
export VTOOL_ASK_BASE_URL="https://your-gateway/v1"
export VTOOL_ASK_API_KEY="your-key"
export VTOOL_ASK_DIALECT="frames_fallback"    # 自动将视频转为稀疏关键帧 image_url 发送
```

### 完整环境变量参考

| 环境变量 | 说明 | 默认值 / 探测优先级 |
| --- | --- | --- |
| `VTOOL_PROFILE` | 逐模型拼图预设：`gemini`/`claude`/`gpt`/`grok`/`deepseek`/`qwen`/`kimi`/`minimax`/`safe` | `safe`（≤1280px、`3×2`） |
| `VTOOL_MAX_EDGE` | 单独覆盖预设的最大长边像素（如 `1600`；CLI `--profile` 优先于环境变量） | 继承 `VTOOL_PROFILE` |
| `VTOOL_GRID` | 单独覆盖预设的分页网格（如 `3x2`、`4x3`；CLI `--grid`/`--profile` 优先于环境变量） | 继承 `VTOOL_PROFILE` |
| `VTOOL_OCR_ENGINE` | `--ocr-roi` 引擎路由：`auto` / `vision`（macOS Apple Vision） / `rapid`（RapidOCR） | `auto` |
| `VTOOL_CACHE_DIR` | `manifest.json` 与出图缓存根目录 | 当前工作区 `.cache/video-analyse/`（工作区外回退 `~/.cache/video-analyse/`） |
| `VTOOL_INLINE_BUDGET_BYTES` | `inspect` stdout 单行 JSON 字节上限（防 Harness 截断；推荐 `agy` `8192`、`grok` `18432`、`claude` `24576`、`opencode` `32768`） | `8192` |
| `VTOOL_ASK_MODEL` | `--ask` 后端模型（`gemini:<name>` 或 `openai:<name>`） | `--model` > `VTOOL_ASK_MODEL` > `GEMINI_API_KEY` > `OPENAI_API_KEY` |
| `VTOOL_ASK_BASE_URL` | `openai-compat` 自定义 Base URL | 回退 `OPENAI_BASE_URL` |
| `VTOOL_ASK_API_KEY` | `--ask` 专用 Key | 回退 `GEMINI_API_KEY` / `OPENAI_API_KEY` |
| `VTOOL_ASK_DIALECT` | OpenAI 兼容层视频块方言：`video_url` / `input_video` / `frames_fallback` | `video_url` |

## 使用方式

Agent 会通过 `SKILL.md` 同级目录下的 `scripts/vtool` 自动定位仓库 `.venv/bin/vtool` 并补齐 `PATH`（手动在终端执行可使用 `<repo>/skills/video-analyse/scripts/vtool ...` 或已软链的 `vtool ...`）。

### 1. 短片（≤5s）或已知位置：直接 `inspect` 原生逐帧分析
`--at` 统一支持**帧号（`f`）与时间（`s`/`ms`/`mm:ss`）**，逗号分段、冒号起止、无冒号单点，且可任意叠加 `--before`/`--after` 偏差（若时间区间无帧，自动吸附最近帧并告警）：

```bash
# 短片全片原生逐帧 + 裁出下半身 ROI + 叠加 f=0 脚底基线虚线
vtool inspect clip.mp4 --roi 0.2,0.5,0.8,1.0 --baseline 0f

# 多条短片一次并行批处理（stdout 输出 ≤8KB 摘要，完整逐帧表写入 inspect.json）
vtool inspect clip1.mp4 clip2.mp4 --roi 0.05,0.45,0.95,1.0 --profile gemini --no-audio-peaks

# 时间定位 + 帧偏差（音效在 14.5s，往前看 5 帧、往后看 15 帧）
vtool inspect match.mp4 --at 14.5s --before 5f --after 15f --roi 0.25,0.2,0.75,0.95

# 帧定位 + 时间偏差（引擎日志第 864 帧前后各看 0.25 秒）
vtool inspect match.mp4 --at 864f --before 0.25s --after 0.25s

# 区间 + 帧外扩，或多段混合选择
vtool inspect match.mp4 --at 14.2s:14.6s --before 3f --after 10f
vtool inspect match.mp4 --at 0f:10f,14.5s,864f:868f

# 锁定异常后，导出指定 3 帧的 1:1 源分辨率局部原图（看小字 HUD / Hitbox 线框）
vtool inspect match.mp4 --at 864f,865f,866f --roi 0.25,0.2,0.75,0.95 --raw
```

### 2. 长录像或未知位置：先 `digest` 提重点，再 `inspect` 精查
```bash
# 纯本地确定性信号提取（零 API 费用）：元数据 + PTS 索引 + 顿帧 + 原版受击音效匹配
vtool digest match.mp4 --ref-sfx hit_heavy.wav --hitstop --watch-roi 0.05,0.03,0.45,0.09

# 无原生视频能力的主会话模型，可按需通过 --ask 调外部视频模型宏观定位
vtool digest ref.mp4 --ask "标出所有连招起手、命中顿帧与 UI 动效区间"
```

## 文档索引
- 完整产品与接口契约：[docs/DESIGN.md](./docs/DESIGN.md)
- 底层算法、排雷兜底与施工细节：[docs/IMPLEMENTATION.md](./docs/IMPLEMENTATION.md)
