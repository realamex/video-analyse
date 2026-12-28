import base64
import json
import mimetypes
import os
import time
from io import BytesIO

from .decoder import decoded_frames, display_frame


INLINE_LIMIT = 20_000_000
FILE_LIMIT = 2_000_000_000
EVENT_INSTRUCTIONS = ('Return JSON with an events array. Each event should have '
                      't_start and t_end in seconds, and a short description.\n')


def configuration(spec):
    spec = spec or os.getenv("VTOOL_ASK_MODEL")
    if not spec:
        if os.getenv("GEMINI_API_KEY"):
            spec = "gemini:gemini-2.5-flash"
        elif os.getenv("OPENAI_API_KEY"):
            spec = "openai:gpt-4.1-mini"
        else:
            raise ValueError("--ask requires --model or a configured provider API key")
    provider, _, model = spec.partition(":")
    if provider not in {"gemini", "openai"} or not model:
        raise ValueError("model must be gemini:<name> or openai:<name>")
    key = os.getenv("VTOOL_ASK_API_KEY") or os.getenv(
        "GEMINI_API_KEY" if provider == "gemini" else "OPENAI_API_KEY")
    if not key:
        raise ValueError(f"missing API key for {provider}; set VTOOL_ASK_API_KEY or the provider key")
    return provider, model, key


def gemini(path, prompt, model, key, mime):
    from google import genai
    from google.genai import types

    size = path.stat().st_size
    if size > FILE_LIMIT:
        raise ValueError("Gemini Files API input exceeds 2 GB")
    uploaded = None
    with genai.Client(api_key=key) as client:
        try:
            if size <= INLINE_LIMIT:
                media = types.Part.from_bytes(data=path.read_bytes(), mime_type=mime)
            else:
                uploaded = client.files.upload(file=path, config={"mime_type": mime})
                active = uploaded
                deadline = time.monotonic() + 120
                while getattr(active.state, "name", None) == "PROCESSING":
                    if time.monotonic() >= deadline:
                        raise ValueError("Gemini video upload did not become active in 120 seconds")
                    time.sleep(1)
                    active = client.files.get(name=uploaded.name)
                if getattr(active.state, "name", None) == "FAILED":
                    raise ValueError("Gemini failed to process the uploaded video")
                media = types.Part.from_uri(file_uri=active.uri, mime_type=active.mime_type or mime)
            response = client.models.generate_content(model=model, contents=[media, prompt],
                                                      config={"response_mime_type": "application/json"})
            return response.text or ""
        finally:
            if uploaded is not None:
                client.files.delete(name=uploaded.name)


def data_url(data, mime):
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def frame_blocks(path, manifest):
    count = len(manifest["pts_ticks"])
    slots = min(12, count)
    indices = [round(i * (count - 1) / max(1, slots - 1)) for i in range(slots)]
    blocks = []
    for index, frame in decoded_frames(path, manifest, indices):
        image = display_frame(frame, manifest)
        image.thumbnail((768, 768))
        buffer = BytesIO()
        image.save(buffer, format="JPEG", quality=84)
        stamp = manifest["pts_index"][index]
        blocks.extend([{"type": "text", "text": f"Source frame {index}, PTS {stamp:.6f}s"},
                       {"type": "image_url", "image_url": {"url": data_url(buffer.getvalue(), "image/jpeg")}}])
    return blocks


def openai_compat(path, prompt, model, key, mime, manifest):
    from openai import OpenAI

    dialect = os.getenv("VTOOL_ASK_DIALECT", "video_url")
    if dialect not in {"video_url", "input_video", "frames_fallback"}:
        raise ValueError("VTOOL_ASK_DIALECT must be video_url, input_video, or frames_fallback")
    base_url = os.getenv("VTOOL_ASK_BASE_URL") or os.getenv("OPENAI_BASE_URL")
    with OpenAI(api_key=key, base_url=base_url) as client:
        if dialect == "input_video":
            url = data_url(path.read_bytes(), mime)
            response = client.responses.create(model=model, input=[{"role": "user", "content": [
                {"type": "input_text", "text": prompt}, {"type": "input_video", "video_url": url}]}])
            return response.output_text or ""
        if dialect == "frames_fallback":
            media = frame_blocks(path, manifest)
        else:
            url = data_url(path.read_bytes(), mime)
            media = [{"type": "video_url", "video_url": {"url": url}}]
        response = client.chat.completions.create(model=model, messages=[{"role": "user", "content": [
            {"type": "text", "text": prompt}, *media]}])
        return response.choices[0].message.content or ""


def ask(path, manifest, prompt, spec=None):
    provider, model, key = configuration(spec)
    mime = mimetypes.guess_type(path.name)[0] or "video/mp4"
    prompt = EVENT_INSTRUCTIONS + prompt
    text = (gemini(path, prompt, model, key, mime) if provider == "gemini" else
            openai_compat(path, prompt, model, key, mime, manifest))
    payload = text.strip()
    if payload.startswith("```") and payload.endswith("```"):
        payload = payload.partition("\n")[2][:-3].strip()
    try:
        parsed = json.loads(payload)
        events = parsed.get("events", []) if isinstance(parsed, dict) else parsed
        if not isinstance(events, list):
            events = []
    except ValueError:
        events = []
    return dict(provider=provider, model=model, events=events, text=text)
