#!/bin/sh
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec python3 - "$here" "$@" <<'PY'
import itertools
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

here = Path(sys.argv[1])
prompts = sys.argv[2:] or [here / 'prompts/boxing-footwork-8clips.txt']
models = os.getenv('BENCH_MODELS', 'agy-helium-med agy-helium-high agy-neon-med oc-astra-med oc-ds oc-sol-med gb-g47-med gb-ds').split()
variants = os.getenv('BENCH_VARIANTS', 'default').split()
modes = os.getenv('BENCH_MODES', 'vtool').split()
destination = os.getenv('BENCH_OUT_DIR', str(Path.home() / '.cache/video-analyse/bench'))
workers = 1 if os.getenv('BENCH_PARALLEL') == '0' else int(os.getenv('BENCH_JOBS', '2'))
if workers < 1 or not (models and variants and modes):
    sys.exit('expected positive BENCH_JOBS and a non-empty matrix')

def run(case):
    return subprocess.run([str(here / 'run-one.sh'), *map(str, case), destination]).returncode

with ThreadPoolExecutor(max_workers=workers) as pool:
    statuses = list(pool.map(run, itertools.product(models, variants, prompts, modes)))
print(f'matrix: {len(statuses)} cases, {sum(status != 0 for status in statuses)} failures; {destination}')
sys.exit(int(any(statuses)))
PY
