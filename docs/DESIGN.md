# video-analyse 架构与产品设计文档

> **定位**：面向格斗游戏逐帧 Debug、参考视频动作/UI 动效拆解与通用录屏排查的全局 Agent Skill（纯 `Skill + 本地 Python CLI`，零 MCP 依赖）。  
> **核心理念**：把原视频所有画面帧与音频信息做轻量重点提取，然后按需（或直接）精准逐帧分析；把底层解码、拼图、量化脏活固化在本地脚本中，让任意具备看图能力的主会话大模型（Gemini 4 / Claude / GPT-Astra / Grok 4.7 / DeepSeek 1214 / Qwen 4 / Kimi 3.2 / MiniMax）开箱直达像素级精度。

---

## 1. 整体架构与路由原则

```mermaid
flowchart TD
    V["原始视频 (任意分辨率/原始帧率)"] --> Q{"≤5s 短片或已知位置?"}
    Q -->|"是 (直接逐帧)"| I["vtool inspect: 原生逐帧 ROI 胶片条 / 1:1 原图 + 数值表"]
    Q -->|"否 (长片/未知位置)"| D["vtool digest: 元数据 + PTS索引 + 音画信号 + 可选 --ask"]
    D -->|"输出 manifest.json + ≤4KB 摘要与 [t1,t2]"| I
    I --> M["主会话: read_file 看图 + 对照代码/日志定案"]
    M -.->|"按需追查 2-4 帧 1:1 局部原图"| I
```

### 四条核心设计铁律
1. **严格遵循源视频原始帧率与原生 PTS**：绝不默认强转 60fps（避免 30fps 参考片插重复帧破坏顿帧判定、或 120fps 高刷录像丢帧）。VFR 录屏通过 packet demux 建立精确 `PTS ↔ 源帧号` 映射表，只在显式传 `--cfr <fps>` 时才重采样。
2. **极简双命令 + 极简参数**：只暴露 `digest`（提重点）与 `inspect`（看具体帧）两个命令；`inspect` 固定按原生逐帧（无 `step`）、统一单一定位参数（`--at`）+ 非对称偏差（`--before`/`--after`），彻底消除参数选择心智负担。
3. **双轨交付（图 + 文本数值表）**：每次 `inspect` 除输出接触表/原图外，同步输出每帧的帧差 `Δ`、音频峰值帧、可选像素基线/ROI 量化表，消除 VLM 纯肉眼数帧或估像素位移的误差。
4. **逐模型外层对齐 + 安全默认兜底**：不指望模型每次调用都手算视觉编码器的分辨率红线；外层通过 `VTOOL_PROFILE`（及可选 `VTOOL_MAX_EDGE` / `VTOOL_GRID`）按主力模型一次性对齐最佳拼图规格，未配置时默认回退 `safe` 档（≤1280px、`3×2`），模型调用时只传业务语义参数。

---

## 2. 双命令 CLI 契约

工具统一入口命令为 `vtool`（由独立仓库内的 `uv` 虚拟环境驱动；Agent 通过 `skills/video-analyse/scripts/vtool` 薄 wrapper 自动解析软链与 `PATH` 调用，不在 `SKILL.md` 中硬编码绝对路径）。

### 2.1 统一选择器语法（`--at`，帧号与时间完全合一）
所有位置与偏差参数均采用带单位后缀语法：
- **`f`**：帧号或帧数偏差（如 `864f`、`5f`）
- **`s` / `ms` / `mm:ss.xxx`**：时间或时间偏差（如 `14.5s`、`250ms`、`0:14.5`）

`--at` 的分段规则：
- **逗号 `,` 分隔多个独立段落或单点**；
- **段落内用冒号 `:` 分隔起止点**（起止可混用单位，如 `14.2s:900f`）；
- **不写冒号等于该单点**（如 `864f`、`14.5s`）；
- `--before` / `--after` 可对每个选中段/点按任意时间或帧单位做外扩；
- **空覆盖兜底**：若某时间范围落在相邻两帧 PTS 间隙中导致覆盖 0 帧，自动选取时间上**最近的 1 帧**，并在 stdout 的 `warnings` 字段返回明确告警。

示例：
- 单点 + 偏差：`--at 14.5s --before 5f --after 15f`、`--at 864f --before 0.25s --after 0.25s`
- 多离散帧：`--at 864f,865f,866f`
- 区间 + 外扩：`--at 14.2s:14.6s --before 3f --after 10f`
- 多段混合：`--at 0f:12f,14.5s,864f:870f`

### 2.2 命令一：`vtool digest <video>`（重点提取与建索引）
合并元数据探测、VFR PTS 建表、本地音画信号提取与按需宏观视频理解：

| 参数 | 说明 | 默认值 |
| --- | --- | --- |
| `<video>` | 视频路径 | 必填 |
| `--ask "<prompt>"` | 按需无头调用外部视频模型做宏观定位（模型无关，双协议可配，由主会话自行决定是否使用） | 不调用（零费用） |
| `--model <spec>` | 临时覆盖 `--ask` 后端模型（如 `gemini:gemini-helium`、`openai:MiniMax-M4`） | 探测 `VTOOL_ASK_MODEL` > `GEMINI_API_KEY` > `OPENAI_API_KEY` |
| `--ref-sfx <wav>` | 提供游戏原版音效文件，执行抗 BGM + 变调短窗匹配定位（如受击/弹反） | 关闭 |
| `--watch-roi <x1,y1,x2,y2>` | 盯死指定归一化 ROI（如 HUD 血条），检测单帧突变事件 | 关闭 |
| `--hitstop` | 开启格斗顿帧候选检测（音频 onset 尖峰 + 连续 3–12 帧 `Δ ≈ 0`） | 关闭 |
| `--ocr-roi <x1,y1,x2,y2>` | 变化驱动的高帧率局部文字索引（保留 2–5 帧瞬时闪现；macOS 默认 Apple Vision，非 macOS/艺术字可走可选 RapidOCR） | 关闭 |
| `--ocr-fast` | 开启 Apple Vision `.fast` 模式（5.9–8.6ms/次，仅适用于纯英文/数字 HUD，不支持中文） | 关闭（默认 `.accurate`） |
| `--asr` | 使用可选 `mlx-whisper` 提取带词级时间戳的语音文本 | 关闭 |
| `--out-dir <dir>` | 指定缓存与产物输出目录 | 工作区可控缓存目录 |

**输出契约**：
- 持久化写入 `<out_dir>/manifest.json`（完整 `PTS ↔ 帧号` 表、所有原始信号曲线与事件列表）。
- stdout 严格输出 **≤4KB 紧凑 JSON**（元数据、VFR 告警、Top-K 候选事件时间窗 `[t_start, t_end]` + 对应帧号区间、`manifest_path`），绝不灌爆主会话上下文。

### 2.3 命令二：`vtool inspect <video> [<video> ...]`（原生逐帧出图与数值表）
固定原生逐帧（无 `step` 概念），支持单视频或多视频并行批处理，合并接触表生成、ROI 裁切、1:1 原图导出与逐帧量化表：

| 参数 | 说明 | 默认值 |
| --- | --- | --- |
| `--at <expr>` | 统一帧/时间选择器（逗号分段、冒号起止、无冒号单点） | 省略时对 ≤5s 短片默认全片 |
| `--before <delta>` / `--after <delta>` | 对选中段/点做前/后偏差外扩（支持 `f`/`s`/`ms` 任意混搭） | `0f` |
| `--roi <x1,y1,x2,y2>` | 归一化裁切区域（先裁后拼，消除背景浪费、放大角色/脚部/UI 细节） | 全画幅 |
| `--raw` | 强制每帧输出独立 1:1 源分辨率原图（不拼胶片条，专治小字 HUD / 像素级穿模） | 自动判定（总帧数 ≤4 默认开） |
| `--profile <name>` | 拼图预设档位（`gemini`/`claude`/`gpt`/`grok`/`deepseek`/`qwen`/`kimi`/`minimax`/`safe`） | 读 `VTOOL_PROFILE`，默认 `safe` |
| `--grid <CxR>` | 显式覆盖每页网格（如 `3x2`、`4x3`） | 读 `VTOOL_GRID` 或预设值 |
| `--baseline <frame>` | 叠加指定参考帧的辅助虚线（自动提取前景脚底 `y` 98% 分位与水平质心 `x`；背景复杂时降级为 25%/50%/75% 虚线网格） | 关闭 |
| `--diff` | 每格标题叠加相邻帧差 `Δ`，并打印帧差数值表 | 开启 |
| `--audio-peaks` | 附带该区间内的音频 onset 峰值帧列表（供无音频模型对齐音画卡点） | 有音轨时开启 |
| `--cfr <fps>` | 仅在确需对齐固定引擎 tick 时显式重采样（默认禁用，遵循原始帧率） | 关闭 |

**输出契约（`≤8KB` 摘要防截断，可由 `VTOOL_INLINE_BUDGET_BYTES` 按 Harness 覆盖）**：
- 完整逐帧表（`frames[]`）原子持久化至 `<inspect_dir>/inspect.json`，避免多视频/长区间把 Agent stdout 撑爆触发截断回读。
- stdout 严格一次性输出紧凑单行 JSON（默认预算 `8192B`，适配最紧的 9KB Harness 截断线）：单视频含 `meta`、`profile`、`grid`、`max_edge`、`image_dir`（截图目录绝对路径）、`images[]`、`top_deltas[]`、`local_peaks[]`（通用空间分块局部微动峰值，最多 5 条，含 `frame`/`t`/`roi`/`score`，把低全画幅帧差的 2–4px 局部微动从主体大位移中独立捞出，不向画面叠加任何热力图或坐标层）、`audio_peaks[]`、`baseline`、`warnings[]`、`inspect_json_path`、`manifest_path`；多视频返回 `items[]`（每项含同结构摘要与 `ok`/`error`，超预算时优先公平缩容每项的 `top_deltas`/`local_peaks` 条数而非一刀切清空，仅仍超限时落盘 `batch_inspect.json`；任意子项失败返回非零退出码）。

**小字 UI / 像素级微动可读性保障**：
- `1280px 3×2` 单格宽约 420px，1080p 下 24px UI 字会缩至 ~5.3px（低于 VLM 可读阈值 10–15px），且粗边框会干扰邻格文字识别。
- 因此明确约定：**全画幅 `3×2` 仅用于宏观动作与区间扫视，采用细分隔线避免视觉干扰**；查看 HUD 数字、Hitbox 线框或 2–3px 脚部微动时，必须使用 `--roi`（先裁后拼）或 `--raw` 导出 1:1 局部原图。

---

## 3. `manifest.json` 与缓存策略

### 3.1 缓存落盘位置（避开 `/tmp` 权限弹窗）
- 默认落在**当前工作区下的 `.cache/video-analyse/<video_hash>/`**（若不在项目目录内，则回退至 `~/.cache/video-analyse/<video_hash>/`），支持 `VTOOL_CACHE_DIR` 或 `--out-dir` 显式覆盖。
- `<video_hash>` 由 `file_size + mtime + path_basename` 生成，同一录像多轮 `inspect` 直接复用已建好的 `manifest.json`（含 `PTS` 表与音频缓存），零重复扫描。

### 3.2 `manifest.json` 核心结构
```json
{
  "version": "1.0",
  "video_path": "/abs/path/to/clip.mp4",
  "meta": {
    "width": 960,
    "height": 360,
    "rotation": 0,
    "native_fps": 60.0,
    "is_vfr": false,
    "total_frames": 47,
    "duration_s": 0.7833,
    "has_audio": false
  },
  "pts_index": [0.0, 0.01667, 0.03333],
  "signals": {
    "diff_peaks": [{"frame": 12, "t": 0.2, "delta": 0.142}],
    "hitstops": [{"start_frame": 14, "end_frame": 19, "len_frames": 6}],
    "audio_onsets": [{"frame": 13, "t": 0.216, "strength": 0.91}],
    "sfx_matches": [{"ref": "hit_heavy.wav", "frame": 13, "score": 0.87, "pitch_semitones": 0.5}],
    "roi_changes": []
  },
  "ai_scan": {
    "provider": "gemini",
    "model": "gemini-helium",
    "events": []
  }
}
```

---

## 4. 两大核心场景走法速查

- **场景 A：格斗录像逐帧 Debug**
  - ≤5s 短片（如单个步法/招式 rollout）：直接 `vtool inspect clip.mp4 --roi ... --baseline 0f`，1 轮拿到原生逐帧胶片条 + 数值表；锁定异常 2–4 帧后再 `vtool inspect clip.mp4 --at 12f,13f,14f --roi ... --raw`。
  - 长对战录像：先 `vtool digest match.mp4 --ref-sfx hit.wav --hitstop`（或 `--watch-roi` 血条）秒级定位异常区间，再 `vtool inspect match.mp4 --at 14.5s --before 5f --after 15f`。
- **场景 B：参考视频动作 / UI 动效设计拆解**
  - 若主会话无原生视频能力，先 `vtool digest ref.mp4 --ask "拆解核心招式节奏、音画卡点与UI动效区间"`（有原生视频能力的主会话可跳过 `--ask` 自行看片）；拿到关键区间后用 `vtool inspect ref.mp4 --at 12.1s:12.8s --roi ... --audio-peaks` 交给主会话反推前摇/判定/顿帧/后摇帧数与缓动曲线。
