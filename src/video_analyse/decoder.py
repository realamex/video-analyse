from bisect import bisect_left
from fractions import Fraction
from statistics import median

import av
from PIL import Image

from .manifest import source_key


DECODE_THREAD_TYPE = "AUTO"


def open_video(path):
    return av.open(str(path), options={"fflags": "-genpts"})


def video_stream(container):
    if not container.streams.video:
        raise ValueError("input has no video stream")
    stream = container.streams.video[0]
    stream.codec_context.thread_type = DECODE_THREAD_TYPE
    return stream


def probe(path):
    with open_video(path) as container:
        stream = video_stream(container)
        time_base = stream.time_base
        ticks = set()
        used_dts = False
        for packet in container.demux(stream):
            if packet.pts is not None:
                ticks.add(packet.pts)
            elif packet.dts is not None:
                ticks.add(packet.dts)
                used_dts = True
        ticks = sorted(ticks)
        if not ticks:
            raise ValueError("video has no usable timestamps")
        pts = [float(tick * time_base) for tick in ticks]
        steps = [later - earlier for earlier, later in zip(ticks, ticks[1:])]
        typical = median(steps) if steps else 0
        is_vfr = bool(steps and max(steps) - min(steps) > max(1, typical * 0.01))
        fps = float(stream.average_rate or (1 / (typical * time_base) if typical else 0))
        duration = float(stream.duration * time_base) if stream.duration is not None else (
            pts[-1] - pts[0] + (1 / fps if fps else 0))
        sar = stream.sample_aspect_ratio or Fraction(1)
        meta = dict(width=stream.codec_context.width, height=stream.codec_context.height,
                    rotation=0, native_fps=fps,
                    is_vfr=is_vfr, total_frames=len(ticks), duration_s=duration,
                    has_audio=bool(container.streams.audio))
        return dict(version="1.0", video_path=str(path), source_key=source_key(path), meta=meta,
                    pts_ticks=ticks, pts_index=pts, time_base=str(time_base), sar=str(sar),
                    warnings=["some video packets lacked PTS; used DTS"] if used_dts else [],
                    signals={})


def display_frame(frame, manifest):
    rotation = int(frame.rotation) % 360
    manifest["meta"]["rotation"] = rotation
    image = frame.to_image()
    sar = Fraction(manifest["sar"])
    if sar > 0 and sar != 1:
        image = image.resize((max(1, round(image.width * sar)), image.height), Image.Resampling.BICUBIC)
    if rotation:
        image = image.rotate(rotation, expand=True)
    return image


def decoded_frames(path, manifest, indices=None):
    """Yield (source index, frame) using integer stream ticks for exact matching."""
    ticks = manifest["pts_ticks"]
    if indices is None:
        with open_video(path) as container:
            stream = video_stream(container)
            for frame in container.decode(stream):
                tick = frame_tick(frame, stream)
                if tick is None:
                    continue
                index = bisect_left(ticks, tick)
                if index < len(ticks) and ticks[index] == tick:
                    yield index, frame
        return

    remaining = sorted(set(indices))
    while remaining:
        start = remaining[0]
        end = 1
        while end < len(remaining) and remaining[end] - remaining[end - 1] <= 32:
            end += 1
        wanted = remaining[:end]
        remaining = remaining[end:]
        with open_video(path) as container:
            stream = video_stream(container)
            target = ticks[start]
            offsets = (target, target - int(1 / stream.time_base), None)
            for offset in offsets:
                if offset is not None:
                    try:
                        container.seek(offset, backward=True, stream=stream)
                    except av.FFmpegError:
                        continue
                    frames = collect(container, stream, ticks, wanted)
                else:
                    with open_video(path) as beginning:
                        frames = collect(beginning, video_stream(beginning), ticks, wanted)
                if frames is not None:
                    yield from frames
                    break
            else:
                raise ValueError(f"could not decode exact video frame {start} (PTS {target})")


def frame_tick(frame, stream):
    timestamp = frame.pts if frame.pts is not None else frame.dts
    if timestamp is None:
        return None
    if frame.time_base is None or frame.time_base == stream.time_base:
        return timestamp
    return timestamp * frame.time_base / stream.time_base


def collect(container, stream, ticks, wanted):
    result = []
    for frame in container.decode(stream):
        tick = frame_tick(frame, stream)
        if tick is None:
            continue
        index = wanted[len(result)]
        if tick > ticks[index]:
            return None
        if tick == ticks[index]:
            result.append((index, frame))
            if len(result) == len(wanted):
                return result
    return None
