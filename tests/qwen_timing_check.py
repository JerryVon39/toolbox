"""Score offline trial timings. No subtitles are published by this diagnostic."""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import re
import statistics
from xml.etree import ElementTree
from zipfile import ZipFile


def letters(text):
    return "".join(c.casefold() for c in text if c.isalnum())


def spans(text, observations):
    """Map tokens back to original punctuation without retyping the transcript."""
    offsets = []
    for i, char in enumerate(text):
        offsets.extend([i] * len(letters(char)))
    parts = [letters(row["word"]) for row in observations]
    if not all(parts) or "".join(parts) != letters(text):
        raise ValueError("Token sequence differs from the ASR transcript")
    cursor = 0
    for i, (row, part) in enumerate(zip(observations, parts)):
        left = offsets[cursor] if i else 0
        cursor += len(part)
        right = offsets[cursor] if cursor < len(offsets) else len(text)
        yield text[left:right], float(row["start"]), float(row["end"])


def group_words(text, words, start, end):
    """Keep invalid tokens with nearby text, never manufacture a point timestamp."""
    if not text.strip():
        if words:
            raise ValueError("Unexpected words in empty block")
        return [], 0
    timed = []
    pending = ""
    invalid = 0
    for fragment, a, b in spans(text, words):
        lower = timed[-1]["end"] if timed else start
        if not (math.isfinite(a) and math.isfinite(b) and lower <= a < b <= end and b-a <= 2.5):
            invalid += 1
            pending += fragment
            continue
        timed.append(dict(start=a, end=b, text=pending+fragment))
        pending = ""
    if not timed:
        raise ValueError("No credible time anchor")
    timed[-1]["text"] += pending
    cues = []
    for unit in timed:
        previous = cues[-1] if cues else None
        if previous and (unit["start"] - previous["end"] < .65
                         and unit["end"] - previous["start"] <= 6
                         and len(previous["text"] + unit["text"]) <= 76
                         and not re.search(r"[。！？.!?]\s*$", previous["text"])):
            previous["text"] += unit["text"]
            previous["end"] = unit["end"]
        else:
            cues.append(unit.copy())
    # Reconsider punctuation-only breaks that leave a flash of less than 400 ms.
    # Keep isolated interjections separate instead of spanning a long pause.
    i = 0
    while i < len(cues):
        cue = cues[i]
        if cue["end"] - cue["start"] < .4:
            candidates = []
            for j in (i-1, i):
                if 0 <= j < len(cues)-1:
                    left, right = cues[j:j+2]
                    gap = right["start"] - left["end"]
                    if (gap < .65 and right["end"] - left["start"] <= 6
                            and len(left["text"] + right["text"]) <= 76):
                        candidates.append((gap, j))
            if candidates:
                _, i = min(candidates)
                left, right = cues[i:i+2]
                cues[i:i+2] = [dict(text=left["text"]+right["text"],
                                    start=left["start"], end=right["end"])]
                continue
        i += 1
    if "".join(c["text"] for c in cues) != text:
        raise ValueError("Text loss in cue grouping")
    return cues, invalid


def group_transcript(transcript, alignment):
    if transcript["pcm_hash"] != alignment["pcm_hash"]:
        raise ValueError("Audio mismatch")
    by_block = defaultdict(list)
    for word in alignment["raw_words"]:
        by_block[word["block"]].append(word)
    blocks = transcript["blocks"]
    if alignment["chunks"] != len(blocks) or any(i < 0 or i >= len(blocks) for i in by_block):
        raise ValueError("Block count mismatch")
    edges = transcript.get("sample_edges")
    if edges is None:
        edges = [i * transcript["chunk_seconds"] * 16000 for i in range(len(blocks))]
        edges.append(round(transcript["duration"] * 16000))
    if (len(edges) != len(blocks)+1 or edges[0] != 0
            or edges[-1] != round(transcript["duration"] * 16000)
            or any(type(edge) is not int for edge in edges)
            or any(not 0 < b-a <= transcript["chunk_seconds"]*16000 for a,b in zip(edges,edges[1:]))):
        raise ValueError("Invalid boundaries")
    grouped = []
    pending = []
    invalid = 0
    for i, block in enumerate(blocks):
        text = block["text"]
        try:
            cues, n = group_words(text, by_block[i], edges[i]/16000, edges[i+1]/16000)
        except ValueError as exc:
            # Count missing blocks against the text score instead of exporting
            # a misleading full-block caption. The reference JSON stays intact.
            pending.append({"block": i, "reason": str(exc)})
            continue
        grouped.extend(cues)
        invalid += n
    return grouped, pending, invalid


def tokens(text):
    return re.findall("[a-z0-9]+", text.lower().replace("'", "").replace("’", ""))


def ami_reference(archive, meeting, duration):
    refs = []
    with ZipFile(archive) as z:
        for name in z.namelist():
            if not name.startswith("words/"+meeting+".") or not name.endswith(".words.xml"):
                continue
            for word in ElementTree.fromstring(z.read(name)).findall("w"):
                if word.get("punc") or not word.get("starttime"):
                    continue
                start = float(word.get("starttime"))
                if start < duration:
                    refs.extend((start, token) for token in tokens(word.text or ""))
    if not refs:
        raise ValueError("No annotations for this meeting")
    return sorted(refs, key=lambda pair: pair[0])


def score(cues, refs):
    from rapidfuzz.distance import Levenshtein
    words, starts = [], {}
    for item in cues:
        parts = tokens(item["text"])
        if parts:
            starts[len(words)] = item["start"]
            words.extend(parts)
    truth = [word for _,word in refs]
    shifts = []
    for tag, a, _, b, stop in Levenshtein.opcodes(truth,words):
        if tag == "equal":
            shifts.extend(starts[idx]-refs[a+idx-b][0] for idx in range(b,stop-1) if idx in starts)
    result = dict(reference=len(refs), edits=Levenshtein.distance(truth,words),
                  cues=len(cues), matched=len(shifts))
    if shifts:
        result.update(median_abs=round(statistics.median(map(abs, shifts)),3),
                      p90_abs=round(sorted(map(abs, shifts))[int(.9*len(shifts))],3))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("transcript", type=Path)
    parser.add_argument("alignment", type=Path)
    parser.add_argument("annotations", type=Path)
    parser.add_argument("--meeting", default="ES2004c")
    args = parser.parse_args()
    transcript = json.loads(args.transcript.read_text("utf8"))
    alignment = json.loads(args.alignment.read_text("utf8"))
    cues, skipped, invalid = group_transcript(transcript, alignment)
    refs = ami_reference(args.annotations, args.meeting, transcript["duration"])
    metrics = score(cues, refs)
    metrics.update(unlocated=skipped, merged_anchors=invalid,
                   short=sum(c["end"]-c["start"] < .4 for c in cues),
                   oversized=sum(len(c["text"]) > 76 for c in cues))
    print(json.dumps(metrics))
