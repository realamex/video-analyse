import numpy as np
from PIL import Image

from .decoder import decoded_frames, display_frame
from .render import crop


def gray_image(frame):
    width = min(160, frame.width)
    height = max(1, round(width * frame.height / frame.width))
    return frame.reformat(width=width, height=height, format="gray").to_ndarray()


def difference(previous, current):
    if previous is None:
        return None
    return float(np.abs(current.astype(np.int16) - previous).mean() / 255)


class LocalMotion:
    """Rank persistent, spatially concentrated changes between adjacent source frames."""

    def __init__(self):
        self.previous = self.earlier = None
        self.index = -2
        self.active = {}
        self.events = []

    def observe(self, index, timestamp, region, source_size, origin, selected):
        gray = region.convert("L")
        edge = min(960, max(480, max(gray.size) // 2))
        gray.thumbnail((edge, edge), Image.Resampling.BOX)
        if min(gray.size) < 4:
            self.active.clear()
            self.previous = self.earlier = None
            return
        pixels = np.pad(np.asarray(gray, dtype=np.int16), 1, mode="edge")
        horizontal = pixels[:, :-2] + pixels[:, 1:-1] + pixels[:, 2:]
        # Keep box sums to avoid rounding away changes near the intensity threshold.
        smooth = horizontal[:-2] + horizontal[1:-1] + horizontal[2:]
        current = {}
        if (selected and index == self.index + 1 and self.previous is not None
                and self.previous.shape == smooth.shape):
            current = self.blocks(index, timestamp, smooth, region.size, source_size, origin)
        self.active = current
        self.earlier = self.previous if index == self.index + 1 else None
        self.previous = smooth
        self.index = index

    def blocks(self, index, timestamp, smooth, region_size, source_size, origin):
        height, width = smooth.shape
        ys = np.arange(5) * height // 4
        xs = np.arange(5) * width // 4
        mask = np.abs(smooth - self.previous) > 90
        counts = np.add.reduceat(np.add.reduceat(mask, xs[:-1], axis=1, dtype=np.int32), ys[:-1], axis=0)
        ratios = counts / (np.diff(ys)[:, None] * np.diff(xs))
        total = ratios.sum()
        current = {}
        for y, x in zip(*np.nonzero((counts >= 3) & (ratios > 0.001))):
            score = float(ratios[y, x])
            # Remove the candidate block before estimating background motion.
            background = (total - score) / 15
            if score < 3 * background:
                continue
            key = (int(y), int(x))
            roi = [round((offset + edge * size / sampled) / full, 6)
                   for edge, size, sampled, full, offset in (
                       (xs[x], region_size[0], width, source_size[0], origin[0]),
                       (ys[y], region_size[1], height, source_size[1], origin[1]),
                       (xs[x + 1], region_size[0], width, source_size[0], origin[0]),
                       (ys[y + 1], region_size[1], height, source_size[1], origin[1]))]
            event = dict(frame=index, t=timestamp, roi=roi, score=score)
            if key in self.active and self.earlier is not None and self.earlier.shape == smooth.shape:
                tile = np.s_[ys[y]:ys[y + 1], xs[x]:xs[x + 1]]
                # An isolated noisy frame produces two transitions but no lasting displacement.
                if np.count_nonzero(np.abs(smooth[tile] - self.earlier[tile]) > 90) >= 3:
                    self.events.append(max(event, self.active[key], key=lambda item: item["score"]))
            current[key] = event
        return current

    def peaks(self):
        peaks = []
        for event in sorted(self.events, key=lambda item: (-item["score"], item["frame"])):
            if all(abs(event["frame"] - peak["frame"]) > 3 for peak in peaks):
                peaks.append(dict(event, score=round(event["score"], 4)))
                if len(peaks) == 5:
                    break
        return peaks


def video_signals(path, manifest, watch=None, ocr=None, ocr_roi=None):
    pts = manifest["pts_index"]
    deltas = [None] * len(pts)
    roi_curve = [None] * len(pts) if watch else []
    previous = previous_roi = None
    for index, frame in decoded_frames(path, manifest):
        gray = gray_image(frame)
        deltas[index] = difference(previous, gray)
        previous = gray
        if index == 0:
            manifest["meta"]["rotation"] = int(frame.rotation) % 360
        if watch or ocr:
            image = display_frame(frame, manifest)
            if watch:
                region = crop(image, watch)
                region.thumbnail((160, 160))
                roi = np.asarray(region, dtype=np.float32)
                if previous_roi is not None:
                    roi_curve[index] = float(np.mean(((roi - previous_roi) / 255) ** 2))
                previous_roi = roi
            if ocr:
                ocr.observe(index, crop(image, ocr_roi))
    roi_changes = [dict(frame=i, t=pts[i], score=score)
                   for i, score in enumerate(roi_curve) if score is not None and score >= 0.005]
    diff_peaks = [dict(frame=i, t=pts[i], delta=delta) for i, delta in enumerate(deltas)
                  if delta is not None and delta > 0 and (deltas[i - 1] or 0) <= delta
                  and (i + 1 == len(deltas) or delta > (deltas[i + 1] or 0))]
    return dict(deltas=deltas, diff_peaks=diff_peaks, roi_curve=roi_curve, roi_changes=roi_changes,
                ocr=ocr.finish() if ocr else [])


def hitstops(deltas, onsets, threshold=0.004):
    peaks = {event["frame"] for event in onsets}
    result = []
    start = None
    for index, value in enumerate([*deltas, None]):
        if value is not None and value < threshold:
            if start is None:
                start = index
            continue
        if start is not None:
            if (3 <= index - start <= 12 and start > 0 and (deltas[start - 1] or 0) >= threshold
                    and any(i in peaks for i in range(start - 2, index + 2))):
                result.append(dict(start_frame=start, end_frame=index - 1, len_frames=index - start))
            start = None
    return result
