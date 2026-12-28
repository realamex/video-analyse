import argparse
import json
import math
import multiprocessing
import os
import re
import sys
from bisect import bisect_left, bisect_right
from concurrent.futures import ProcessPoolExecutor
from fractions import Fraction
from pathlib import Path
from tempfile import mkdtemp

import av

from . import decoder
from .decoder import decoded_frames, display_frame, probe
from .manifest import cache_root, nearest, output_dir, read_manifest, source_key, write_json, write_manifest
from .render import baseline_anchor, crop, parse_roi, profile_settings, write_images
from .signals import LocalMotion, difference, gray_image, hitstops, video_signals


SPEC = r"(?:\d+f|\d+:[0-5]\d(?:\.\d+)?|(?:\d+(?:\.\d+)?|\.\d+)(?:ms|s))"
SEGMENT = re.compile(rf"({SPEC})(?:\s*:\s*({SPEC}))?")


def parse_spec(value):
    value = value.strip()
    if not re.fullmatch(SPEC, value):
        raise ValueError(f"invalid position or offset: {value!r}")
    if value.endswith("f"):
        return "frame", int(value[:-1])
    if ":" in value:
        minutes, seconds = value.split(":")
        return "time", float(int(minutes) * 60 + Fraction(seconds))
    seconds = Fraction(value[:-2]) / 1000 if value.endswith("ms") else Fraction(value[:-1])
    return "time", float(seconds)


def select_frames(expression, before, after, pts):
    selected = set()
    warnings = []
    before_unit, before_value = parse_spec(before)
    after_unit, after_value = parse_spec(after)

    def point(spec):
        unit, value = parse_spec(spec)
        if unit == "frame":
            if value >= len(pts):
                raise ValueError(f"frame {value} outside source frame range 0..{len(pts) - 1}")
            return pts[value], value
        return value, None

    for segment in expression.split(","):
        match = SEGMENT.fullmatch(segment.strip())
        if not match:
            raise ValueError(f"invalid --at segment: {segment!r}")
        first, last = match.groups()
        start, start_index = point(first)
        end, _ = point(last or first)
        if start > end:
            raise ValueError(f"--at range is reversed: {segment}")
        if before_unit == "time":
            start -= before_value
        if after_unit == "time":
            end += after_value
        # Time-offset arithmetic can round at a frame boundary, especially after subtraction.
        tolerance = 4 * max(math.ulp(start), math.ulp(end), math.ulp(1.0))
        low = bisect_left(pts, start - tolerance)
        high = bisect_right(pts, end + tolerance) - 1
        if low > high:
            anchor = nearest(pts, (start + end) / 2)
            low = high = anchor
            kind = "point" if not last and start_index is None else "range"
            warnings.append(f"{kind} {segment} matched 0 frames; snapped to nearest frame {anchor} ({pts[anchor]:.6f}s)")
        if before_unit == "frame":
            low -= before_value
        if after_unit == "frame":
            high += after_value
        selected.update(range(max(0, low), min(len(pts) - 1, high) + 1))
    return sorted(selected), warnings


def frame_number(value, pts):
    unit, position = parse_spec(value)
    if unit != "frame" or not 0 <= position < len(pts):
        raise ValueError("--baseline requires an existing frame number, e.g. 0f")
    return position


def audio_events(path, manifest, reference=None):
    signals = manifest["signals"]
    if manifest["meta"]["has_audio"] and (reference or "audio_onsets" not in signals):
        from .audio import audio_signals

        signals.update(audio_signals(path, manifest["pts_index"], reference))
    signals.setdefault("audio_onsets", [])
    return signals["audio_onsets"]


def inspect(args, path, directory, manifest):
    pts = manifest["pts_index"]
    if args.at is None:
        if manifest["meta"]["duration_s"] > 5:
            raise ValueError("video is longer than 5 seconds; specify --at or run digest first")
        indices, warnings = list(range(len(pts))), []
    else:
        indices, warnings = select_frames(args.at, args.before, args.after, pts)
    selection = [(index, pts[index]) for index in indices]
    if args.cfr is not None:
        if not math.isfinite(args.cfr) or args.cfr <= 0:
            raise ValueError("--cfr must be a positive finite frame rate")
        selected = set(indices)
        first, last = math.ceil((pts[indices[0]] - pts[0]) * args.cfr - 1e-9), math.floor(
            (pts[indices[-1]] - pts[0]) * args.cfr + 1e-9)
        selection = []
        for step in range(first, last + 1):
            stamp = pts[0] + step / args.cfr
            index = nearest(pts, stamp)
            if index in selected:
                selection.append((index, stamp))
        if not selection:
            raise ValueError("selection contains no output ticks at the requested --cfr")
    name, edge, grid = profile_settings(args.profile, args.grid)
    baseline_index = frame_number(args.baseline, pts) if args.baseline else None
    baseline = None
    if baseline_index is not None:
        _, frame = next(decoded_frames(path, manifest, [baseline_index]))
        baseline = baseline_anchor(crop(display_frame(frame, manifest), args.roi), baseline_index)
    rows = []
    local_motion = LocalMotion() if args.diff else None
    sources = {index for index, _ in selection}
    needed = sources | {index - 1 for index in sources if args.diff and index > 0}

    def render_frames():
        previous = None
        cursor = 0
        for index, frame in decoded_frames(path, manifest, needed):
            gray = gray_image(frame) if args.diff else None
            image = None
            if local_motion is not None or index in sources:
                display = display_frame(frame, manifest)
                image = crop(display, args.roi)
                if local_motion is not None:
                    origin = ((int(args.roi[0] * display.width), int(args.roi[1] * display.height))
                              if args.roi else (0, 0))
                    local_motion.observe(index, pts[index], image, display.size, origin, index in sources)
            if index in sources:
                delta = difference(previous, gray) if args.diff else None
                while cursor < len(selection) and selection[cursor][0] == index:
                    row = dict(frame=index, t=selection[cursor][1])
                    if args.diff:
                        row["delta"] = delta
                    if args.cfr is not None:
                        row["source_t"] = pts[index]
                    rows.append(row)
                    cursor += 1
                    yield row, image.copy()
            previous = gray

    directory.mkdir(parents=True, exist_ok=True)
    images = Path(mkdtemp(prefix="inspect-", dir=directory))
    paths = write_images(images, render_frames(), args.raw or len(selection) <= 4, edge, grid, baseline)
    onsets = audio_events(path, manifest) if args.audio_peaks else []
    write_manifest(directory, manifest)
    index_path = images / "inspect.json"
    result = dict(meta=manifest["meta"], profile=name, grid=grid, max_edge=edge, images=paths,
                  image_dir=str(images), baseline=baseline, inspect_json_path=str(index_path),
                  audio_peaks=[event for event in onsets if event["frame"] in sources],
                  warnings=warnings + manifest_warnings(manifest), manifest_path=str(directory / "manifest.json"))
    ranked = sorted((row for row in rows if row.get("delta") is not None),
                    key=lambda row: row["delta"], reverse=True)
    result["top_deltas"] = ranked[:16]
    result["local_peaks"] = local_motion.peaks() if local_motion is not None else []
    write_json(index_path, dict(result, frames=rows, video=str(path)))
    return result


INSPECT_LIMIT = 8192


def line(value):
    return dumps(value).encode("utf-8") + b"\n"


def inspect_input(args, video, batch_root=None):
    path = video.expanduser().resolve(strict=True)
    directory = batch_root / source_key(path) if batch_root else output_dir(path, args.out_dir)
    return inspect(args, path, directory, read_manifest(directory, path) or probe(path))


def inspect_worker_init(numba_root):
    decoder.DECODE_THREAD_TYPE = "NONE"
    os.environ["NUMBA_CACHE_DIR"] = mkdtemp(prefix="worker-", dir=numba_root)


def inline_budget():
    try:
        budget = int(os.getenv("VTOOL_INLINE_BUDGET_BYTES", str(INSPECT_LIMIT)))
        if budget > 0:
            return budget
    except ValueError:
        pass
    raise ValueError("VTOOL_INLINE_BUDGET_BYTES must be a positive integer")


def prune_inspect(result, budget=None):
    budget = inline_budget() if budget is None else budget
    for field in ("top_deltas", "local_peaks", "audio_peaks"):
        while result[field] and len(line(result)) > budget:
            result[field].pop()
    if len(line(result)) <= budget:
        return result
    return {key: result[key] for key in ("meta", "image_dir", "manifest_path", "inspect_json_path")} | dict(
        image_count=len(result["images"]), images_omitted=True,
        warnings=["stdout limit: read inspect_json_path or image_dir for the full results"])


def inspect_batch(args, budget):
    root = args.out_dir.expanduser().resolve() if args.out_dir else cache_root()
    root.mkdir(parents=True, exist_ok=True)
    run_dir = Path(mkdtemp(prefix="batch-", dir=root))
    numba_root = run_dir / "numba"
    numba_root.mkdir()
    # Identical inputs share one job, avoiding races on their shared manifest.
    videos = [video.expanduser().resolve() for video in args.video]
    items = []
    with ProcessPoolExecutor(max_workers=min(len(set(videos)), 4),
                             mp_context=multiprocessing.get_context("spawn"),
                             initializer=inspect_worker_init, initargs=(numba_root,)) as pool:
        futures = {video: pool.submit(inspect_input, args, video, root) for video in dict.fromkeys(videos)}
        for video in videos:
            try:
                items.append(dict(futures[video].result(), video=str(video), ok=True, error=None))
            except Exception as error:
                items.append(dict(video=str(video), ok=False, error=str(error)))
    failures = [item for item in items if not item["ok"]]
    result = dict(ok=not failures, items=items)
    if len(line(result)) > budget:
        keys = ("video", "ok", "error", "image_dir", "images", "inspect_json_path", "warnings",
                "top_deltas", "local_peaks")
        peaks = {"top_deltas", "local_peaks"}
        compact = [{key: item[key] for key in keys if key in item} for item in items]
        low, high = 0, max((len(item.get(key, [])) for item in compact for key in peaks), default=0)
        while low <= high:
            cap = (low + high) // 2
            candidate = dict(ok=not failures, items=[
                {key: value[:cap] if key in peaks else value for key, value in item.items()} for item in compact])
            if len(line(candidate)) <= budget:
                result = candidate
                low = cap + 1
            else:
                high = cap - 1
    if len(line(result)) > budget:
        index = run_dir / "batch_inspect.json"
        write_json(index, dict(ok=not failures, items=items))
        result = dict(ok=not failures, item_count=len(items), failed_count=len(failures),
                      batch_json_path=str(index), items_omitted=True,
                      warnings=["stdout limit: read batch_json_path for complete items"])
        result["errors"] = [dict(video=item["video"][-300:], error=item["error"][:300]) for item in failures[:3]]
        if len(line(result)) > budget:
            result.pop("errors")
    return result


def manifest_warnings(manifest):
    warnings = list(manifest.get("warnings", []))
    if manifest["meta"]["is_vfr"]:
        warnings.append("variable frame rate; positions use original PTS")
    return warnings


def event_windows(manifest):
    pts = manifest["pts_index"]
    signals = manifest["signals"]
    result = []
    for kind, score_key in [("hitstops", "len_frames"), ("sfx_matches", "score"), ("roi_changes", "score"),
                            ("audio_onsets", "strength"), ("ocr", None), ("diff_peaks", "delta")]:
        events = signals.get(kind, [])
        if score_key:
            events = sorted(events, key=lambda item: item[score_key], reverse=True)
        for event in events[:6]:
            start = event.get("start_frame", event.get("frame"))
            end = event.get("end_frame", start)
            window = dict(kind=kind, t_start=pts[start], t_end=pts[end], start_frame=start, end_frame=end)
            if "text" in event:
                window["text"] = event["text"][:120]
            if score_key:
                window["score"] = event[score_key]
            result.append(window)
    for event in manifest.get("ai_scan", {}).get("events", [])[:6]:
        if not isinstance(event, dict):
            continue
        start, end = event.get("t_start"), event.get("t_end")
        if (not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or
                not math.isfinite(start) or not math.isfinite(end) or end < start):
            continue
        result.insert(0, dict(kind="ai_scan", t_start=start, t_end=end, start_frame=nearest(pts, start),
                              end_frame=nearest(pts, end), text=str(event.get("description", ""))[:120]))
    return result


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(args, path, directory, manifest):
    if args.ocr_fast and args.ocr_roi is None:
        raise ValueError("--ocr-fast requires --ocr-roi")
    ocr = None
    if args.ocr_roi:
        from .ocr_asr import create_ocr

        ocr = create_ocr(args.ocr_fast)
    signals = manifest["signals"]
    signals.update(video_signals(path, manifest, args.watch_roi, ocr, args.ocr_roi))
    onsets = audio_events(path, manifest, args.ref_sfx)
    if not args.ref_sfx:
        signals.pop("sfx_matches", None)
    signals["hitstops"] = hitstops(signals["deltas"], onsets) if args.hitstop else []
    if args.ask is not None:
        from .ask import ask

        manifest["ai_scan"] = ask(path, manifest, args.ask, args.model)
    else:
        manifest.pop("ai_scan", None)
    # Persist local evidence before pruning the human/agent-facing summary.
    write_manifest(directory, manifest)
    result = dict(meta=manifest["meta"], warnings=manifest_warnings(manifest), events=[],
                  manifest_path=str(directory / "manifest.json"))
    for item in event_windows(manifest):
        result["events"].append(item)
        if len(dumps(result).encode("utf-8")) + 1 > 4096:
            result["events"].pop()
    if len(dumps(result).encode("utf-8")) + 1 > 4096:
        raise ValueError("manifest path is too long for a 4 KB digest; use a shorter --out-dir")
    return result


def parser():
    root = argparse.ArgumentParser(prog="vtool")
    commands = root.add_subparsers(dest="command", required=True)
    inspect_parser = commands.add_parser("inspect", help="inspect native video frames")
    digest_parser = commands.add_parser("digest", help="extract video events and write a manifest")
    inspect_parser.add_argument("video", type=Path, nargs="+")
    digest_parser.add_argument("video", type=Path)
    for command in (inspect_parser, digest_parser):
        command.add_argument("--out-dir", type=Path)
    inspect_parser.add_argument("--at")
    inspect_parser.add_argument("--before", default="0f")
    inspect_parser.add_argument("--after", default="0f")
    inspect_parser.add_argument("--roi", type=parse_roi)
    inspect_parser.add_argument("--raw", action="store_true")
    inspect_parser.add_argument("--profile")
    inspect_parser.add_argument("--grid")
    inspect_parser.add_argument("--baseline")
    inspect_parser.add_argument("--diff", action=argparse.BooleanOptionalAction, default=True)
    inspect_parser.add_argument("--audio-peaks", action=argparse.BooleanOptionalAction, default=True)
    inspect_parser.add_argument("--cfr", type=float)
    digest_parser.add_argument("--ask")
    digest_parser.add_argument("--model")
    digest_parser.add_argument("--ref-sfx", type=Path)
    digest_parser.add_argument("--watch-roi", type=parse_roi)
    digest_parser.add_argument("--hitstop", action="store_true")
    digest_parser.add_argument("--ocr-roi", type=parse_roi)
    digest_parser.add_argument("--ocr-fast", action="store_true")
    return root


def main(argv=None):
    root = parser()
    args = root.parse_args(argv)
    try:
        status = 0
        if args.command == "inspect":
            budget = inline_budget()
            if len(args.video) == 1:
                result = prune_inspect(inspect_input(args, args.video[0]), budget)
            else:
                result = inspect_batch(args, budget)
                status = 0 if result["ok"] else 2
            if len(line(result)) > budget:
                path = result.get("inspect_json_path") or result["batch_json_path"]
                raise ValueError(f"VTOOL_INLINE_BUDGET_BYTES is too small for the index summary; results: {path}")
        else:
            path = args.video.expanduser().resolve(strict=True)
            directory = output_dir(path, args.out_dir)
            result = digest(args, path, directory, read_manifest(directory, path) or probe(path))
        sys.stdout.buffer.write(line(result))
        sys.stdout.buffer.flush()
        return status
    except (ValueError, OSError, av.FFmpegError) as error:
        root.exit(2, f"vtool: {error}\n")
