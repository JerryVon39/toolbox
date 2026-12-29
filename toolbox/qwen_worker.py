"""One offline Qwen inference stage per process. Never imports Flask."""

import itertools
import json
import os
import sys
from pathlib import Path


def main():
    base, overlay, action, folder, lang, mode, work = sys.argv[1:]
    root = Path(work)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.path.insert(0, base)
    if overlay:
        sys.path.insert(0, overlay)
    os.environ.update(
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        TOKENIZERS_PARALLELISM="false",
        NUMBA_CACHE_DIR=str(root / "numba"),
    )
    import numpy as np
    import torch
    from qwen_asr import Qwen3ASRModel, Qwen3ForcedAligner
    from qwen_audio import choose_device, vad_points

    torch.set_num_threads(min(6, os.cpu_count() or 1))
    if action == "check":
        from faster_whisper.vad import VadOptions

        print(torch.__version__, VadOptions.__name__)
        return
    device = choose_device("cuda" if overlay else "cpu", torch)
    if overlay and device != "cuda":
        sys.exit(35)
    pcm = np.memmap(root / "audio.pcm", mode="c", dtype="<f4")
    if not len(pcm) or not np.isfinite(pcm).all():
        raise ValueError("Invalid PCM")
    options = {
        "device_map": device,
        "dtype": torch.bfloat16,
        "attn_implementation": "sdpa",
        "local_files_only": True,
        "trust_remote_code": False,
    }

    def progress(seconds):
        (root / "seconds").write_text(str(seconds), encoding="ascii")

    if action == "asr":
        # Whole recognition still bounds very long model requests.
        limit = 28 if mode == "subtitles" else 120
        edges = (
            vad_points(pcm, 28)
            if mode in ("subtitles", "pauses")
            else [*range(0, len(pcm), limit * 16000), len(pcm)]
        )
        model = None
        blocks = []
        for start, end in itertools.pairwise(edges):
            part = pcm[start:end]
            row = None
            if part.any():
                if model is None:
                    model = Qwen3ASRModel.from_pretrained(
                        folder, max_inference_batch_size=1, max_new_tokens=2048, **options
                    )
                    progress(0)
                row = model.transcribe(audio=(part, 16000), language=lang or None)[0]
            blocks.append(
                {"text": row.text.strip() if row else "", "language": row.language if row else ""}
            )
            progress(end / 16000)
        result = {
            "text": "\n".join(b["text"] for b in blocks if b["text"]),
            "language": ", ".join(dict.fromkeys(b["language"] for b in blocks if b["language"])),
            "blocks": blocks,
            "edges": edges,
        }
    elif action == "align":
        from qwen_timeline import captions

        reference = json.loads((root / "asr.json").read_text("utf8"))
        filtered = np.memmap(root / "filtered.pcm", mode="c", dtype="<f4")
        aligner = Qwen3ForcedAligner.from_pretrained(folder, **options)
        result = captions(
            aligner, pcm, reference, reference["edges"], lang or None, filtered=filtered, progress=progress
        )
    else:
        raise ValueError("Unknown stage")
    result["device"] = device
    (root / (action + ".json")).write_text(json.dumps(result, ensure_ascii=False), encoding="utf8")


if __name__ == "__main__":
    main()
