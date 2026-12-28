"""Summarize benchmark cases from local, read-only Harness transcripts."""

import argparse
import json
import re
import sqlite3
from collections import Counter, deque
from datetime import datetime
from pathlib import Path
from urllib.parse import quote


def load(path):
    return unpack(path.read_text()) if path.is_file() else {}


def unpack(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def records(path):
    if path.is_file():
        with path.open() as stream:
            for line in stream:
                value = unpack(line)
                if isinstance(value, dict):
                    yield value


def stamp(value):
    if isinstance(value, (float, int)):
        return value / 1000 if value > 100_000_000_000 else value
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except (AttributeError, ValueError):
        return None


class Metrics:
    def __init__(self):
        self.tools = []
        self.token_counts = []
        self.costs = []
        self.children = []
        self.models = set()

    def usage(self, row):
        counts = row.get('tokens') or row.get('usage') or row
        if isinstance(counts, dict):
            total = counts.get('total_tokens', counts.get('totalTokens', counts.get('total')))
            values = [next((counts[k] for k in keys if isinstance(counts.get(k), (int, float))), None)
                      for keys in [('input', 'input_tokens', 'inputTokens'),
                                   ('output', 'output_tokens', 'outputTokens'),
                                   ('reasoning', 'reasoning_tokens', 'reasoningTokens')]]
            if isinstance(total, (int, float)):
                self.token_counts.append(total)
            elif any(value is not None for value in values):
                self.token_counts.append(sum(value or 0 for value in values))
        cost = next((row[key] for key in ('cost', 'cost_usd', 'costUsd', 'totalCostUsd')
                     if isinstance(row.get(key), (float, int))), None)
        if cost is None and isinstance(row.get('costUsdTicks'), (float, int)):
            cost = row['costUsdTicks'] / 1e10
        if cost is not None:
            self.costs.append(cost)

    def child(self, start, end, models):
        if start is not None and end is not None and end >= start:
            self.children.append((start, end))
        self.models.update(model for model in models if isinstance(model, str) and model)

    def summary(self):
        wall = 0
        last = 0
        for start, end in sorted(self.children):
            wall += max(0, end - max(start, last))
            last = max(end, last)
        reads = Counter()
        calls = bypass = exit_127 = 0
        for name, inp, out in self.tools:
            inp = unpack(inp)
            text = inp if isinstance(inp, str) else json.dumps(inp, ensure_ascii=False)
            output = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
            command = next((inp[key] for key in ('command', 'cmd', 'CommandLine', 'command_line', 'script')
                            if isinstance(inp, dict) and isinstance(inp.get(key), str)), text)
            if re.search(r'(?<![\w.-])vtool[\s\"\']+(?:inspect|digest|--help)\b', command):
                calls += 1
            if re.search(r'(?i)\b(?:ffmpeg|ffprobe)\s|\b(?:import|from)\s+(?:cv2|av)\b', command):
                bypass += 1
            if re.search(r'(?i)(?:exit(?:ed)?(?:\s+status|\s+code)?\s*[:=]?\s*127|vtool:\s*(?:command )?not found)', output):
                exit_127 += 1
            if re.search(r'(?i)(?:read[_-]?file|view[_-]?file|view[_-]?image|^read$)', name):
                count = len(re.findall(r'(?i)\.(?:png|jpe?g|webp|gif)\b', text))
                if count or (isinstance(inp, dict) and inp.get('mimeType', '').startswith('image/')):
                    resolution = re.search(r'(?i)(?:resolution|detail|quality)[\s"\':=]+(low|medium|high|original|auto)', text)
                    reads[resolution.group(1).lower() if resolution else 'unspecified'] += max(count, 1)
        return dict(subnet_s=round(wall, 3) if self.children else None, subagent_models=sorted(self.models),
                    vtool_calls=calls, image_reads=dict(reads), exit_127=exit_127, script_bypasses=bypass,
                    tokens=sum(self.token_counts) if self.token_counts else None,
                    cost_usd=round(sum(self.costs), 6) if self.costs else None)


def oc(meta, root, metrics):
    path = root / 'opencode.db'
    with sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True) as db:
        session = db.execute('SELECT id FROM session_v2 WHERE title=? AND parent_id IS NULL', (meta['id'],)).fetchone()
        if not session:
            raise ValueError('OpenCode session title not found')
        pending = deque([(session[0], None, None)])
        seen = set()
        while pending:
            sid, start, end = pending.popleft()
            if sid in seen:
                continue
            seen.add(sid)
            pending.extend(db.execute('SELECT id,time_created,time_updated FROM session_v2 WHERE parent_id=?', (sid,)))
            models = set()
            for raw, in db.execute('SELECT data FROM session_message WHERE session_id=?', (sid,)):
                row = unpack(raw)
                metrics.usage(row)
                model = row.get('modelID') or row.get('model')
                if isinstance(model, dict):
                    model = model.get('modelID') or model.get('id')
                if isinstance(model, str):
                    models.add(model)
            if start is not None:
                metrics.child(stamp(start), stamp(end), models)
            for raw, in db.execute("SELECT data FROM session_part WHERE session_id=? AND type='tool'", (sid,)):
                row = unpack(raw)
                state = row.get('state') or {}
                metrics.tools.append((row.get('tool') or row.get('name') or '', state.get('input', {}),
                                      state.get('output') or state.get('error') or ''))


def identify(paths, identifier):
    # Match each matrix case's unique prompt marker, never another simultaneous same-model run.
    for path in sorted(paths, key=lambda item: item.stat().st_mtime, reverse=True):
        with path.open(errors='replace') as stream:
            if any(identifier in line for line in stream):
                return path
    raise ValueError('no transcript containing the case identifier')


def agy(meta, root, metrics):
    tail = '.system_generated/logs/transcript_full.jsonl'
    candidates = (path for path in root.glob(f'*/{tail}') if path.stat().st_mtime >= meta['started'] - 1)
    parent = identify(candidates, meta['id'])
    pending = deque([(parent, False, None)])
    seen = set()
    while pending:
        path, child, requested = pending.popleft()
        if path in seen:
            continue
        seen.add(path)
        calls = deque()
        times = []
        models = [requested]
        for row in records(path):
            kind = row.get('type')
            when = stamp(row.get('created_at'))
            if when is not None:
                times.append(when)
            if kind == 'PLANNER_RESPONSE':
                metrics.usage(row)
                models.append(row.get('model') or row.get('model_name') or row.get('model_id'))
                for call in row.get('tool_calls') or []:
                    name = call.get('name') or ''
                    args = unpack(call.get('arguments') or call.get('args') or {})
                    requested_model = None
                    if isinstance(args, dict):
                        if name == 'call_mcp_tool':
                            name = args.get('ToolName') or name
                            args = unpack(args.get('Arguments') or args)
                        if isinstance(args, dict):
                            requested_model = args.get('Model') or args.get('model')
                    calls.append((name, args, requested_model))
            elif kind == 'GENERIC' and calls:
                name, args, model = calls.popleft()
                content = row.get('content', '')
                metrics.tools.append((name, args, content))
                for child_id in re.findall(r'conversationId\\?"\s*:\s*\\?"([0-9a-f-]{36})', str(content)):
                    pending.append((root / child_id / tail, True, model))
        if child and times:
            metrics.child(min(times), max(times), models)


def grok(meta, root, metrics):
    candidates = (p for p in root.glob('*/chat_history.jsonl') if p.stat().st_mtime >= meta['started'] - 1)
    parent = identify(candidates, meta['id']).parent
    pending = deque([(parent, False)])
    seen = set()
    while pending:
        directory, child = pending.popleft()
        if directory in seen:
            continue
        seen.add(directory)
        usage = load(directory / 'usage.json')
        session = usage.get('session', {})
        # Session totals are preferred to per-event counters to avoid double-counting.
        totals = usage.get('totals') or session.get('totals') or session or usage
        metrics.usage(totals | {'cost_usd': totals.get('cost_usd', usage.get('cost_usd'))})
        events = list(records(directory / 'events.jsonl'))
        times = [time for event in events if (time := stamp(event.get('ts'))) is not None]
        if child and times:
            metrics.child(min(times), max(times), [session.get('primaryModelId')])
        calls = {}
        outputs = {}
        for row in records(directory / 'chat_history.jsonl'):
            for call in row.get('tool_calls') or []:
                fn = call.get('function') or call
                if call.get('id'):
                    calls[call['id']] = fn.get('name') or '', fn.get('arguments') or {}
            if row.get('tool_call_id'):
                outputs[row['tool_call_id']] = row.get('content')
            if isinstance(row.get('content'), list):
                for part in row['content']:
                    if not isinstance(part, dict):
                        continue
                    if part.get('type') == 'tool_use' and part.get('id'):
                        calls[part['id']] = part.get('name') or '', part.get('input') or {}
                    if part.get('type') == 'tool_result' and part.get('tool_use_id'):
                        outputs[part['tool_use_id']] = part.get('content')
        for call_id, (name, args) in calls.items():
            args = unpack(args)
            if name == 'use_tool' and isinstance(args, dict):
                name = args.get('tool_name') or args.get('name') or name
                args = args.get('arguments') or args.get('input') or args
            metrics.tools.append((name, args, outputs.get(call_id) or ''))
        for metadata in directory.glob('subagents/*/meta.json'):
            entry = load(metadata)
            child_id = entry.get('child_session_id') or metadata.parent.name
            pending.append((root / child_id, True))


def summarize(path):
    meta = load(path)
    home = Path(meta['home'])
    harnesses = {
        'agy': (agy, home / '.gemini/antigravity-cli/brain'),
        'opencode': (oc, home / '.local/share/opencode'),
        'grok': (grok, home / '.grok/sessions' / quote(str(home), safe='')),
    }
    parse, root = harnesses[meta['harness']]
    metrics = Metrics()
    error = None
    try:
        parse(meta, root, metrics)
    except (OSError, ValueError, sqlite3.Error) as exc:
        error = str(exc)
    result = meta | metrics.summary() | {'case_dir': str(path.parent), 'transcript_error': error}
    if error:
        for name in ('vtool_calls', 'image_reads', 'exit_127', 'script_bypasses'):
            result[name] = None
    if meta.get('exit_code') == 127:
        result['exit_127'] = (result['exit_127'] or 0) + 1
    checks = load(Path(meta['prompt']).with_suffix('.checks.json')).get('checks', [])
    if checks:
        report = path.parent / 'report.md'
        fallback = path.parent / 'run.log'
        text = (report if report.is_file() else fallback).read_text(errors='replace') if fallback.is_file() or report.is_file() else ''
        hits = {check['id']: all(re.search(pattern, text, re.I | re.S) for pattern in check['patterns'])
                for check in checks}
        result.update(checks=hits, hit_rate=sum(hits.values()) / len(hits))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    paths = list(args.directory.glob('*/case.json'))
    if (args.directory / 'case.json').is_file():
        paths.append(args.directory / 'case.json')
    if not paths:
        parser.error('no cases found')
    rows = [summarize(path) for path in sorted(paths)]
    (args.directory / 'metrics.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2) + '\n')
    fields = ('profile', 'variant', 'mode', 'wall_s', 'subnet_s', 'subagent_models', 'vtool_calls',
              'image_reads', 'exit_127', 'script_bypasses', 'tokens', 'cost_usd', 'hit_rate')
    print('\t'.join(fields))
    for row in rows:
        print('\t'.join('-' if row.get(key) is None else str(row[key]) for key in fields))
        if row['transcript_error']:
            print(f'  {row["id"]}: {row["transcript_error"]}')


if __name__ == '__main__':
    main()
