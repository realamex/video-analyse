import json
import os
import subprocess
import sys
import time
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import av
import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from video_analyse import ask, decoder, ocr_asr, render
from video_analyse.cli import line, main, prune_inspect, select_frames


def make_video(path, ticks, fps=60, audio=None, width=160, height=90, rotation=0, sar=Fraction(1), images=None):
    clock = Fraction(1, fps)
    with av.open(str(path), "w") as container:
        stream = container.add_stream("libx264", rate=fps)
        stream.codec_context.width, stream.codec_context.height = width, height
        stream.codec_context.pix_fmt = "yuv420p"
        stream.codec_context.sample_aspect_ratio = sar
        if rotation:
            stream.set_display_rotation(rotation)
        stream.time_base = clock
        stream.codec_context.time_base = clock
        stream.codec_context.options = {"preset": "ultrafast", "crf": "12",
                                        "x264-params": "keyint=60:min-keyint=60"}
        audio_stream = container.add_stream("aac", rate=22050) if audio is not None else None
        if audio_stream:
            audio_stream.codec_context.layout = "mono"
        for index, tick in enumerate(ticks):
            image = Image.new("RGB", (width, height), (16, 16, 16))
            draw = ImageDraw.Draw(image)
            color = 50 + (index % 10) * 18
            if audio_stream and 60 <= index <= 66:
                color = 225
            draw.rectangle((0, height // 2, width // 3, height - 1), fill=(color,) * 3)
            if 90 <= index <= 92:
                draw.text((6, 1), "COUNTER", fill="white", font=ImageFont.load_default(size=19))
            if images is not None:
                image = images[index]
            frame = av.VideoFrame.from_image(image)
            frame.pts, frame.time_base = tick, clock
            container.mux(stream.encode(frame))
        container.mux(stream.encode(None))
        if audio_stream:
            for offset in range(0, len(audio), 1024):
                frame = av.AudioFrame.from_ndarray(audio[offset:offset + 1024][None, :],
                                                   format="fltp", layout="mono")
                frame.sample_rate, frame.pts, frame.time_base = 22050, offset, Fraction(1, 22050)
                container.mux(audio_stream.encode(frame))
            container.mux(audio_stream.encode(None))


def test_selectors():
    pts = [0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6]
    assert select_frames("0:00.1:300ms,5f:0:00.6,2f", "0f", "0f", pts) == ([1, 2, 3, 5, 6], [])
    assert select_frames("200ms:3f", "1f", "100ms", pts) == ([1, 2, 3, 4], [])
    assert select_frames("3f", "100ms", "2f", pts) == ([2, 3, 4, 5], [])
    indices, warnings = select_frames("101ms:103ms", "0f", "0f", pts)
    assert indices == [1] and "matched 0 frames; snapped to nearest frame 1" in warnings[0]
    with pytest.raises(ValueError, match="reversed"):
        select_frames("2f:1f", "0f", "0f", pts)


def test_vfr_seek_and_cli(tmp_path, capsys):
    path = tmp_path / "vfr.mp4"
    ticks = [0, 1, 4, 5, 9, 10, 17, 18, 21, 30]
    make_video(path, ticks)
    manifest = decoder.probe(path)
    assert manifest["pts_index"] == pytest.approx([tick / 60 for tick in ticks])
    assert manifest["meta"]["is_vfr"]
    chosen = [0, 3, 6, 9]
    found = list(decoder.decoded_frames(path, manifest, chosen))
    assert [index for index, _ in found] == chosen
    for index, frame in found:
        assert float(frame.pts * frame.time_base) == pytest.approx(ticks[index] / 60)
        assert frame.to_image().getpixel((10, 60))[0] == pytest.approx(50 + index * 18, abs=3)
    main(["inspect", str(path), "--at", "3f,6f", "--roi", "0,0,0.5,0.5", "--out-dir", str(tmp_path)])
    output = json.loads(capsys.readouterr().out)
    index = Path(output["inspect_json_path"])
    assert index.parent == Path(output["image_dir"])
    assert "frames" not in output
    full = json.loads(index.read_text())
    assert [row["frame"] for row in full["frames"]] == [3, 6]
    assert full["frames"][0]["delta"] > 0
    assert len(output["images"]) == 2
    with Image.open(output["images"][0]) as image:
        assert image.size == (80, 45)
    assert any("variable frame rate" in item for item in output["warnings"])


def test_seek_crosses_keyframe_and_display_geometry(tmp_path, capsys):
    path = tmp_path / "rotated.mp4"
    ticks = [i + i // 3 for i in range(130)]
    make_video(path, ticks, width=120, height=90, rotation=90, sar=Fraction(2))
    manifest = decoder.probe(path)
    for index, frame in decoder.decoded_frames(path, manifest, [61, 121]):
        assert float(frame.pts * frame.time_base) == pytest.approx(ticks[index] / 60)
    main(["inspect", str(path), "--at", "121f", "--out-dir", str(tmp_path)])
    output = json.loads(capsys.readouterr().out)
    assert output["meta"]["rotation"] == 90
    with Image.open(output["images"][0]) as image:
        assert image.size == (90, 240)
        # The lower-left source rectangle becomes a lower-right after rotation.
        assert image.getpixel((80, 220))[0] > image.getpixel((8, 30))[0] + 30


@pytest.mark.parametrize("name,edge,grid", [
    ("safe", 1280, (3, 2)), ("minimax", 1288, (3, 2)), ("claude", 1568, (3, 3)),
    ("kimi", 1568, (3, 3)), ("gemini", 2048, (4, 4)), ("deepseek", 2048, (4, 4)),
    ("qwen", 2048, (4, 4)), ("gpt", 2048, (4, 3)), ("grok", 2048, (4, 3)),
])
def test_profile_red_lines(tmp_path, monkeypatch, name, edge, grid):
    monkeypatch.setenv("VTOOL_PROFILE", name)
    monkeypatch.delenv("VTOOL_MAX_EDGE", raising=False)
    monkeypatch.delenv("VTOOL_GRID", raising=False)
    assert render.profile_settings() == (name, edge, grid)
    source = Image.new("RGB", (790, 1800))
    count = grid[0] * grid[1] + 1
    paths = render.write_images(tmp_path, ((dict(frame=i, t=i / 60), source.copy()) for i in range(count)),
                                False, edge, grid, None)
    assert len(paths) == 2
    for path in paths:
        with Image.open(path) as image:
            assert max(image.size) <= edge


def test_profile_precedence_and_baseline(monkeypatch):
    monkeypatch.setenv("VTOOL_PROFILE", "minimax")
    monkeypatch.setenv("VTOOL_GRID", "2x2")
    monkeypatch.setenv("VTOOL_MAX_EDGE", "1300")
    assert render.profile_settings() == ("minimax", 1300, (2, 2))
    assert render.profile_settings("claude") == ("claude", 1568, (3, 3))
    assert render.profile_settings("claude", "2x2") == ("claude", 1568, (2, 2))
    image = Image.new("RGB", (100, 100))
    assert render.baseline_anchor(image, 0) == {"frame": 0, "mode": "grid"}
    ImageDraw.Draw(image).rectangle((20, 25, 60, 75), fill="white")
    assert render.baseline_anchor(image, 0) == dict(frame=0, mode="foreground_anchor", x=40, y=74)


def test_gemini_routes_and_cleanup(tmp_path, monkeypatch):
    path = tmp_path / "test.mp4"
    path.write_bytes(b"video")
    monkeypatch.setenv("VTOOL_ASK_API_KEY", "mock-key")
    monkeypatch.setenv("VTOOL_ASK_MODEL", "openai:ignored")
    client = MagicMock()
    constructor = MagicMock()
    constructor.return_value.__enter__.return_value = client
    monkeypatch.setattr("google.genai.Client", constructor)
    client.models.generate_content.return_value.text = '{"events":[{"t_start":0,"t_end":1}]}'
    assert ask.ask(path, {}, "find motion", "gemini:mock")["events"] == [{"t_start": 0, "t_end": 1}]
    contents = client.models.generate_content.call_args.kwargs["contents"]
    assert contents[0].inline_data.data == b"video"
    client.files.upload.assert_not_called()
    monkeypatch.setattr(ask, "INLINE_LIMIT", 1)
    uploaded = SimpleNamespace(name="files/clip-123", uri="https://api.example/files/clip-123",
                               mime_type="video/mp4", state=SimpleNamespace(name="ACTIVE"))
    client.files.upload.return_value = uploaded
    assert ask.ask(path, {}, "find motion", "gemini:mock")["provider"] == "gemini"
    client.files.delete.assert_called_once_with(name=uploaded.name)
    client.files.delete.reset_mock()
    client.models.generate_content.side_effect = RuntimeError("mock model error")
    with pytest.raises(RuntimeError, match="mock model error"):
        ask.ask(path, {}, "find motion", "gemini:mock")
    client.files.delete.assert_called_once_with(name=uploaded.name)
    monkeypatch.setattr(ask, "FILE_LIMIT", 3)
    with pytest.raises(ValueError, match="exceeds 2 GB"):
        ask.ask(path, {}, "oversized", "gemini:mock")


@pytest.mark.parametrize("dialect", ["video_url", "input_video", "frames_fallback"])
def test_openai_dialects(dialect, tmp_path, monkeypatch):
    path = tmp_path / "test.mp4"
    make_video(path, [0, 1, 2])
    monkeypatch.setenv("VTOOL_ASK_DIALECT", dialect)
    monkeypatch.setenv("VTOOL_ASK_API_KEY", "mock-key")
    monkeypatch.setenv("VTOOL_ASK_BASE_URL", "https://mock.invalid/v1")
    client = MagicMock()
    constructor = MagicMock()
    constructor.return_value.__enter__.return_value = client
    monkeypatch.setattr("openai.OpenAI", constructor)
    client.chat.completions.create.return_value.choices = [SimpleNamespace(message=SimpleNamespace(content="{}"))]
    client.responses.create.return_value.output_text = "{}"
    assert ask.ask(path, decoder.probe(path), "find motion", "openai:mock")["provider"] == "openai"
    constructor.assert_called_once_with(api_key="mock-key", base_url="https://mock.invalid/v1")
    if dialect == "input_video":
        content = client.responses.create.call_args.kwargs["input"][0]["content"]
        assert content[1]["type"] == dialect and content[1]["video_url"].startswith("data:video/mp4;base64,")
    else:
        content = client.chat.completions.create.call_args.kwargs["messages"][0]["content"]
        assert content[-1]["type"] == ("image_url" if dialect == "frames_fallback" else dialect)


@pytest.fixture(scope="module")
def long_clip(tmp_path_factory):
    import soundfile

    directory = tmp_path_factory.mktemp("sixty-fps")
    rng = np.random.default_rng(17)
    effect = (rng.normal(0, 0.32, 2205) * np.exp(-np.arange(2205) / 520)).astype(np.float32)
    samples = np.zeros(30 * 22050, dtype=np.float32)
    for second in (1, 8, 18):
        samples[second * 22050:second * 22050 + len(effect)] = effect
    path, reference = directory / "long.mp4", directory / "hit.wav"
    make_video(path, range(1800), audio=samples)
    soundfile.write(reference, effect, 22050)
    return path, reference


def test_cold_digest(long_clip, tmp_path):
    video, _ = long_clip
    script = str(Path(sys.executable).with_name("vtool"))
    for name, options in (("default", []), ("hitstop-watch", ["--hitstop", "--watch-roi", "0,0.5,0.4,1"])):
        directory = tmp_path / name
        assert not directory.exists()
        start = time.perf_counter()
        result = subprocess.run([script, "digest", str(video), "--out-dir", str(directory), *options],
                                capture_output=True, check=True)
        elapsed = time.perf_counter() - start
        print(f"cold {name}: {elapsed:.3f}s, {len(result.stdout)} bytes")
        assert elapsed < 3 and len(result.stdout) <= 4096
        payload = json.loads(result.stdout)
        manifest = json.loads(Path(payload["manifest_path"]).read_text())
        assert payload["meta"]["total_frames"] == 1800
        assert len(manifest["signals"]["deltas"]) == 1800
        assert any(abs(event["frame"] - 60) <= 2 for event in manifest["signals"]["audio_onsets"])
        if options:
            assert manifest["signals"]["roi_changes"] and manifest["signals"]["hitstops"]


def test_digest_sfx_and_ocr_flash(long_clip, tmp_path, monkeypatch, capsys):
    video, reference = long_clip
    recognize = MagicMock(return_value="COUNTER")
    monkeypatch.setattr(ocr_asr, "create_ocr", lambda fast: ocr_asr.ChangeOCR(recognize))
    main(["digest", str(video), "--out-dir", str(tmp_path), "--ref-sfx", str(reference),
          "--ocr-roi", "0,0,0.7,0.45"])
    payload = json.loads(capsys.readouterr().out)
    signals = json.loads(Path(payload["manifest_path"]).read_text())["signals"]
    assert all(any(abs(event["frame"] - second * 60) <= 4 for event in signals["sfx_matches"])
               for second in (1, 8, 18))
    assert signals["ocr"] == [dict(start_frame=90, end_frame=92, text="COUNTER")]
    assert recognize.call_count <= 3


@pytest.mark.skipif(sys.platform != "darwin", reason="Apple Vision is macOS-specific")
@pytest.mark.parametrize("fast", [False, True])
def test_apple_vision_reads_real_hud(fast):
    image = Image.new("RGB", (240, 74))
    ImageDraw.Draw(image).text((8, 7), "COUNTER", fill="white", font=ImageFont.load_default(size=35))
    recognize = ocr_asr.vision_engine(fast)
    assert "COUNTER" in recognize(image).upper()


@pytest.mark.skipif(sys.platform != "darwin", reason="Apple Vision is macOS-specific")
def test_real_vision_preserves_three_frame_flash(tmp_path, monkeypatch, capsys):
    path = tmp_path / "flash.mp4"
    make_video(path, range(120))
    monkeypatch.setenv("VTOOL_OCR_ENGINE", "vision")
    main(["digest", str(path), "--out-dir", str(tmp_path), "--ocr-roi", "0,0,0.7,0.45"])
    output = json.loads(capsys.readouterr().out)
    manifest = json.loads(Path(output["manifest_path"]).read_text())
    assert manifest["signals"]["ocr"] == [dict(start_frame=90, end_frame=92, text="COUNTER")]


def test_ocr_routing(monkeypatch):
    vision, rapid = MagicMock(), MagicMock()
    monkeypatch.setattr(ocr_asr, "vision_engine", vision)
    monkeypatch.setattr(ocr_asr, "rapid_engine", rapid)
    monkeypatch.setenv("VTOOL_OCR_ENGINE", "auto")
    monkeypatch.setattr(ocr_asr.sys, "platform", "darwin")
    assert ocr_asr.create_ocr(True).recognize is vision.return_value
    vision.assert_called_once_with(True)
    vision.side_effect = ImportError
    assert ocr_asr.create_ocr().recognize is rapid.return_value
    monkeypatch.setattr(ocr_asr.sys, "platform", "linux")
    assert ocr_asr.create_ocr().recognize is rapid.return_value
    monkeypatch.setenv("VTOOL_OCR_ENGINE", "rapid")
    rapid.side_effect = ImportError
    with pytest.raises(ValueError, match="uv sync --extra ocr-rapid"):
        ocr_asr.create_ocr()


def test_skill_wrapper_from_symlink_with_minimal_path(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    assert (repo / ".venv/bin/vtool").is_file(), "run uv sync before the wrapper smoke test"
    home = tmp_path / "clean home"
    home.mkdir()
    alias = home / "linked skill"
    alias.symlink_to(repo / "skills/video-analyse", target_is_directory=True)
    result = subprocess.run([str(alias / "scripts/vtool"), "--help"], cwd=home,
                            env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "usage: vtool" in result.stdout and "inspect" in result.stdout and "digest" in result.stdout


def test_skill_wrapper_skips_itself_on_path(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    source = repo / "skills/video-analyse/scripts/vtool"
    scripts = tmp_path / "repo with spaces/skills/video-analyse/scripts"
    scripts.mkdir(parents=True)
    wrapper = scripts / "vtool"
    wrapper.write_bytes(source.read_bytes())
    wrapper.chmod(0o755)
    bin_dir = tmp_path / ".local/bin"
    bin_dir.mkdir(parents=True)
    alternate = bin_dir / "vtool"
    alternate.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    alternate.chmod(0o755)
    alias = tmp_path / "vtool"
    alias.symlink_to(wrapper)
    result = subprocess.run([str(alias), "one argument"], cwd=tmp_path,
                            env={"HOME": str(tmp_path), "PATH": f"{tmp_path}:{scripts}:/usr/bin:/bin"},
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "one argument\n"


def run_inspect(*args):
    script = Path(sys.executable).with_name("vtool")
    result = subprocess.run([str(script), "inspect", *map(str, args)], capture_output=True, timeout=30)
    assert len(result.stdout) <= int(os.getenv("VTOOL_INLINE_BUDGET_BYTES", "8192"))
    assert result.stdout.count(b"\n") == 1, result.stderr
    return result.returncode, json.loads(result.stdout)


def test_inspect_batch_spawn_and_partial_failure(tmp_path):
    first, second, missing = (tmp_path / f"{name}.mp4" for name in ("first", "second", "missing"))
    make_video(first, range(5))
    make_video(second, range(6))
    out = tmp_path / "batch"
    status, result = run_inspect(first, second, missing, "--no-audio-peaks", "--out-dir", out)
    assert status != 0 and not result["ok"]
    assert [item["video"] for item in result["items"]] == list(map(str, (first, second, missing)))
    for item, count in zip(result["items"], (5, 6)):
        assert item["ok"] and item["error"] is None
        index = Path(item["inspect_json_path"])
        assert index.parent == Path(item["image_dir"])
        assert len(json.loads(index.read_text())["frames"]) == count
    assert result["items"][2]["error"] and not result["items"][2]["ok"]
    assert len(list(out.glob("batch-*/numba/worker-*"))) >= 2


def test_inspect_stdout_large_image_lists(tmp_path):
    video = tmp_path / "many.mp4"
    make_video(video, range(130))
    out = tmp_path / "out"
    status, result = run_inspect(video, "--raw", "--no-audio-peaks", "--out-dir", out)
    assert status == 0 and result["images_omitted"] and result["image_count"] == 130
    assert "images" not in result and "frames" not in result
    full = json.loads(Path(result["inspect_json_path"]).read_text())
    assert len(full["images"]) == len(full["frames"]) == 130
    status, result = run_inspect(video, video, "--raw", "--no-audio-peaks", "--out-dir", out)
    assert status == 0 and result["ok"] and result["items_omitted"] and result["item_count"] == 2
    batch = json.loads(Path(result["batch_json_path"]).read_text())
    assert all(len(item["images"]) == 130 for item in batch["items"])


@pytest.fixture
def micro_video(tmp_path):
    images = []
    for index in range(20):
        y, x = np.indices((128, 160))
        y = y + max(0, index - 13) * 5
        pixels = (35 + ((x // 11 + y // 9) % 2) * 55).astype(np.uint8)
        offset = min(2, max(0, index - 3)) * 3
        pixels[18:29, 110 + offset:120 + offset] = 230
        if index == 10:
            pixels[95:108, 18:31] = 245
        images.append(Image.fromarray(pixels).convert("RGB"))
    video = tmp_path / "micro.mp4"
    make_video(video, range(len(images)), width=160, height=128, images=images)
    return video


def test_inspect_local_peaks(tmp_path, micro_video):
    video = micro_video
    for roi, expected in (([], [0.5, 0, 0.75, 0.25]),
                          (["--roi", "0.5,0,1,0.5"], [0.625, 0.125, 0.75, 0.25])):
        code, response = run_inspect(video, "--out-dir", tmp_path, *roi)
        assert code == 0
        peaks = response["local_peaks"]
        assert len(peaks) == 1 and peaks[0]["frame"] in (4, 5)
        assert peaks[0]["t"] == pytest.approx(peaks[0]["frame"] / 60)
        assert peaks[0]["roi"] == expected
        assert json.loads(Path(response["inspect_json_path"]).read_text())["local_peaks"] == peaks
    code, response = run_inspect(video, "--no-diff", "--out-dir", tmp_path)
    assert code == 0 and response["local_peaks"] == []


def test_prune_inspect_local_peaks_order():
    for retained in (2, 1, 0):
        result = dict(top_deltas=["t" * 50], local_peaks=["l" * 60], audio_peaks=["a" * 70],
                      images=["/example.png"], image_dir="/example", inspect_json_path="/example/inspect.json")
        fields = ("top_deltas", "local_peaks", "audio_peaks")
        expected = dict(result, warnings=[""])
        for key in fields[:3 - retained]:
            expected[key] = []
        result["warnings"] = ["x" * (8192 - len(line(expected)))]
        pruned = prune_inspect(result)
        assert len(line(pruned)) == 8192
        assert [key for key in fields if pruned[key]] == list(fields[3 - retained:])
        assert pruned["images"] == ["/example.png"]


def test_batch_inline_budget_keeps_fair_peak_prefixes(tmp_path, micro_video, monkeypatch):
    videos = [tmp_path / f"clip{i}.mp4" for i in range(4)]
    for video in videos:
        video.write_bytes(micro_video.read_bytes())
    args = (*videos, "--no-audio-peaks", "--out-dir", tmp_path / "batch")
    monkeypatch.setenv("VTOOL_INLINE_BUDGET_BYTES", "65536")
    code, full = run_inspect(*args)
    assert code == 0
    keys = ("video", "ok", "error", "image_dir", "images", "inspect_json_path", "warnings")
    compact = [dict({key: item[key] for key in keys}, top_deltas=item["top_deltas"][:1],
                    local_peaks=item["local_peaks"][:1]) for item in full["items"]]
    monkeypatch.setenv("VTOOL_INLINE_BUDGET_BYTES", str(len(line(dict(ok=True, items=compact)))))
    code, fitted = run_inspect(*args)
    assert code == 0 and len(fitted["items"]) == 4
    for item, original in zip(fitted["items"], full["items"]):
        assert len(original["top_deltas"]) > 1
        assert item["top_deltas"] == original["top_deltas"][:1]
        assert item["local_peaks"] and item["local_peaks"] == original["local_peaks"][:1]


def test_single_inline_budget_and_invalid_values(tmp_path, micro_video, monkeypatch, capsys):
    args = (micro_video, "--raw", "--out-dir", tmp_path)
    monkeypatch.setenv("VTOOL_INLINE_BUDGET_BYTES", "1000")
    code, response = run_inspect(*args)
    assert code == 0 and response["images_omitted"] and response["image_count"] == 20
    for value in ("0", "-1", "1.5", "bad"):
        monkeypatch.setenv("VTOOL_INLINE_BUDGET_BYTES", value)
        with pytest.raises(SystemExit) as exc:
            main(["inspect", str(micro_video)])
        assert exc.value.code == 2
        assert "VTOOL_INLINE_BUDGET_BYTES must be a positive integer" in capsys.readouterr().err
