"""Shared 16 kHz mono PCM handling for both offline recognition engines."""

import math

RATE = 16000
FRAME = RATE // 50  # 20 ms
PAUSE_FRAMES = 35
MIN_FRAMES = 150


def _active_frames(audio):
    # NumPy is provided by the selected speech runtime, never required by Core.
    import numpy as np

    size = FRAME * 3000
    for start in range(0, len(audio), size):
        block = audio[start:start + size]
        frames = block[:len(block) // FRAME * FRAME].reshape(-1, FRAME)
        power = np.einsum("ij,ij->i", frames, frames) / FRAME
        for index in np.flatnonzero(power >= 1e-5):
            yield start // FRAME + int(index)


def _cuts(active):
    """Prefer the longer pause when cuts compete for the same short utterance."""
    first = previous = None
    pauses = []
    for frame in active:
        if first is None:
            first = frame
        elif frame - previous - 1 >= PAUSE_FRAMES and previous - first + 1 >= MIN_FRAMES:
            pauses.append((previous + 1, frame))
        previous = frame
    pending = None
    for left, right in pauses:
        if previous - right + 1 < MIN_FRAMES:
            break
        if pending is not None:
            if left - pending[1] >= MIN_FRAMES:
                yield pending
            elif right - left <= pending[1] - pending[0]:
                continue
        pending = left, right
    if pending is not None:
        yield pending


def _boundary(audio, left, right):
    middle = (left + right) * FRAME // 2
    # Some decoders date the first subtitle at the chunk start. Move the cut
    # closer to the next voice only through exact zeros, preserving quiet audio.
    near_voice = (right - 10) * FRAME
    return middle if audio[middle:near_voice].any() else near_voice


def _timed_rows(result, offset, limit):
    """Repair timestamps inside one chunk. Never attach text to a different language chunk."""
    rows = []
    pending = []
    adjusted = False
    for row in result.get("segments") or []:
        words = str(row.get("text") or "").strip()
        if not words:
            continue
        try:
            start, end = float(row["start"]), float(row["end"])
            if not math.isfinite(start) or not math.isfinite(end):
                raise ValueError
            left = max(round(offset + start, 2), rows[-1]["end"] if rows else offset)
            right = min(limit, round(offset + end, 2))
        except (KeyError, ValueError, TypeError, OverflowError):
            left = right = offset
        if left >= right:
            adjusted = True
            if rows:
                rows[-1]["text"] += " " + words
            else:
                pending.append(words)
            continue
        rows.append(dict(start=left, end=right, text=" ".join([*pending, words])))
        pending.clear()

    text = str(result.get("text") or "").strip()
    spoken = " ".join(r["text"] for r in rows) or " ".join(pending)
    if not text:
        text = spoken
    if text and (not rows or "".join(text.split()) != "".join(spoken.split())):
        # Missing or partial timestamps cannot locate the omitted words reliably.
        rows = [dict(start=offset, end=limit, text=text)] if limit > offset else []
        adjusted = True
    return text, rows, adjusted


def recognize(audio, infer, language, split, *, progress=None):
    """Recognize without concatenating audio or removing pauses from the timeline."""
    if not audio.any():
        return dict(text="", segments=[], language=language or "")
    cuts = [_boundary(audio, *pause) for pause in _cuts(_active_frames(audio))] if split else []
    texts, rows, languages = [], [], []
    adjusted = False
    start = 0
    for end in [*cuts, len(audio)]:
        result = infer(audio[start:end] if cuts else audio)
        text, timed, repaired = _timed_rows(result, round(start / RATE, 2), round(end / RATE, 2))
        adjusted |= repaired
        rows.extend(timed)
        if text:
            texts.append(text)
            detected = result.get("language")
            if detected and detected not in languages:
                languages.append(detected)
        start = end
        if progress and end < len(audio):
            progress(end / RATE)
    merged = dict(text="\n".join(texts), segments=rows, language=language or ", ".join(languages))
    if adjusted:
        merged["timing_adjusted"] = True
    return merged
