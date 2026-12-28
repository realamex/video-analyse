# video-analyse (`vtool`)

[简体中文](README.zh-CN.md)

A zero-MCP **Agent Skill + local Python CLI** (`vtool`) built for frame-accurate fighting/action game debugging, reference animation & UI motion breakdown, and general screen-recording inspection.

> **Core idea:** Preserve native video FPS and exact PTS timestamps. Use `digest` to extract deterministic audio/visual event indices, and `inspect` to render paginated contact sheets or 1:1 native-resolution crops with per-frame metrics for your coding agent to inspect alongside source code.

## Repository Layout

```text
video-analyse/
├── README.md                 # Primary English documentation (this file)
├── README.zh-CN.md           # Chinese reference README (not actively synced)
├── pyproject.toml            # uv-managed dependencies (Python 3.12) & vtool entry point
├── docs/
│   ├── DESIGN.md             # Architecture & dual-command CLI contract
│   └── IMPLEMENTATION.md     # Implementation details, pitfalls & acceptance criteria
├── skills/
│   └── video-analyse/
│       ├── SKILL.md          # Self-contained Agent Skill (symlink to ~/.agents/skills/video-analyse)
│       └── scripts/
│           └── vtool         # Thin POSIX wrapper resolving symlinks, PATH & .venv/bin/vtool
├── scripts/
│   └── bench/                # Multi-harness headless matrix benchmark & metric extractor
└── src/
    └── video_analyse/        # Python implementation
```

## Installation & Global Skill Setup

> **Support Status:** Currently only adapted and verified on **macOS + Antigravity CLI (`agy`) + OpenCode**. Other platforms (Linux / Windows) and harnesses (Claude Code, Grok Build, Codex, etc.) have not been thoroughly tested and may require manual tweaks to get working.

### 1. Prerequisites & local environment
- Install [`uv`](https://docs.astral.sh/uv/) first (`brew install uv` or `curl -LsSf https://astral.sh/uv/install.sh | sh`); `uv sync` automatically downloads **Python 3.12** (pinned to avoid the Python 3.13 + `librosa 1.1.0` `SIGSEGV`).
- No system `ffmpeg` is required (`av` bundles FFmpeg wheels, and contact-sheet rendering uses pure `Pillow` instead of `ffmpeg drawtext`). On minimal Linux images, `--ref-sfx` may require `libsndfile1`.
- `skills/video-analyse/scripts/vtool` is a POSIX `/bin/sh` wrapper (tested on macOS; on Windows use WSL or invoke `.venv\Scripts\vtool.exe` directly).

```bash
cd ~/video-analyse
uv sync                      # Core deps (PyAV / Pillow / librosa / dual-protocol SDKs; Apple Vision OCR on macOS)
# Optional extras:
# uv sync --extra ocr-rapid  # Required for OCR on Linux/Windows, or RapidOCR fallback on macOS
# uv sync --extra asr        # mlx-whisper word-level ASR timestamps (Apple Silicon)
# uv sync --extra sep        # audio-separator vocal/BGM separation (pins samplerate>=0.2.4)
```

### 2. Mount the global Skill (symlink as single source of truth)
```bash
# Universal agent skill directory (verified with Antigravity CLI & OpenCode)
ln -s <repo>/skills/video-analyse ~/.agents/skills/video-analyse

# Optional: for Claude Code if it does not auto-scan ~/.agents/skills
# ln -s <repo>/skills/video-analyse ~/.claude/skills/video-analyse

# Optional: expose vtool directly on PATH
# Note on macOS: ensure ~/.local/bin precedes /usr/bin in PATH so it shadows macOS's built-in /usr/bin/vtool Mach-O utility
# (the Skill wrapper skills/video-analyse/scripts/vtool skips /usr/bin/vtool automatically).
# ln -s <repo>/.venv/bin/vtool ~/.local/bin/vtool
```

### 3. Optional: dedicated OpenCode subagent (`video-analyst`)
`SKILL.md` routes OpenCode to `agent: "video-analyst"` by default (and falls back to inheriting the parent session model if not configured). To pin a dedicated vision model (e.g. `litellm/gpt-6.2-sol#medium`), create `~/.config/opencode/agents/video-analyst.md`:

```markdown
---
description: Read-only frame-accurate video analysis subagent for video-analyse.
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

Follow the `video-analyse` Skill using `vtool` to inspect frames and write reports only under `~/.cache/video-analyse/`.
```

## Configuration (Per-Model Vision Profiles)

`vtool` runs **100% locally with zero configuration** (defaults to `safe`: ≤1280px, `3×2`). To maximize information density per sheet without triggering model-specific image downscaling, align `VTOOL_PROFILE` to your primary model in `~/.zshrc`:

### `VTOOL_PROFILE` Presets

| `VTOOL_PROFILE` | Max Edge | Default Grid | Native Video | Recommended Models & Notes |
| --- | --- | --- | --- | --- |
| `gemini` | `2048px` | `4×4` (16 cells) | Yes (A/V) | Gemini 4 (Antigravity / Gemini API); `--ask` usually unnecessary |
| `claude` | `1568px` | `3×3` (9 cells) | No | Claude series (fits within 1568px scaling threshold); pair with `--ask` for long clips |
| `gpt` | `2048px` | `4×3` (12 cells) | No | GPT / Astra series; pair with `--ask` for long clips |
| `grok` | `2048px` | `4×3` (12 cells) | No (images) | Grok 4.7 (`high` ≤25 MiB/image); pair with `--ask` for long clips |
| `deepseek` | `2048px` | `4×4` (16 cells) | No (images) | DeepSeek V4.1 Flash 1214; pair with `--ask` for long clips |
| `qwen` | `2048px` | `4×4` (16 cells) | Yes (video) | Qwen 4 (`qwen4-max/plus/flash`); `--ask` usually unnecessary |
| `kimi` | `1568px` | `3×3` (9 cells) | Yes (1M ctx) | Kimi K3.2 Flash (use base64 or `ms://`, not public URLs) |
| `minimax` | `1288px` | `3×2` (6 cells) | Yes (silent) | MiniMax M4 / M3.1-Flash (fits within 1288px `high` limit) |
| `safe` (default) | `1280px` | `3×2` (6 cells) | — | Safe lowest common denominator for unconfigured or mixed setups |

> Override individual dimensions anytime with `VTOOL_MAX_EDGE` and `VTOOL_GRID` (e.g. `3x2`, `4x3`).

### Template A: Primary model with native video (Gemini 4 / Qwen 4 / Kimi 3.2)
```bash
export VTOOL_PROFILE="gemini"                 # or qwen / kimi
export VTOOL_ASK_MODEL="gemini:gemini-helium" # Optional headless coarse triage
# Requires GEMINI_API_KEY
```

### Template B: Image-only primary model (Claude / GPT / Grok 4.7 / DeepSeek)
Delegate long-video coarse triage via `--ask`, then inspect exact frames locally with `inspect`:
```bash
export VTOOL_PROFILE="claude"                 # or gpt / grok / deepseek
export VTOOL_ASK_MODEL="gemini:gemini-helium"
export GEMINI_API_KEY="your-gemini-key"
```

### Template C: MiniMax or OpenAI-compatible video endpoint
```bash
export VTOOL_PROFILE="minimax"                # ≤1288px, 3×2
export VTOOL_ASK_MODEL="openai:MiniMax-M4"
export VTOOL_ASK_BASE_URL="https://api.minimax.cn/v1"
export VTOOL_ASK_API_KEY="your-minimax-key"
export VTOOL_ASK_DIALECT="video_url"          # video_url | input_video | frames_fallback
```

### Template D: Third-party proxy gateways that drop video blocks
```bash
export VTOOL_PROFILE="safe"
export VTOOL_ASK_MODEL="openai:your-vlm-model"
export VTOOL_ASK_BASE_URL="https://your-gateway/v1"
export VTOOL_ASK_API_KEY="your-key"
export VTOOL_ASK_DIALECT="frames_fallback"    # Converts video to sparse image_url frames
```

### Environment Variables Reference

| Variable | Description | Default / Priority |
| --- | --- | --- |
| `VTOOL_PROFILE` | Per-model sheet preset: `gemini`/`claude`/`gpt`/`grok`/`deepseek`/`qwen`/`kimi`/`minimax`/`safe` | `safe` (≤1280px, `3×2`) |
| `VTOOL_MAX_EDGE` | Override max long-edge pixels (CLI `--profile` takes precedence) | Inherited from `VTOOL_PROFILE` |
| `VTOOL_GRID` | Override contact-sheet grid (e.g. `3x2`, `4x3`; CLI `--grid`/`--profile` take precedence) | Inherited from `VTOOL_PROFILE` |
| `VTOOL_OCR_ENGINE` | `--ocr-roi` backend: `auto` / `vision` (macOS Apple Vision) / `rapid` (RapidOCR) | `auto` |
| `VTOOL_CACHE_DIR` | Root cache directory for `manifest.json` and rendered images | `<workspace>/.cache/video-analyse/` (fallback `~/.cache/video-analyse/`) |
| `VTOOL_INLINE_BUDGET_BYTES` | Max bytes for single-line `inspect` stdout JSON (recommended: `agy` `8192`, `grok` `18432`, `claude` `24576`, `opencode` `32768`) | `8192` |
| `VTOOL_ASK_MODEL` | `--ask` backend (`gemini:<name>` or `openai:<name>`) | `--model` > `VTOOL_ASK_MODEL` > `GEMINI_API_KEY` > `OPENAI_API_KEY` |
| `VTOOL_ASK_BASE_URL` | Custom OpenAI-compatible Base URL | Fallback `OPENAI_BASE_URL` |
| `VTOOL_ASK_API_KEY` | Dedicated key for `--ask` | Fallback `GEMINI_API_KEY` / `OPENAI_API_KEY` |
| `VTOOL_ASK_DIALECT` | OpenAI-compatible video payload dialect: `video_url` / `input_video` / `frames_fallback` | `video_url` |

## Usage

Agents invoke `scripts/vtool` next to `SKILL.md` (which resolves symlinks and `.venv/bin/vtool` automatically). In a terminal, run `<repo>/skills/video-analyse/scripts/vtool ...` or `vtool ...` if symlinked to `~/.local/bin`.

### 1. Short clips (≤5s) or known timestamps: direct `inspect`
`--at` supports **frame indices (`f`) and timestamps (`s`/`ms`/`mm:ss`)**—comma-separated segments, colon-separated ranges, single points without colon—freely combined with `--before`/`--after` offsets (empty time ranges snap to the nearest frame with a warning):

```bash
# Full native-FPS inspect of a short clip + lower-body ROI + f=0 baseline overlay
vtool inspect clip.mp4 --roi 0.2,0.5,0.8,1.0 --baseline 0f

# Parallel batch inspect across multiple clips (≤8KB stdout summary; full tables in inspect.json)
vtool inspect clip1.mp4 clip2.mp4 --roi 0.05,0.45,0.95,1.0 --profile gemini --no-audio-peaks

# Timestamp anchor + frame offsets (SFX at 14.5s, 5 frames before, 15 frames after)
vtool inspect match.mp4 --at 14.5s --before 5f --after 15f --roi 0.25,0.2,0.75,0.95

# Frame anchor + time offsets (0.25s before and after frame 864)
vtool inspect match.mp4 --at 864f --before 0.25s --after 0.25s

# Range + offsets, or multi-segment mixed selectors
vtool inspect match.mp4 --at 14.2s:14.6s --before 3f --after 10f
vtool inspect match.mp4 --at 0f:10f,14.5s,864f:868f

# Export 1:1 native-resolution crops for exact 3 frames (HUD text / hitbox verification)
vtool inspect match.mp4 --at 864f,865f,866f --roi 0.25,0.2,0.75,0.95 --raw
```

### 2. Long recordings or unknown timestamps: `digest` first, then `inspect`
```bash
# 100% local deterministic signal extraction (zero API cost): PTS index + hitstop + reference SFX matching
vtool digest match.mp4 --ref-sfx hit_heavy.wav --hitstop --watch-roi 0.05,0.03,0.45,0.09

# Optional coarse triage via external video model for image-only primary agents
vtool digest ref.mp4 --ask "List all combo startups, hitstop windows, and UI animation ranges"
```

## Documentation

Sorry—due to limited time and energy, I do not maintain multi-language translations for the other docs. All detailed documentation in [`docs/`](docs/) (such as [DESIGN.md](docs/DESIGN.md) and [IMPLEMENTATION.md](docs/IMPLEMENTATION.md)) and `SKILL.md` is written in Chinese; please use an AI tool to translate it as needed.
