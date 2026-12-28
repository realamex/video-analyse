# video-analyse 施工细节与实施文档

> 本文档承接 [DESIGN.md](./DESIGN.md) 中的产品与 CLI 契约，聚焦**目录结构、依赖锁定、社区排雷后的底层避坑实现与分阶段验收标准**。同一规范仅在 DESIGN.md 定义一次，本文不再重复。

---

## 1. 目录结构与模块划分

独立仓库位于 `~/video-analyse/`，通过软链挂载至全局 Skill 目录（`~/.agents/skills/video-analyse -> ~/video-analyse/skills/video-analyse`）：

```text
~/video-analyse/
├── README.md                 # 使用与按模型分类的环境变量配置说明
├── pyproject.toml            # uv 管理的依赖与命令行入口 (vtool)
├── docs/
│   ├── DESIGN.md             # 架构与接口契约（单一事实来源）
│   └── IMPLEMENTATION.md     # 本文件：施工细节与验收清单
├── skills/
│   └── video-analyse/
│       ├── SKILL.md          # 面向 Agent 的自包含触发规则、子代理策略与完整 CLI 用法速查（零绝对路径）
│       └── scripts/
│           └── vtool         # 薄 POSIX wrapper：realpath 解析软链 + 补齐 PATH + 优先直调 .venv/bin/vtool
├── src/
│   └── video_analyse/
│       ├── __init__.py
│       ├── cli.py            # 双命令入口 (digest / inspect) 与统一 --at 选择器解析
│       ├── manifest.py       # 缓存目录解析、manifest.json 读写与 PTS↔帧号双向查询
│       ├── decoder.py        # PyAV (-genpts) demux 建表 + 精确 PTS seek + 旋转/SAR 矫正
│       ├── signals.py        # 帧差 Δ、顿帧候选、HUD ROI 突变、像素量化表
│       ├── audio.py          # PyAV 提 PCM + librosa HPSS/onset + 多 Pitch 短窗 SFX 匹配
│       ├── render.py         # 纯 Pillow 接触表分页、细分隔线、帧号/基线虚线/ROI 裁切
│       ├── ask.py            # 模型无关 --ask 双协议适配器 (google-genai + openai-compat)
│       └── ocr_asr.py        # 变化驱动高帧率 OCR (macOS Apple Vision + 可选 RapidOCR) 与可选 mlx-whisper
├── scripts/
│   └── bench/                # 多 Harness 无头并发矩阵评测（run-one.sh / run-matrix.sh / extract.py / prompts）
└── tests/
    └── test_smoke.py         # 单元测试（--at 语法、空区间告警、VFR seek、尺寸红线、批处理与 wrapper）
```

---

## 2. 运行环境与依赖锁定（吸收 FCR 社区排雷结论）

- **环境管理**：使用 `uv` 在仓库内维护独立 `.venv`，**强制锁定 Python 3.12**（`requires-python = ">=3.12,<3.13"`）。
  - *排雷依据*：社区实测 Python 3.13.18 搭配 `librosa 1.1.0` + `numba 0.68.1` 在 `pyin`/`localmin` 路径触发 `SIGSEGV`，锁定 Python 3.12 并加约束 `librosa!=1.1.0` 可彻底避雷。
- **核心必装依赖（首版 M1 + M2）**：
  - `av`（PyAV）：内置 arm64 FFmpeg，免系统库依赖。
  - `pillow`：纯内存渲染接触表与叠加层，**严禁调用 `ffmpeg drawtext`**（Homebrew `ffmpeg 9.x` 默认缺失 `libfreetype`）。
  - `numpy`、`scipy`、`librosa!=1.1.0`、`soundfile`：帧差、HPSS、onset 与短 SFX 多 Pitch 互相关。
  - `google-genai`、`openai`：`digest --ask` 双协议无头适配器。
  - `pyobjc-framework-Vision; sys_platform == 'darwin'`、`pyobjc-framework-Quartz; sys_platform == 'darwin'`：macOS 零模型体积自动启用 Apple Vision OCR，不阻断 Linux/Windows 安装。
- **可选扩展（extras，首版不强制安装）**：
  - `[ocr-rapid]`：`rapidocr-onnxruntime`（Linux/Windows 跨平台 OCR，或 macOS 遇高风格化艺术字时的补充；统一走 CPU Execution Provider，避开 CoreML 搭配 PP-OCRv5 已知问题）。
  - `[asr]`：`mlx-whisper`（语音词级时间戳，Apple Silicon）。
  - `[sep]`：`audio-separator` + 显式锁定 `samplerate>=0.2.4`（规避 `samplerate==0.1.0` x86_64 dylib 崩溃）。

---

## 3. 核心模块施工细节与排雷兜底

### 3.1 `decoder.py`：PyAV 精确建表、无漂移 Seek 与旋转矫正
1. **关闭 `AVFMT_FLAG_GENPTS` 防 B 帧 PTS 逆序（`PyAV#2477`）**：
   - 打开容器时必须传 `av.open(path, options={"fflags": "-genpts"})`，绝不依赖默认 `genpts` 伪造单调递增假时间戳；同时不信任 `PyAV 16.1.0` MP4 `frame.duration`，统一以排序后的真实 `pts * time_base` 为准。
2. **Packet-only Demux 建 `PTS ↔ 帧号` 表**：
   - 仅遍历 `container.demux(video_stream)` 收集非空 `packet.pts * time_base`（缺失 `pts` 时回退 `dts`）并排序处理 B 帧重排，生成 `pts_index: list[float]` 写入 `manifest.json`。
   - 通过相邻 `dt` 分布自动判定 `is_vfr` 并在 stdout 告警。
3. **帧精确随机 Seek（避开 `sleap-io#634` VFR 错帧）**：
   - 严禁依赖 `idx / avg_fps` 或默认直接 seek。查表取得 `target_pts = pts_index[target_idx]` 后，调用 `container.seek(int(target_pts / time_base), backward=True, stream=video_stream)` 跳到前方关键帧再顺序前向解码匹配 `frame.pts`。
   - 若解码首帧已超调 `> target_pts`，自动回退 `1.0s` 重试；仍超调则从 `pts=0` 顺序解码兜底。
4. **旋转与 SAR 矫正**：
   - `frame.to_ndarray()` 默认不应用 MP4 `displaymatrix` 旋转与非方形 SAR。解码后读取流旋转角度（`90`/`180`/`270`）与 `sample_aspect_ratio`，通过 `numpy.rot90` / `Pillow` 矫正为正立方形像素后再进入 ROI 裁切与渲染。
5. **显式 `--cfr <fps>` 模式**：
   - 仅用户显式传入时启用，按 `k / fps` 在 `pts_index` 上做最近邻映射，不重编码视频。

### 3.2 `cli.py`：统一 `--at` 选择器、多视频并行批处理与 `≤8KB` stdout 摘要
- `--at` 解析流程：
  1. 按 `,` 拆分为多个 token；每个 token 若含 `:`（注意区分 `mm:ss` 时间码与区间冒号——推荐优先按 `mm:ss` 正则识别时间码，或在无歧义边界切分起止），拆成 `(start_spec, end_spec)`；不含区间冒号则为单点 `(spec, spec)`。
  2. 分别结合 `--before` / `--after` 换算为整数帧区间 `[f_start, f_end]`：时间单位均在 `pts_index` 上二分查找；帧单位直接加减。
  3. **空区间兜底与告警**：当某段时间区间 `[t1, t2]` 内无任何真实帧 PTS 落入时，在 `pts_index` 中取距离 `(t1 + t2) / 2` 最近的 1 帧，并在 stdout JSON 的 `warnings` 数组追加说明（例如 `"range 0.102s:0.108s matched 0 frames; snapped to nearest frame 6 (0.100s)"`）。
  4. 多段落结果按帧号升序合并去重；总帧数 ≤4 或传 `--raw` 时自动切换为独立 1:1 原图导出。
- 省略 `--at` 时：若 `duration_s <= 5.0` 默认全片逐帧；若 `> 5.0s` 拒绝暴力全抽并提示指定 `--at` 或先跑 `digest`。
- **多视频并行批处理（吸收 FCR macOS 并发排雷）**：
  - `inspect` 接收多个视频路径时，使用 `multiprocessing` **`spawn` 上下文**（严禁 `fork`，防 PyAV/FFmpeg 死锁），worker 内解码器强制设 `thread_type = "NONE"` 避免线程过载；每个 worker 分配独立 `NUMBA_CACHE_DIR`（防 macOS ARM 下 `librosa`/`numba` `.nbc` 竞态 `SIGSEGV`），且 `--no-audio-peaks` 路径保持零 `librosa` 导入。
  - 每个视频先原子写盘 `<inspect_dir>/inspect.json`（含完整 `frames[]` 与 `local_peaks[]`），再按内联字节预算（环境变量 `VTOOL_INLINE_BUDGET_BYTES`，默认 `8192B`）构造紧凑单行 JSON 并一次性 `write + flush`：
    - 单视频超限时按序裁减 `top_deltas` → `local_peaks` → `audio_peaks`，仍超限时省略 `images[]` 并保留 `image_dir`/`image_count`/`inspect_json_path`/`images_omitted: true`（退出码保持 `0`）。
    - 多视频参照 `fast-deep-research` `inline-budget` 策略三级降级：① 未超预算直接输出完整 `items[]`；② 超预算时先仅保留每项核心字段（`video`/`ok`/`error`/`image_dir`/`images`/`inspect_json_path`/`warnings`）并用**二分法（`largestCap`）公平缩容每条视频的 `top_deltas[:cap]` 与 `local_peaks[:cap]`**（避免 4–6 条短片一刀切删光峰值迫使 Agent 回读 `inspect.json`）；③ 仅当连 `cap=0` 仍超预算时，原子落盘 `batch_inspect.json` 并在 stdout 返回 `batch_json_path`/`items_omitted: true`；任一项失败时在 `items[]` 标明 `ok: false` + `error` 并以非零码退出（防 64KiB pipe 半截静默 `exit 0`）。

### 3.3 `render.py`：纯 Pillow 胶片条（避开边框干扰与字体缺失）
1. **ROI 先裁后拼**：传入 `--roi x1,y1,x2,y2` 时，在矫正旋转后的源分辨率帧上先裁切，再缩放拼图。
2. **细分隔线 + 清晰顶栏（吸收 GDELT 实测教训）**：
   - 严禁画过粗边框干扰邻格低清文字；采用 **1px 浅灰分隔线** + 独立顶部深色文字栏，烧录 `f=012 0.200s Δ=0.018`（字体按 `/System/Library/Fonts/Helvetica.ttc` → `Pillow load_default(size=...)` 优雅降级）。
3. **逐模型预设（`VTOOL_PROFILE`）与自动分页**：
   - 优先级：`CLI --grid` > `CLI --profile`（同时设定网格与最大长边）> `ENV VTOOL_GRID` / `ENV VTOOL_MAX_EDGE`（逐项覆盖）> `ENV VTOOL_PROFILE` > `safe` 兜底：
     - `gemini` / `deepseek` / `qwen`：长边 **≤2048px**，`4×4`（16 格/页）；
     - `gpt` / `grok`：长边 **≤2048px**，`4×3`（12 格/页）；
     - `claude` / `kimi`：长边 **≤1568px**，`3×3`（9 格/页）；
     - `minimax`：长边 **≤1288px**，`3×2`（6 格/页）；
     - `safe`（默认）：长边 **≤1280px**，`3×2`（6 格/页）；
   - `--raw` / ≤4 帧：1:1 源分辨率 PNG，不压缩。
4. **`--baseline <frame>`**：在参考帧 ROI 内按四边中位数提取前景掩码；前景面积占比在 `1% ~ 85%` 时取底边 `y` 的 98% 分位与水平质心 `x` 在所有格同坐标画虚线（`mode: "foreground_anchor"`），否则降级为 25%/50%/75% 辅助虚线网格（`mode: "grid"`）。

### 3.4 `signals.py`、`audio.py` 与 `ocr_asr.py`
- **`signals.py`**：
  - 轻量 160px 灰度 MAD 算相邻帧差 `Δ`；顿帧候选为动态段内连续 3–12 帧 `Δ < threshold` 且 ±2 帧内含音频 onset；`--watch-roi` 算 RGB 均方差突变召回受击/掉血帧。
  - **通用空间分块局部微动索引（`local_peaks`，吸收 FDR + FCR 排雷）**：严禁引入 OpenCV（避开 macOS arm64 KleidiCV `SIGSEGV` / GPL `libx264` / `DISOpticalFlow` `#30946` 坑）或向画面叠加伪彩热力图/网格坐标。保持纯 NumPy 零新依赖，在**半/原生分辨率（长边 ≤960px）**灰度帧上做 `3×3` 盒式轻平滑 + 相邻帧差硬阈值（`diff > 10`，滤除 H.264 量化噪点且不吞掉 2–4px 微动），按通用 `4×4` 空间分块统计每块超阈值像素占比；仅保留**局部块集中变化（排除全画幅大位移/运镜主导帧）且连续 ≥2 帧触发（滤除单帧编码毛刺）**的候选，经时间窗去重输出 Top-5 `local_peaks[]`（每项含 `frame`、`t`、`roi` 归一化四元组 `[x1,y1,x2,y2]`、`score`；若传了 `--roi`，坐标自动映射回源画幅归一化坐标）。
- **`audio.py`**：PyAV 直接解码 `22050Hz` 单声道 float32 PCM → `librosa.effects.hpss` 取冲击轨 → `onset_detect` 提取毫秒级峰值帧；`--ref-sfx` 对参考短音效生成 5 组变调（`-1.0` ~ `+1.0` 半音）Log-Mel 模板做归一化 2D 互相关 + NMS。
- **`ocr_asr.py`（高帧率变化驱动 `--ocr-roi` 与跨平台路由）**：
  - **绝不采用时间中值滤波或 ≥3 帧跳帧**（会抹掉格斗游戏 2–5 帧的瞬时受击/Counter/伤害数字闪现）。
  - **亚毫秒级变化门控流水线**：PyAV 逐帧裁切 ROI → NumPy 计算 Sobel 边缘 / 高亮文字墨水掩码（`<0.1 ms/帧`）→ 双阈值门控（`min_ink` 过滤纯空帧 + 相邻掩码 XOR 变化比触发）+ 文字掩码 dHash 缓存去重 → **仅在发生文字跳变的帧上调用 OCR** → 前向填充并合并为 `[start_frame, end_frame, text]` 时间轴区间。
  - **跨平台引擎路由**：通过环境变量 `VTOOL_OCR_ENGINE=auto|vision|rapid` 控制（不扩充 CLI 参数）：`auto`（默认）在 macOS 首选 Apple Vision（不可用时回退 RapidOCR），非 macOS 选 RapidOCR；艺术字场景可显式设 `VTOOL_OCR_ENGINE=rapid`（CPU Provider，单行小 ROI 设 `use_det=False` 或限制 `det_limit_side_len`）；若均未安装则输出清晰安装提示。
  - **Apple Vision 排雷兜底**：
    - 必须设置 `usesLanguageCorrection = False`（防止系统纠错把 `HitStun`/`P1_HP`/`Counter` 改写为错误英文词）。
    - 每次调用包裹在 `with objc.autorelease_pool():` 内，**严禁手动调 `.dealloc()`**（防崩溃/泄漏）。
    - 固定 `recognitionLanguages = ["zh-Hans", "en-US"]`（规避自动检测或 `en-US` 优先导致中英混排失败）。
    - 默认 `.accurate`（热态 ~60ms；首次在 macOS 大版本升级后运行可能触发 ~55s ANE `e5rt` 编译缓存），仅在显式传 `--ocr-fast` 时切 `.fast`（5.9–8.6ms，仅英文/数字 HUD，不支持中文）。
    - 强制要求传 `--ocr-roi` 先裁切（小 ROI 必要时 2× 放大）再送 OCR，避开小字中文识别率骤降。

### 3.5 `ask.py`：双协议模型无关适配器（避开误删文件与网关静默丢弃）
- **探测优先级**：`--model` > `VTOOL_ASK_MODEL` > `GEMINI_API_KEY` > `OPENAI_API_KEY`。
- **`google-genai` 适配器**：
  - ≤20MB 内联发送；>20MB 走 Files API 上传（单文件上限 2GB，超限直接本地报错而非发请求撞 `413`）。
  - 清理远端临时文件时**必须传 `file.name`（严禁传含 `-` 的完整 URI**，规避 `google-genai 3.6.1` URI 截断误删他文件的严重 Bug）。
- **`openai-compat` 适配器**：
  - 通过环境变量 `VTOOL_ASK_DIALECT` 显式控制视频块方言：`video_url`（默认，适配 MiniMax / Qwen 等）、`input_video`（适配部分 OpenAI Responses 网关）或 `frames_fallback`（将稀疏抽帧转 `image_url` 发送，兜底静默丢弃视频块的代理网关）。

### 3.6 `SKILL.md` 与 `scripts/vtool` 编写规范
- `skills/video-analyse/SKILL.md` 必须做到**零本机绝对路径**、自包含完整 CLI 参数契约、`--at` 选择器语法、高频命令示例、stdout 字段、运行时环境变量速查，以及四项实战策略：
  1. **按量分片与子代理隔离**：1–3 条视频（≤16 张图）用 1 个只读子代理，≥4 条且预计 >18–20 张图拆 2 个并发只读子代理（A/B 对照组同分片），避免单子代理超 20 图红线或多子代理启动翻倍；Antigravity (`agy`) 默认 `Model: "Gemini Helium (Low)"`（不支持时回退 `inherit`），OpenCode (`opencode`) 默认 `agent: "video-analyst"`（`litellm/gpt-6.2-sol#medium`，未安装时回退继承），其他 Harness 默认 `inherit`，用户显式指定优先。
  2. **落盘报告 + 极简交接**：子代理写独立报告文件并回传「报告路径 + 截图目录路径（`image_dir`）+ 1 句总结论 + 5–8 条带帧号/原图路径的核心发现」；主会话直传不重抄全文，代码 Debug 时允许按需回读报告指定段落、同目录邻近帧或 1:1 原图。
  3. **两级网格与防盲试脚本**：批量短片先 `--at 0f --raw` 探 1 帧，再高密预设（`4x4` `medium`，每轮 4–8 张图）粗扫，锁定局部 10–18 帧窗口再切 `--grid 3x2` / `--raw` `high` 复核（左右分屏保留双侧）；禁止无故试错系统 `cv2`/`ffmpeg` 脚本，仅用户要求精确像素曲线时使用仓库 Python 环境。
  4. **同回合纪律**：每轮简报与工具调用同回合发出，无纯文本停顿。
- `skills/video-analyse/scripts/vtool` 为无绝对路径的 POSIX shell wrapper：使用 `realpath`（或 Python `os.path.realpath` 兜底）解析软链反推仓库根目录，自动补齐 `$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin` 至 `PATH`，按序探测 `<repo>/.venv/bin/vtool` → `PATH` 中的非自身 `vtool`（Darwin 自动跳过系统 `/usr/bin/vtool`）→ `uv run --directory <repo> vtool`（带 `VTOOL_WRAPPER_UV_REPO` 防递归）。

### 3.7 `scripts/bench/`：多 Harness 无头并发矩阵评测（吸收 FDR 与 FCR 排雷）
- 参照 `fast-deep-research/scripts/bench/`，提供 `run-one.sh`、`run-matrix.sh`、`extract.py` 与 `prompts/`（含可选 `.checks.json` 命中率核对）。
- **四条评测排雷护栏**：
  1. 清空 `CMUX_*`、`OPENCODE_SESSION_ID` 与既有 `VTOOL_*`，并在 `$HOME` 运行保持仓库干净；
  2. 每用例同时隔离独立 `VTOOL_CACHE_DIR` 与 `NUMBA_CACHE_DIR`；
  3. 默认并发上限 `BENCH_JOBS=2`（建议 ≤3），避免多图并发触发 429 或静默降级；
  4. 测冷缓存用 `BENCH_PARALLEL=0` + 每用例随机 nonce 防 prompt cache 跨用例污染，测吞吐先预热再并发。

---

## 4. 分阶段施工里程碑与验收标准

### M1：核心逐帧引擎（`inspect` 一步到位）
- **交付**：`pyproject.toml`（`uv` + Python 3.12）、`manifest.py`、`decoder.py`（`-genpts` demux 建表 + 无漂移 seek + 旋转矫正）、`signals.py`（`Δ` 帧差）、`render.py`（Pillow 分页胶片条 + 1:1 原图 + 基线虚线）、`cli.py`（`inspect` 统一 `--at` 解析与空区间告警）。
- **验收**：单元测试通过 + 对 60fps 格斗步法短片实机跑 `vtool inspect --roi ... --baseline 0f`，耗时 **<2 秒**且 1 轮清晰定位支撑脚微动。

### M2：重点提取、双协议 `--ask`、Apple Vision OCR 与 `SKILL.md`（首版交付线）
- **交付**：`audio.py`、`signals.py`（顿帧 + `--watch-roi`）、`ask.py`（双协议 + 方言开关 + `file.name` 安全删档）、`ocr_asr.py`（变化驱动高帧率 `--ocr-roi` + macOS Apple Vision + 可选 RapidOCR 兜底）、`cli.py`（`digest`）、`skills/video-analyse/SKILL.md`。
- **验收**：长录像纯本地 `digest` 输出 ≤4KB JSON 且耗时 **<3 秒**；新会话按 Skill 端到端排查格斗录像，耗时与 Token 消耗相比人工脚本抽帧下降 ≥70%。

### M3：重型可选扩展（按需迭代）
- **交付**：`[asr]`（`mlx-whisper`）与 `[sep]`（`audio-separator` + `samplerate>=0.2.4`）。
