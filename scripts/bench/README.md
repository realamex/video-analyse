# video-analyse 多 Harness 评测

运行 Harness 会产生实际模型请求及费用；默认矩阵含全部八个配置。脚本从 `$HOME` 启动，用例各自保存日志、报告要求、视频缓存和 Numba 缓存，不继承 `CMUX_*`、`OPENCODE_SESSION_ID` 或 `VTOOL_*`。

```sh
scripts/bench/run-one.sh oc-sol-med safe-3x2 scripts/bench/prompts/sample-action-clip.txt vtool
BENCH_MODELS='agy-helium-med oc-sol-med' BENCH_VARIANTS='safe-3x2 claude-3x3' \
  BENCH_MODES='vtool native' BENCH_JOBS=2 scripts/bench/run-matrix.sh scripts/bench/prompts/*.txt
python3 scripts/bench/extract.py "$HOME/.cache/video-analyse/bench"
```

- `run-one.sh MODEL [VARIANT [PROMPT [MODE [OUT_DIR]]]]`。模型：`agy-helium-med`、`agy-helium-high`、`agy-neon-med`、`oc-astra-med`、`oc-ds`、`oc-sol-med`、`gb-g47-med`、`gb-ds`。设置 `BENCH_MODEL_<大写配置名、连字符改为下划线>` 可覆盖模型 ID；二进制用 `BENCH_AGY_BIN`、`BENCH_OC_BIN`、`BENCH_GROK_BIN`，OpenCode agent 用 `BENCH_OC_AGENT`。
- 变体：`default`、`safe-3x2`、`gemini-4x4`、`claude-3x3`。`BENCH_VTOOL_ENV='VTOOL_MAX_EDGE=1600 VTOOL_GRID=3x2'` 可逐项覆盖；支持 profile、grid、max edge 和 OCR engine，不执行环境变量内容。`native` 用于测 Harness 的原生能力，不以外部模型或抽帧脚本补齐。
- `run-matrix.sh [PROMPT ...]` 做完整乘积；默认并发 2，`BENCH_PARALLEL=0` 强制顺序。冷缓存用 `BENCH_PARALLEL=0 BENCH_COLD_NONCE=1`；测热态吞吐时先预热。可用 `BENCH_OUT_DIR` 指定独立结果目录，避免混入旧用例。
- `extract.py` 从用例目录的 `case.json` 关联本地 Harness 日志，写 `metrics.json` 并打印表格。`subnet_s` 为已识别子会话时间区间的并集；缺失日志、Token 或费用用空值表示。图片按请求的 `resolution/detail/quality` 分类。脚本绕过次数和 `.checks.json` 命中率是关键词指标，不能替代对帧图的人工核对。
