"""Shared offline Qwen alignment decoder and readable subtitle layout."""

from __future__ import annotations

import itertools
import math
import re
import unicodedata


def letters(text):
    return "".join(c.casefold() for c in text if c.isalnum())


def fragments(text, words):
    """Restore punctuation directly from the transcript, not the tokenizer."""
    offsets = [i for i, c in enumerate(text) for _ in letters(c)]
    parts = [letters(w) for w in words]
    if not parts or not all(parts) or "".join(parts) != letters(text):
        raise ValueError("Alignment tokens do not match the transcript")
    cursor = 0
    out = []
    for part in parts:
        left = offsets[cursor] if cursor else 0
        cursor += len(part)
        right = offsets[cursor] if cursor < len(offsets) else len(text)
        out.append(text[left:right])
    if "".join(out) != text or not all(x.strip() for x in out):
        raise ValueError("Cannot safely restore punctuation")
    return out


def width(text):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text.strip() if c != "\n")


def decode(text, words, scores, pcm):
    """Maximise joint alignment scores on a 40 ms grid, preserving word order."""
    import numpy as np

    pieces = fragments(text, words)
    frames = len(pcm) // 640
    if frames < len(words) or scores.shape != (2 * len(words), frames + 1) or not np.isfinite(scores).all():
        raise ValueError("Invalid alignment dimensions or scores")
    energy = np.mean(pcm[: frames * 640].reshape(-1, 640) ** 2, axis=1)
    if not np.isfinite(energy).all() or not energy.any():
        raise ValueError("No audio for nonempty text")
    grid = np.arange(frames + 1)
    quiet = np.clip((-10 * np.log10(energy + 1e-12) - 58) / 17, 0, 1)
    silence = np.r_[0, np.cumsum(quiet)]
    # Cut across neither a measured digital gap nor an adjacent word.
    zeros = np.r_[0, np.cumsum(energy == 0)]
    prev = np.zeros(frames + 1)
    path = []
    for i, word in enumerate(words):
        begin, finish = scores[2 * i : 2 * i + 2]
        # Compare ending the preceding word nearby with an unrestricted
        # pause. Prefix maxima avoid a quadratic scan over all times.
        best = np.maximum.accumulate(prev)
        last = np.maximum.accumulate(np.where(prev == best, grid, 0))
        if i and not re.search(r"[.!?。？！]\s*$", pieces[i - 1]):
            near = np.stack([np.pad(prev, (j, 0), constant_values=-np.inf)[: frames + 1] for j in range(5)])
            gap = near.argmax(axis=0)
            contiguous = near[gap, grid]
            choose = contiguous > best - 2.5
            last = np.where(choose, grid - gap, last)
            best = np.where(choose, contiguous, best - 2.5)
        # A word must occupy a positive interval. Penalise phonetic stretches,
        # but allow a short word in rapid speech to take just one frame.
        span = np.arange(1, min(40, frames) + 1)[:, None]
        left = grid - span
        starts = left.clip(min=0)
        typical = min(12, 2 + width(word) * 0.85)
        penalty = np.maximum(span - typical * 1.65, 0) * 0.5 + np.maximum(typical * 0.65 - span, 0) * 0.8
        costs = (best + begin)[starts] - penalty - (silence[grid] - silence[starts]) * 1.2
        costs[(left < 0) | (zeros[grid] - zeros[starts] >= np.minimum(3, span))] = -np.inf
        k = costs.argmax(axis=0)
        choice = starts[k, grid]
        path.append((choice, last))
        prev = costs[k, grid] + finish
    end = int(prev.argmax())
    if not np.isfinite(prev[end]):
        raise ValueError("No non-overlapping alignment within audio")
    units = []
    for piece, (start_index, previous) in zip(reversed(pieces), reversed(path)):
        begin = int(start_index[end])
        units.append({"text": piece, "start": begin * 40, "end": end * 40})
        end = int(previous[begin])
    return units[::-1]


def interleave(first, shifted, frames):
    """Combine two 80 ms grids offset by half a frame."""
    import numpy as np

    n = frames + 1
    out = np.empty((len(first), n), dtype=np.float32)
    for shift, values in enumerate((first, shifted)):
        count = out[:, shift::2].shape[1]
        sample = values[:, shift : shift + count]
        out[:, shift::2] = sample - sample.max(axis=1, keepdims=True)
    # Reward positions with support in both views.
    pad = np.pad(out, ((0, 0), (1, 1)), mode="edge")
    return out * 0.5 + (pad[:, :-2] + pad[:, 2:]) * 0.25


_STOP = re.compile(r"""[.?!…。！？]["'”’」』）)]*\s*$""")
_SOFT = re.compile(r"[,，、;；:：]\s*$")


def wrap(text):
    text = " ".join(text.split())
    if width(text) <= 40:
        return text
    choices = []
    for i, c in enumerate(text[1:], 1):
        left, right = text[:i].rstrip(), text[i:].lstrip()
        if not left or not right or left[-1] in "《「（【“" or right[0] in "。、,.，？?！!：；:;)]”」》】":
            continue
        if not c.isspace() and not text[i - 1].isspace() and width(c) == width(text[i - 1]) == 1:
            continue
        a, b = width(left), width(right)
        if max(a, b) <= 40:
            choices.append(
                (abs(a - b) - 6 * bool(_SOFT.search(left) or _STOP.search(left)), left + "\n" + right)
            )
    return min(choices)[1] if choices else None


def layout(units, duration, *, speed=24, barriers=()):
    """Find a low-cost partition with non-overlapping, readable display intervals (ms)."""
    from bisect import bisect_right

    if not units:
        return []
    partitions = [bisect_right(barriers, u["start"]) for u in units]
    end = 0
    for u in units:
        if not end <= u["start"] < u["end"] <= duration or not u["text"].strip():
            raise ValueError("Invalid word interval")
        end = u["end"]
    # State is (cost, end time, previous state, cue). Retain the Pareto
    # frontier: a later end is only useful when it reduces cost.
    states = [[(0.0, 0, None, None)]]
    for j, last in enumerate(units):
        candidates = []
        text = ""
        for i in range(j, -1, -1):
            first = units[i]
            if partitions[i] != partitions[j] or (i < j and units[i + 1]["start"] - first["end"] >= 650):
                break
            text = first["text"] + text
            count = width(text)
            if count > 76 or last["end"] - first["start"] > 6400:
                break
            if not states[i]:
                continue
            if i and first["start"] - units[i - 1]["end"] >= 650:
                lo = (first["start"] + units[i - 1]["end"] + 1) // 2
            else:
                lo = 0
            hi = duration
            gap = units[j + 1]["start"] - last["end"] if j + 1 < len(units) else 1000
            if j + 1 < len(units) and gap >= 650:
                hi = (last["end"] + units[j + 1]["start"]) // 2
            section = partitions[i]
            if section:
                lo = max(lo, barriers[section - 1])
            if section < len(barriers):
                hi = min(hi, barriers[section])
            # Prefer end punctuation or a natural pause and avoid fragments.
            boundary = 0 if _STOP.search(text) or gap >= 400 else (1 if _SOFT.search(text) else 3)
            internal = sum(1 for u in units[i:j] if _STOP.search(u["text"]))
            cost = 1.25 + boundary + internal * 3.6 + ((count - 36) / 22) ** 2
            minimum = max(440, math.ceil(1000 * count / speed))
            for prev in states[i]:
                for lead in (0, 120, 240, 360):
                    a = max(lo, first["start"] - lead, prev[1])
                    if a - first["start"] > 490 or a >= last["end"]:
                        continue
                    available = min(hi, last["end"] + min(720, max(0, gap - 100), gap // 2))
                    b = max(last["end"], a + minimum, min(a + 900, available))
                    if b - a > 6000 or b > hi or b - last["end"] > 900:
                        continue
                    penalty = ((a - first["start"]) / 115) ** 2 + ((b - last["end"]) / 420) ** 2
                    penalty += max(0, (1000 - (b - a)) / 400) ** 2
                    penalty += max(0, count * 1000 / (b - a) - 18) ** 2 * 0.055
                    candidates.append((prev[0] + cost + penalty, b, prev, (a, b, text)))
        frontier = []
        for candidate in sorted(candidates, key=lambda r: (r[1], r[0])):
            if frontier and candidate[0] >= frontier[-1][0]:
                continue
            if wrap(candidate[3][2]) is not None:
                frontier.append(candidate)
        states.append(frontier)
    if not states[-1]:
        idx = max(i for i, v in enumerate(states) if v)
        raise ValueError(f"Cannot fit readable cues near {units[idx]['start'] / 1000}s")
    state = states[-1][-1]
    cues = []
    while state[3]:
        a, b, text = state[3]
        cues.append({"start": a / 1000, "end": b / 1000, "text": text})
        state = state[2]
    return cues[::-1]


AUDIO_FILTER = (
        "apad=pad_len=400,highpass=f=135,afftdn=nf=-45:tn=1,"
        "dynaudnorm=f=120:g=9:m=60,atrim=start_sample=400"
    )


def filtered_audio(pcm):
    """Apply gain and denoising for alignment only. Compensate the 25 ms FFT delay."""
    import subprocess

    import numpy as np

    result = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "f32le",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-i",
            "pipe:0",
            "-af",
            AUDIO_FILTER,
            "-f",
            "f32le",
            "pipe:1",
        ],
        input=pcm.astype("<f4", copy=False).tobytes(),
        capture_output=True,
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        timeout=300,
    )
    clean = np.frombuffer(result.stdout, dtype="<f4")
    if len(clean) != len(pcm) or not np.isfinite(clean).all():
        raise ValueError("Unexpected filtered audio duration or samples")
    return clean


def word_scores(model, audio, text, language):
    """Access Qwen's timestamp logits before the SDK rounds each token independently."""
    import numpy as np
    import torch

    if model.timestamp_segment_time != 80:
        raise ValueError("Expected the 80 ms Qwen3 ForcedAligner time grid")
    words, prompt = model.aligner_processor.encode_timestamp(text, language)
    fragments(text, words)
    if len(words) > len(audio) // 640:
        raise ValueError("More words than alignment frames")
    views = []
    with torch.inference_mode():
        for shift in (0, 640):
            wave = np.pad(audio, (shift, 0))
            inputs = model.processor(text=[prompt], audio=[wave], padding=True, return_tensors="pt")
            inputs = inputs.to(model.model.device).to(model.model.dtype)
            mask = inputs["input_ids"][0] == model.timestamp_token_id
            if int(mask.sum()) != len(words) * 2:
                raise ValueError("Unexpected timestamp tokens")
            output = model.model.thinker(**inputs).logits
            views.append(output[0, mask, : len(audio) // 1280 + 2].float().cpu().numpy())
            del output
    return words, interleave(*views, len(audio) // 640)


def repair_splits(units, scores, retry):
    """Recheck ambiguous short fragments at the edge of a pause."""
    import numpy as np

    # A strong single word before a gap can be a genuine hesitation.
    # Do not drag it across the gap to improve sentence layout.
    peaks = 1 / np.exp(scores - scores.max(axis=1, keepdims=True)).sum(axis=1)
    repaired = 0
    for j in range(2, len(units)):
        if units[j]["start"] - units[j - 1]["end"] < 900 or _STOP.search(units[j - 1]["text"]):
            continue
        left = j - 1
        while left and not _STOP.search(units[left - 1]["text"]):
            if j - left >= 8 or units[left]["start"] - units[left - 1]["end"] >= 650:
                break
            left -= 1
        if j - left < 2 or min(peaks[2 * left : 2 * j]) >= 0.1:
            continue
        right = j
        if (
            right + 1 < len(units)
            and not _STOP.search(units[right]["text"])
            and units[right + 1]["start"] - units[right]["end"] < 650
        ):
            right += 1
        phrase = "".join(w["text"] for w in units[left : right + 1])
        if width(phrase) > 64:
            continue
        anchor = units[j]["start"]
        begin = max(anchor - max(1600, 270 * (j - left)), units[left - 1]["end"] if left else 0)
        end = units[right]["end"] + 600
        if right + 1 < len(units):
            end = min(end, units[right + 1]["start"])
        trial = retry(phrase, begin, end)
        if (
            len(trial) == right - left + 1
            and abs(trial[j - left]["start"] - anchor) <= 240
            and all(b["start"] - a["end"] < 650 for a, b in itertools.pairwise(trial))
            and "".join(w["text"] for w in trial) == phrase
        ):
            units[left : right + 1] = trial
            repaired += 1
    return repaired


def quiet_boundaries(pcm):
    """Midpoints of sustained digital silence, including user-inserted gaps."""
    import numpy as np

    edges = np.flatnonzero(np.diff(np.r_[False, pcm == 0, False]))
    return [int(a + b) // 32 for a, b in edges.reshape(-1, 2) if b - a >= 6400]


def captions(model, pcm, reference, edges, language, *, filtered=None, progress=None):
    if filtered is None:
        filtered = filtered_audio(pcm)
    if len(filtered) != len(pcm):
        raise ValueError("Filtered audio length mismatch")
    units = []
    repairs = 0
    supported = {lang.casefold() for lang in model.get_supported_languages()}
    for i, (a, b) in enumerate(itertools.pairwise(edges)):
        block = reference["blocks"][i]
        text = block["text"]
        if not text.strip():
            continue
        lang = language or block["language"]
        if not lang or lang.casefold() not in supported:
            raise ValueError(f"Unsupported alignment language at block {i + 1}")
        words, scores = word_scores(model, filtered[a:b], text, lang)
        chunk = decode(text, words, scores, pcm[a:b])

        def retry(phrase, begin, end, a=a, b=b, lang=lang):
            x, y = a + begin * 16, min(a + end * 16, b)
            tokens, local = word_scores(model, pcm[x:y], phrase, lang)
            return [
                {"text": w["text"], "start": w["start"] + begin, "end": w["end"] + begin}
                for w in decode(phrase, tokens, local, pcm[x:y])
            ]

        repairs += repair_splits(chunk, scores, retry)
        if units:
            units[-1]["text"] += " "
        for w in chunk:
            units.append({"start": w["start"] + a // 16, "end": w["end"] + a // 16, "text": w["text"]})
        if progress:
            progress(b / 16000)
        else:
            print(f"Subtitles {i + 1}/{len(edges) - 1}", flush=True)
    if not units:
        raise ValueError("No speech to caption")
    barriers = quiet_boundaries(pcm)
    pauses = [
        (l["end"] + r["start"]) // 2 for l, r in itertools.pairwise(units) if r["start"] - l["end"] >= 650
    ]
    cues = layout(units, len(pcm) // 16, barriers=barriers)
    for cue in cues:
        cue["text"] = wrap(cue["text"])
    transcript = "\n".join(b["text"] for b in reference["blocks"] if b["text"])
    validate(cues, reference.get("text", transcript), len(pcm) // 16, sorted(barriers + pauses))
    return {
        "segments": cues,
        "pause_count": len(pauses),
        "silence_count": len(barriers),
        "words": len(units),
        "chunks": len(edges) - 1,
        "local_repairs": repairs,
        "longest_word_ms": max(w["end"] - w["start"] for w in units),
        "shortest_word_ms": min(w["end"] - w["start"] for w in units),
    }


def validate(cues, text, duration_ms, barriers=()):
    from bisect import bisect_right

    last = 0
    for c in cues:
        a, b = (round(c[key] * 1000) for key in ("start", "end"))
        lines = c["text"].splitlines()
        if (
            a < last
            or b > duration_ms
            or not 400 <= b - a <= 6000
            or not 1 <= len(lines) <= 2
            or any(not line.strip() or width(line) > 40 for line in lines)
            or width(c["text"]) > 76
            or width(c["text"]) * 1000 > 24 * (b - a)
            or bisect_right(barriers, a) != bisect_right(barriers, b - 1)
        ):
            raise ValueError(f"Rejected unreadable subtitle at {a} ms")
        last = b
    if not cues or "".join("".join(c["text"].split()) for c in cues) != "".join(text.split()):
        raise ValueError("Incomplete subtitle text")
