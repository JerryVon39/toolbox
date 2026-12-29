"""Opt-in Windows CUDA 12.8 check using a bounded GPU pool in one QA worker only."""
import argparse
import ctypes as ct
import importlib.util
import os
from pathlib import Path
import runpy
import sys
import tempfile
from unittest.mock import patch


class PoolProps(ct.Structure):
    # CUDA 12.8 driver_types.h cudaMemPoolProps, including cudaMemLocation.
    _fields_ = [("alloc_type", ct.c_int), ("handle_types", ct.c_int),
                ("location_type", ct.c_int), ("device", ct.c_int),
                ("security", ct.c_void_p), ("max_size", ct.c_size_t),
                ("usage", ct.c_ushort), ("reserved", ct.c_ubyte * 54)]


def limited_worker():
    worker = Path(sys.executable).resolve().parents[1] / "toolbox/fast_worker.py"
    if len(sys.argv) != 10 or sys.argv[-3] != "cuda" or Path(sys.argv[2]).resolve() != worker:
        raise ValueError("Unexpected worker command")
    directory = Path(os.environ["TOOLBOX_CUDA_DIR"])
    if not directory.is_absolute() or ct.sizeof(PoolProps) != 88:
        raise RuntimeError("Requires an absolute CUDA 12.8 DLL path and Windows x64")
    runtime = ct.WinDLL(str(directory / "cudart64_12.dll"))

    def check(call, *args):
        code = call(*args)
        if code:
            raise RuntimeError(f"{call.__name__} failed ({code})")

    version = ct.c_int()
    check(runtime.cudaRuntimeGetVersion, ct.byref(version))
    if version.value != 12080:
        raise RuntimeError(f"Expected CUDA 12.8, got {version.value}")
    check(runtime.cudaSetDevice, 0)
    pool = ct.c_void_p()
    props = PoolProps(alloc_type=1, location_type=1, device=0, max_size=8 * 1024**2)
    check(runtime.cudaMemPoolCreate, ct.byref(pool), ct.byref(props))

    def activate():
        check(runtime.cudaDeviceSetMemPool, 0, pool)
        current = ct.c_void_p()
        check(runtime.cudaDeviceGetMemPool, ct.byref(current), 0)
        if current.value != pool.value:
            raise RuntimeError("Custom CUDA pool not selected")
        print("QA pool active (8 MiB)", file=sys.stderr, flush=True)

    os.environ["CT2_CUDA_ALLOCATOR"] = "cuda_malloc_async"
    during = sys.argv[1] == "--inference-worker"
    sys.argv = sys.argv[2:]
    if not during:
        activate()
        return runpy.run_path(str(worker), run_name="__main__")

    spec = importlib.util.spec_from_file_location("fast_worker", worker)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    transcribe = module.transcribe

    def limited_transcribe(*args):
        print("QA model loaded", file=sys.stderr, flush=True)
        activate()
        return transcribe(*args)

    module.transcribe = limited_transcribe
    module.main()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("stage", "assets", "wheels", "audio"):
        parser.add_argument(name, type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("--retry-gpu", action="store_true", help="Run a separate uncapped GPU job afterwards")
    parser.add_argument("--during-inference", action="store_true", help="Apply the limit after model loading")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Assertions must be enabled for this test")
    if not sys.flags.isolated or not Path(sys.executable).samefile(args.stage / "runtime/python.exe"):
        parser.error("Use the staged Core runtime with -I -B")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from fast_check import install
    with tempfile.TemporaryDirectory(prefix="pool-qa-", ignore_cleanup_errors=True) as temp:
        _, post, _ = install(args.stage, args.assets, Path(temp), args.wheels)
        from toolbox import fast_speech as fast, storage
        original = fast.run
        attempts = []

        def observed(cmd, **kwargs):
            device = cmd[-3]
            if device == "cuda":
                entry = "--inference-worker" if args.during_inference else "--limited-worker"
                cmd = [*cmd[:3], str(Path(__file__).resolve()), entry, *cmd[3:]]
            proc = original(cmd, **kwargs)
            attempts.append((device, proc.returncode, proc.stderr))
            return proc

        stages = []
        with patch.object(fast, "run", observed):
            result = fast.transcribe(args.audio, "en", "cuda", stages.append)
        assert [a[0] for a in attempts] == ["cuda", "cpu"], attempts
        _, status, log = attempts[0]
        print(log.strip().splitlines()[-1] if log.strip() else "No GPU diagnostics")
        assert status and "QA pool active" in log and "out of memory" in log.lower(), log
        evidence = "QA model loaded" if args.during_inference else "ctranslate2.models.Whisper"
        assert evidence in log and attempts[1][1] == 0, log
        assert stages.count("cpu_fallback") == 1
        assert result["fallback"] and result["device"] == "cpu" and result["precision"] == "int8"
        assert result["text"] and result["segments"]
        phase = "inference" if args.during_inference else "load"
        print("PASS real CTranslate2 CUDA allocation failure and CPU retry", phase, len(result["segments"]))
        if args.retry_gpu:
            result = fast.transcribe(args.audio, "en", "cuda", stages.append)
            assert not result["fallback"] and result["device"] == "cuda" and result["segments"]
            print("PASS subsequent CUDA worker", len(result["segments"]))
        for key in (fast.MODEL, fast.RUNTIME):
            post("/api/models/remove", name=key)
        storage._close_work_dirs()


if __name__ == "__main__":
    if sys.argv[1:2] in (["--limited-worker"], ["--inference-worker"]):
        limited_worker()
    else:
        main()
