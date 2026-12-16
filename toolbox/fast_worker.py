"""One offline inference per process. A CUDA runtime failure cannot kill Flask."""
import json
import os
import sys
from pathlib import Path


def main():
    runtime, model_dir, audio, language, device = sys.argv[1:]
    sys.path.insert(0, runtime)
    os.environ.update(HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", HF_HUB_DISABLE_PROGRESS_BARS="1")
    handles = []
    if device == "cuda" and os.name == "nt":
        paths = os.environ.get("TOOLBOX_CUDA_DIR", "").split(os.pathsep)
        if os.environ.get("CUDA_PATH"):
            paths.append(str(Path(os.environ["CUDA_PATH"]) / "bin"))
        # Only search explicitly configured or standard NVIDIA install directories.
        nvidia = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "NVIDIA"
        paths.extend(str(p) for p in sorted((nvidia / "CUDNN").glob("v9*/bin/12*"), reverse=True))
        paths.extend(str(p) for p in sorted((nvidia.parent / "NVIDIA GPU Computing Toolkit/CUDA").glob("v12*/bin"), reverse=True))
        for directory in reversed(paths):
            if directory and Path(directory).is_absolute() and Path(directory).is_dir():
                handles.append(os.add_dll_directory(directory))
                os.environ["PATH"] = directory + os.pathsep + os.environ.get("PATH", "")
    import ctranslate2
    from faster_whisper import WhisperModel

    if device == "check":
        print(ctranslate2.__version__)
        return
    precision = "float16" if device == "cuda" else "int8"
    if device == "cuda" and not ctranslate2.get_cuda_device_count():
        raise RuntimeError("CUDA unavailable")
    if precision not in ctranslate2.get_supported_compute_types(device):
        raise RuntimeError("Unsupported compute type")
    model = WhisperModel(model_dir, device=device, compute_type=precision, local_files_only=True,
                         cpu_threads=min(8, os.cpu_count() or 1))
    segments, info = model.transcribe(audio, language=language or None, beam_size=5, vad_filter=False)
    rows = []
    transcript = []
    for segment in segments:
        text = segment.text.strip()
        if not text:
            continue
        transcript.append(segment.text)
        start = max(0, round(segment.start, 2), rows[-1]["end"] if rows else 0)
        end = min(round(info.duration, 2), round(segment.end, 2))
        if end > start:
            rows.append(dict(start=start, end=end, text=text))
    print(json.dumps(dict(text="".join(transcript).strip(), segments=rows,
                          language=info.language, device=device, precision=precision,
                          engine="faster-whisper", model="base", sample_rate=16000), ensure_ascii=True))


if __name__ == "__main__":
    main()
