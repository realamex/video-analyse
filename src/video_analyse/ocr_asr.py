import os
import sys
from io import BytesIO

import numpy as np
from PIL import Image
from scipy.ndimage import sobel


def ink_mask(image):
    gray = image.convert("L")
    gray.thumbnail((160, 80), Image.Resampling.BILINEAR)
    pixels = np.asarray(gray, dtype=np.int16)
    dx = sobel(pixels, axis=1)
    dy = sobel(pixels, axis=0)
    return ((np.abs(dx) + np.abs(dy) >= 135) & (pixels >= 120)) | (pixels >= 210)


def mask_key(mask):
    image = Image.fromarray(mask.astype(np.uint8) * 255)
    samples = np.asarray(image.resize((17, 16), Image.Resampling.BILINEAR), dtype=np.uint8)
    differences = samples[:, 1:] > samples[:, :-1]
    return np.packbits(differences).tobytes()


class ChangeOCR:
    def __init__(self, recognize, min_ink=0.003, min_change=0.045):
        self.recognize = recognize
        self.min_ink = min_ink
        self.min_change = min_change
        self.previous = self.last_recognized = None
        self.text = ""
        self.cache = {}
        self.intervals = []

    def observe(self, index, image):
        mask = ink_mask(image)
        ink = np.count_nonzero(mask)
        previous = self.previous
        self.previous = mask
        if ink < max(2, mask.size * self.min_ink):
            self.text = ""
            self.last_recognized = None
        elif (self.last_recognized is None or
              self.changed(mask, previous) or self.changed(mask, self.last_recognized)):
            key = mask_key(mask)
            cached = self.cache.get(key)
            # Preserve rare distinct glyphs that collide at dHash resolution.
            if cached is None or self.changed(mask, cached[0]):
                if len(self.cache) >= 512:
                    self.cache.pop(next(iter(self.cache)))
                self.cache[key] = mask, self.recognize(image).strip()
            self.text = self.cache[key][1]
            self.last_recognized = mask
        if self.text:
            last = self.intervals[-1] if self.intervals else None
            if last and last["text"] == self.text and last["end_frame"] + 1 == index:
                last["end_frame"] = index
            else:
                self.intervals.append(dict(start_frame=index, end_frame=index, text=self.text))

    def changed(self, mask, prior):
        if prior is None or mask.shape != prior.shape:
            return True
        return np.count_nonzero(mask ^ prior) / max(1, np.count_nonzero(mask | prior)) >= self.min_change

    def finish(self):
        return self.intervals


def vision_engine(fast):
    import objc
    import Foundation
    import Vision

    def recognize(image):
        if image.height < 64:
            image = image.resize((image.width * 2, image.height * 2), Image.Resampling.LANCZOS)
        buffer = BytesIO()
        image.save(buffer, format="PNG", compress_level=0)
        encoded = buffer.getvalue()
        with objc.autorelease_pool():
            request = Vision.VNRecognizeTextRequest.alloc().init()
            request.setUsesLanguageCorrection_(False)
            request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelFast if fast
                                         else Vision.VNRequestTextRecognitionLevelAccurate)
            request.setRecognitionLanguages_(["zh-Hans", "en-US"])
            data = Foundation.NSData.dataWithBytes_length_(encoded, len(encoded))
            handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(data, {})
            success, error = handler.performRequests_error_([request], None)
            if not success:
                raise ValueError(f"Apple Vision OCR failed: {error}")
            candidates = [result.topCandidates_(1) for result in request.results() or []]
            return "\n".join(str(candidate[0].string()) for candidate in candidates if candidate)

    return recognize


def rapid_engine():
    from rapidocr_onnxruntime import RapidOCR

    engine = RapidOCR(det_use_cuda=False, cls_use_cuda=False, rec_use_cuda=False,
                      det_limit_side_len=480)

    def recognize(image):
        result, _ = engine(np.ascontiguousarray(np.asarray(image)[:, :, ::-1]), use_cls=False,
                           use_det=image.height >= 65)
        return "\n".join(str(row[-2]) for row in result or [])

    return recognize


def create_ocr(fast=False):
    engine = os.getenv("VTOOL_OCR_ENGINE", "auto")
    if engine not in {"auto", "vision", "rapid"}:
        raise ValueError("VTOOL_OCR_ENGINE must be auto, vision, or rapid")
    if engine == "vision" and sys.platform != "darwin":
        raise ValueError("Apple Vision requires macOS; set VTOOL_OCR_ENGINE=rapid and run uv sync --extra ocr-rapid")
    if engine != "rapid" and sys.platform == "darwin":
        try:
            return ChangeOCR(vision_engine(fast))
        except ImportError:
            if engine == "vision":
                raise ValueError("Apple Vision OCR unavailable; run uv sync or select RapidOCR") from None
    try:
        return ChangeOCR(rapid_engine())
    except ImportError:
        raise ValueError("OCR engine unavailable; install RapidOCR with uv sync --extra ocr-rapid") from None
