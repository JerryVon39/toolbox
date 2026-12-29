"""Pure chunk boundaries and device selection shared with the offline trial."""
import itertools


def choose_device(requested, torch):
    if requested == "cuda":
        try:
            if torch.cuda.is_available() and torch.cuda.mem_get_info()[0] >= 5 * 1024**3:
                return "cuda"
        except RuntimeError:
            # A failed driver probe must not prevent CPU-only transcription.
            pass
    return "cpu"


def split_points(size, limit, pauses):
    """Prefer a pause near the target; never omit or concatenate any samples."""
    import bisect

    starts = [0]
    while size - starts[-1] > limit:
        start = starts[-1]
        stop = start + limit
        tail = min(3 * 16000, limit // 3)
        upper = min(stop, size - tail)
        i = bisect.bisect_right(pauses, upper)
        starts.append(pauses[i - 1] if i and pauses[i - 1] >= start + limit // 2 else upper)
    return starts + [size]


def vad_points(pcm, seconds):
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    spans = get_speech_timestamps(pcm, VadOptions(min_silence_duration_ms=350, speech_pad_ms=0))
    pauses = [(a["end"] + b["start"]) // 2 for a, b in itertools.pairwise(spans)]
    return split_points(len(pcm), seconds * 16000, pauses)


def block_edges(ref, size):
    seconds = ref.get("chunk_seconds")
    if type(seconds) is not int or not 1 <= seconds <= 300:
        raise ValueError("Invalid alignment chunk duration")
    limit = seconds * 16000
    edges = ref.get("sample_edges", [*range(0, size, limit), size])
    if (
        not isinstance(edges, list)
        or len(edges) != len(ref["blocks"]) + 1
        or any(type(x) is not int for x in edges)
        or edges[0] != 0
        or edges[-1] != size
        or any(not 0 < b - a <= limit for a, b in itertools.pairwise(edges))
    ):
        raise ValueError("Transcript blocks must cover the audio exactly once")
    return edges
