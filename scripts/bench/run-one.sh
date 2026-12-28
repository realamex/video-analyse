#!/bin/sh
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec python3 - "$here" "$@" <<'PY'
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

here = Path(sys.argv[1])
profiles = {
    'agy-helium-med': ('agy', 'gemini-helium-medium', 'medium', 'gemini', ''),
    'agy-helium-high': ('agy', 'gemini-helium-high', 'high', 'gemini', ''),
    'agy-neon-med': ('agy', 'gemini-4-neon-medium', 'medium', 'gemini', ''),
    'agy-neon-helium-low': ('agy', 'gemini-4-neon-medium', 'medium', 'gemini',
                            '委派视频分析子代理时，使用 self 子代理并显式指定 Model: "Gemini Helium (Low)"。'),
    'agy-neon-helium-med': ('agy', 'gemini-4-neon-medium', 'medium', 'gemini',
                            '委派视频分析子代理时，使用 self 子代理并显式指定 Model: "Gemini Helium (Medium)"。'),
    'oc-neon-helium-low': ('opencode', 'litellm/gemini-4-neon#medium', None, 'gemini',
                           '委派视频分析子代理时，使用 subagent 工具并指定 agent: "video-helium-low"。'),
    'oc-neon-helium-med': ('opencode', 'litellm/gemini-4-neon#medium', None, 'gemini',
                           '委派视频分析子代理时，使用 subagent 工具并指定 agent: "video-helium-med"。'),
    'oc-sol-low': ('opencode', 'litellm/gpt-6.2-sol#low', None, 'gpt', ''),
    'oc-sol-med': ('opencode', 'litellm/gpt-6.2-sol#medium', None, 'gpt', ''),
    'oc-astra-low': ('opencode', 'litellm/gpt-6.3-astra#low', None, 'gpt', ''),
    'oc-astra-med': ('opencode', 'litellm/gpt-6.3-astra#medium', None, 'gpt', ''),
    'oc-ds': ('opencode', 'litellm/deepseek-flash', None, 'deepseek', ''),
    'oc-mm4-low': ('opencode', 'alibaba-cn/MiniMax/MiniMax-M4#low', None, 'minimax', ''),
    'oc-mm4-med': ('opencode', 'alibaba-cn/MiniMax/MiniMax-M4#medium', None, 'minimax', ''),
    'oc-mm4-high': ('opencode', 'alibaba-cn/MiniMax/MiniMax-M4#high', None, 'minimax', ''),
    'oc-qwen4-none': ('opencode', 'alibaba-cn/qwen4-max#none', None, 'qwen', ''),
    'oc-qwen4-low': ('opencode', 'alibaba-cn/qwen4-max#low', None, 'qwen', ''),
    'oc-qwen4-high': ('opencode', 'alibaba-cn/qwen4-max#high', None, 'qwen', ''),
    'gb-g47-low': ('grok', 'grok-4.7-build-fast', 'low', 'grok', ''),
    'gb-g47-med': ('grok', 'grok-4.7-build-fast', 'medium', 'grok', ''),
    'gb-ds': ('grok', 'deepseek-flash', None, 'deepseek', ''),
}
variants = {'default': {}, 'aligned': {}, 'safe-3x2': {'VTOOL_PROFILE': 'safe', 'VTOOL_GRID': '3x2'},
            'gemini-4x4': {'VTOOL_PROFILE': 'gemini', 'VTOOL_GRID': '4x4'},
            'claude-3x3': {'VTOOL_PROFILE': 'claude', 'VTOOL_GRID': '3x3'}}
if not 1 <= len(sys.argv[2:]) <= 5:
    sys.exit('usage: run-one.sh MODEL [VARIANT [PROMPT [MODE [OUT_DIR]]]]')
home = Path.home()
args = sys.argv[2:]
defaults = [None, 'default', str(here / 'prompts/boxing-footwork-8clips.txt'), 'vtool',
            os.getenv('BENCH_OUT_DIR', str(home / '.cache/video-analyse/bench'))]
profile, variant, prompt_name, mode, destination = args + defaults[len(args):]
if profile not in profiles or variant not in variants or mode not in ('vtool', 'native'):
    sys.exit(f'invalid matrix case: {profile} / {variant} / {mode}')
prompt_path = Path(prompt_name).expanduser().resolve()
text = prompt_path.read_text()
root = Path(destination).expanduser().resolve()
root.mkdir(parents=True, exist_ok=True)
case = Path(tempfile.mkdtemp(prefix=f'{profile}-{variant}-{prompt_path.stem[:32]}-{mode}-', dir=root))
env = {k: v for k, v in os.environ.items() if not k.startswith(('CMUX_', 'VTOOL_'))
       and k != 'OPENCODE_SESSION_ID'}
env.update(variants[variant])
for setting in shlex.split(env.get('BENCH_VTOOL_ENV', '')):
    key, sep, value = setting.partition('=')
    if not sep or key not in ('VTOOL_PROFILE', 'VTOOL_GRID', 'VTOOL_MAX_EDGE', 'VTOOL_OCR_ENGINE'):
        sys.exit(f'unsupported BENCH_VTOOL_ENV key: {key}')
    env[key] = value
for key, name in [('VTOOL_CACHE_DIR', 'video-cache'), ('NUMBA_CACHE_DIR', 'numba-cache')]:
    env[key] = str(case / name)
    (case / name).mkdir()
harness, model, effort, family_profile, extra_instruction = profiles[profile]
if variant == 'aligned':
    env['VTOOL_PROFILE'] = family_profile
model = env.get('BENCH_MODEL_' + profile.upper().replace('-', '_'), model)
identifier = 'bench-video-' + uuid.uuid4().hex
instruction = ('使用已安装的 video-analyse Skill 和其 vtool，保留可核对产物。' if mode == 'vtool' else
               '直接用当前 Harness 的原生视觉能力分析视频，不使用 vtool、抽帧脚本或外部模型。'
               '若不能直接读取视频，请明确报告该限制。')
if extra_instruction and mode == 'vtool':
    instruction = f'{instruction}\n{extra_instruction}'
elif harness == 'opencode' and mode == 'vtool':
    instruction = f'{instruction}\n评测当前模型时，委派子代理请继承主会话模型（不要切换到预设的 video-analyst）。'
prompt = f'{instruction}\n只读访问源素材，不修改代码或输入。\n\n{text}'
if env.get('BENCH_COLD_NONCE', '0') != '0':
    prompt = f'冷缓存用例标记（不影响任务）：{uuid.uuid4().hex}\n\n{prompt}'
# Stable case identity for log correlation; keep it at the end for warm prefix-cache comparisons.
prompt += f'\n\n报告保存到 {case / "report.md"}。评测标识：{identifier}\n'
prompt_file = case / 'prompt.txt'
prompt_file.write_text(prompt)
locations = {'agy': ('BENCH_AGY_BIN', home / '.local/bin/agy'),
             'opencode': ('BENCH_OC_BIN', home / '.opencode/bin/opencode'),
             'grok': ('BENCH_GROK_BIN', Path('/Applications/cmux.app/Contents/Resources/bin/grok'))}
override, fallback = locations[harness]
binary = shutil.which(env.get(override, harness)) or str(fallback)
if harness == 'opencode':
    command = [binary, 'run', '--standalone', '--agent', env.get('BENCH_OC_AGENT', 'build'),
               '--model', model, '--auto', '--title', identifier, prompt]
elif harness == 'agy':
    command = [binary, '--model', model, '--effort', effort, '--mode', 'auto',
               '--dangerously-skip-permissions', '--output-format', 'text', '--print', prompt]
else:
    command = [binary, '--no-memory', '--no-plan', '--model', model, '--permission-mode',
               'bypassPermissions', '--prompt-file', str(prompt_file), '--output-format', 'plain']
    if effort:
        command.extend(['--reasoning-effort', effort])
meta = dict(id=identifier, harness=harness, profile=profile, model=model, variant=variant,
            mode=mode, prompt=str(prompt_path), home=str(home), started=time.time())
(case / 'case.json').write_text(json.dumps(meta))
start = time.monotonic()
with (case / 'run.log').open('w') as log:
    try:
        rc = subprocess.run(command, cwd=home, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
    except OSError as error:
        print(error, file=log)
        rc = 127
meta.update(wall_s=round(time.monotonic() - start, 3), finished=time.time(), exit_code=rc)
staging = case / 'case.tmp'
staging.write_text(json.dumps(meta))
staging.replace(case / 'case.json')
print(f'{profile} {variant} {mode}: {meta["wall_s"]}s exit={rc} {case}', flush=True)
sys.exit(rc if rc >= 0 else 128 - rc)
PY
