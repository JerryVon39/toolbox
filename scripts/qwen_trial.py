"""Opt-in offline evaluation only. Run with a separate qwen-asr interpreter."""

import argparse
import hashlib
import itertools
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def verify(folder, role):
    # -I omits the script directory. Import only from this checkout.
    if __package__:
        from .qwen_assets import validate
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        try:
            from qwen_assets import validate
        finally:
            sys.path.pop(0)
    validate(folder, role)


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "toolbox"))
try:
    from qwen_audio import block_edges, choose_device, vad_points
finally:
    sys.path.pop(0)


def worker(args):
    from math import gcd

    import numpy as np
    import psutil
    import soundfile
    import torch
    from scipy.signal import resample_poly

    torch.set_num_threads(min(6, os.cpu_count() or 1))
    role = "align" if args.reference else "asr"
    verify(args.weights, role)
    device = choose_device(args.device, torch)
    settings = {
        "device_map": device,
        "dtype": torch.bfloat16,
        "attn_implementation": "sdpa",
        "local_files_only": True,
        "trust_remote_code": False,
    }
    audio, rate = soundfile.read(args.audio, dtype="float32", always_2d=True)
    pcm = audio.mean(axis=1)
    if rate != 16000:
        factor = gcd(rate, 16000)
        pcm = resample_poly(pcm, 16000 // factor, rate // factor)
    if not len(pcm) or not np.isfinite(pcm).all():
        raise ValueError("Empty or nonfinite PCM")
    start = time.monotonic()
    result = {"device": device, "requested": args.device, "duration": len(pcm) / 16000}
    result["pcm_hash"] = hashlib.sha256(pcm.tobytes()).hexdigest()
    if role == "asr":
        from qwen_asr import Qwen3ASRModel

        model = Qwen3ASRModel.from_pretrained(
            str(args.weights), max_inference_batch_size=1, max_new_tokens=2048, **settings
        )
        loaded = time.monotonic()
        blocks = []
        edges = (
            vad_points(pcm, args.chunk_seconds)
            if args.vad
            else [*range(0, len(pcm), args.chunk_seconds * 16000), len(pcm)]
        )
        if args.vad:
            result["sample_edges"] = edges
        for i, end in itertools.pairwise(edges):
            part = pcm[i:end]
            row = model.transcribe(audio=(part, 16000), language=args.language)[0] if part.any() else None
            blocks.append({"text": row.text if row else "", "language": row.language if row else ""})
            if len(blocks) == 1:
                result["first_block_seconds"] = time.monotonic() - loaded
            print(f"ASR {len(blocks)}/{len(edges) - 1}", flush=True)
        languages = list(dict.fromkeys(b["language"] for b in blocks if b["language"]))
        result.update(
            text="\n".join(b["text"] for b in blocks if b["text"]),
            language=", ".join(languages),
            blocks=blocks,
            chunk_seconds=args.chunk_seconds,
        )
    else:
        from qwen_asr import Qwen3ForcedAligner

        ref = json.loads(args.reference.read_text("utf8"))
        if ref.get("pcm_hash") != result["pcm_hash"]:
            raise ValueError("Alignment requires the exact audio used for the transcript")
        edges = block_edges(ref, len(pcm))
        model = Qwen3ForcedAligner.from_pretrained(str(args.weights), **settings)
        loaded = time.monotonic()
        if args.subtitles:
            sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "toolbox"))
            try:
                from qwen_timeline import captions

                result.update(captions(model, pcm, ref, edges, args.language))
            finally:
                sys.path.pop(0)
        else:
            times = []
            crossing = 0
            supported = model.get_supported_languages()
            evidence = []
            for index, block in enumerate(ref["blocks"]):
                if not block["text"]:
                    continue
                language = args.language or block["language"]
                if not language or (supported and language.lower() not in supported):
                    raise ValueError(f"Unsupported alignment language in block {index + 1}: {language}")
                offset = edges[index] / 16000
                audio = pcm[edges[index] : edges[index + 1]]
                words = list(model.align(audio=(audio, 16000), text=block["text"], language=language)[0])
                crossing += sum(w.start_time < 0 or w.end_time > len(audio) / 16000 + 0.01 for w in words)
                times.extend((offset + float(w.start_time), offset + float(w.end_time)) for w in words)
                if args.diagnostic_words:
                    evidence.extend(
                        {
                            "block": index,
                            "word": w.text,
                            "start": offset + float(w.start_time),
                            "end": offset + float(w.end_time),
                        }
                        for w in words
                    )
                print(f"Alignment {index + 1}/{len(ref['blocks'])}", flush=True)
            if args.diagnostic_words:
                result["raw_words"] = evidence
            result["supported_languages"] = supported
            result.update(chunks=len(ref["blocks"]), crossing=crossing)
            # Diagnostic measurements only. Never expose these raw words as cues.
            result.update(
                words=len(times),
                nonpositive=sum(b <= a for a, b in times),
                overlap=sum(b > c for (_, b), (c, _) in itertools.pairwise(times)),
                outside=sum(a < 0 or b > len(pcm) / 16000 + 0.01 for a, b in times),
                longest_seconds=max((b - a for a, b in times), default=0),
            )
    result.update(
        load_seconds=loaded - start,
        seconds=time.monotonic() - loaded,
        peak_rss_mib=getattr(
            psutil.Process().memory_info(), "peak_wset", psutil.Process().memory_info().rss
        )
        / 2**20,
        peak_cuda_mib=torch.cuda.max_memory_allocated() / 2**20 if device == "cuda" else 0,
    )
    with args.worker.open("x", encoding="utf8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)


def run_worker(cmd, device, timeout):
    try:
        subprocess.run(cmd, check=True, timeout=timeout)
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 35 or device != "cuda":
            raise
        print("CUDA failed; retrying once in an isolated CPU process.", file=sys.stderr)
        subprocess.run([*cmd, "--device", "cpu"], check=True, timeout=timeout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path)
    parser.add_argument("weights", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--language")
    parser.add_argument(
        "--reference", type=Path, help="Previously exported JSON for the separate alignment trial"
    )
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--chunk-seconds", type=int, default=120)
    parser.add_argument("--vad", action="store_true", help="Choose block boundaries with local Silero VAD")
    parser.add_argument(
        "--diagnostic-words", action="store_true", help="Include raw alignment observations for evaluation"
    )
    parser.add_argument(
        "--subtitles", action="store_true", help="Export validated SRT from --reference using FFmpeg"
    )
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
    if not args.audio.is_file() or not args.weights.is_dir() or args.timeout <= 0:
        parser.error("Pass local audio, a local model folder and a positive timeout")
    if not 1 <= args.chunk_seconds <= 300:
        parser.error("Each independent chunk must be between 1 and 300 seconds")
    if args.subtitles and (not args.reference or args.diagnostic_words):
        parser.error("--subtitles requires --reference and cannot be combined with --diagnostic-words")
    if args.diagnostic_words and not args.reference:
        parser.error("--diagnostic-words requires an alignment reference")
    if args.vad and args.reference:
        parser.error("Alignment uses the original transcript boundaries")
    if args.worker:
        try:
            return worker(args)
        except RuntimeError as exc:
            if args.device == "cuda" and ("cuda" in str(exc).lower() or "cublas" in str(exc).lower()):
                raise SystemExit(35) from exc
            raise
    if os.path.lexists(args.output):
        parser.error("Choose a new output directory")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
        name = (
            "subtitles.json"
            if args.subtitles
            else "alignment.json"
            if args.reference
            else "transcript.json"
        )
        path = Path(tmp) / name
        cmd = [
            sys.executable,
            "-I",
            "-B",
            str(Path(__file__).resolve()),
            *sys.argv[1:],
            "--worker",
            str(path),
        ]
        run_worker(cmd, args.device, args.timeout)
        result = json.loads(path.read_text("utf8"))
        if not args.reference:
            (path.parent / "transcript.txt").write_text(result["text"], encoding="utf8")
        if args.subtitles:
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            try:
                from toolbox.helpers import build_srt, fmt_srt
                from toolbox.subtitles import editable_srt

                data = build_srt(result["segments"]).encode("utf8")
                restored = editable_srt(data, "utf-8")
                if len(restored) != len(result["segments"]) or any(
                    row["text"] != cue["text"]
                    or row["start"] != fmt_srt(cue["start"])
                    or row["end"] != fmt_srt(cue["end"])
                    for row, cue in zip(restored, result["segments"])
                ):
                    raise ValueError("SRT round trip failed")
                (path.parent / "subtitles.srt").write_bytes(data)
            finally:
                sys.path.pop(0)
        path.parent.rename(args.output)
        print(
            {
                k: v
                for k, v in result.items()
                if k not in ("text", "blocks", "pcm_hash", "raw_words", "sample_edges", "segments")
            }
        )


if __name__ == "__main__":
    main()
