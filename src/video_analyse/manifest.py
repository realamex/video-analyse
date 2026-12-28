import hashlib
import json
import os
from bisect import bisect_left
from pathlib import Path
from tempfile import NamedTemporaryFile


def source_key(path):
    stat = path.stat()
    identity = (str(path), stat.st_size, stat.st_mtime_ns)
    return hashlib.sha256(repr(identity).encode()).hexdigest()[:20]


def output_dir(path, explicit=None):
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    return cache_root() / source_key(path)


def cache_root():
    root = os.environ.get("VTOOL_CACHE_DIR")
    if root:
        return Path(root).expanduser().resolve()
    cwd = Path.cwd()
    markers = (".git", "pyproject.toml", "project.godot", "package.json", "Assets")
    workspace = next((p for p in (cwd, *cwd.parents)
                      if any((p / marker).exists() for marker in markers)), None)
    root = workspace / ".cache" if workspace else Path.home() / ".cache"
    return root / "video-analyse"


def nearest(pts, time):
    right = bisect_left(pts, time)
    if right == 0:
        return 0
    if right == len(pts) or time - pts[right - 1] <= pts[right] - time:
        return right - 1
    return right


def read_manifest(directory, path):
    try:
        result = json.loads((directory / "manifest.json").read_text())
        if (result["version"] == "1.0" and result["source_key"] == source_key(path)
                and result["pts_index"] and result["pts_ticks"]):
            return result
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def write_manifest(directory, manifest):
    write_json(directory / "manifest.json", manifest)


def write_json(path, value):
    directory = path.parent
    directory.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(value, file, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            file.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
