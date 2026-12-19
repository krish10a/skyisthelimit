from __future__ import annotations

import argparse
import os
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path

MODELS_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "WinSkydive" / "models"

SILERO_VAD_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"

PRESETS = {
    "moonshine_tiny": {
        "dir_name": "sherpa-onnx-moonshine-tiny-en-int8",
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-moonshine-tiny-en-int8.tar.bz2",
        "required_files": [
            "preprocess.onnx",
            "encode.int8.onnx",
            "uncached_decode.int8.onnx",
            "cached_decode.int8.onnx",
            "tokens.txt",
        ],
    },
    "parakeet": {
        "dir_name": "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8",
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.tar.bz2",
        "required_files": ["encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"],
    },
}


def download_file(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    print(f"Downloading {url}\n  -> {dest}")

    def _progress(block_num: int, block_size: int, total_size: int) -> None:
        if total_size > 0:
            done = min(total_size, block_num * block_size)
            pct = done * 100.0 / total_size
            if block_num % 200 == 0 or done >= total_size:
                print(f"  {pct:5.1f}% ({done // (1024 * 1024)}/{total_size // (1024 * 1024)} MB)", end="\r", flush=True)

    urllib.request.urlretrieve(url, tmp, reporthook=_progress)
    print()
    shutil.move(str(tmp), str(dest))


def ensure_silero_vad() -> Path:
    vad_path = MODELS_DIR / "silero_vad.onnx"
    if vad_path.exists() and vad_path.stat().st_size > 100_000:
        print(f"OK Silero VAD already present: {vad_path} ({vad_path.stat().st_size // 1024} KB)")
        return vad_path
    download_file(SILERO_VAD_URL, vad_path)
    if not vad_path.exists() or vad_path.stat().st_size < 100_000:
        raise RuntimeError(f"Silero VAD download looks invalid: {vad_path}")
    print(f"OK Silero VAD ready: {vad_path}")
    return vad_path


def ensure_asr_preset(preset_key: str) -> Path:
    info = PRESETS[preset_key]
    model_dir = MODELS_DIR / info["dir_name"]
    if all((model_dir / f).exists() and (model_dir / f).stat().st_size > 0 for f in info["required_files"]):
        print(f"OK ASR model already present: {model_dir}")
        return model_dir

    archive_path = MODELS_DIR / f"{info['dir_name']}.tar.bz2"
    if not archive_path.exists():
        download_file(info["url"], archive_path)

    print(f"Extracting {archive_path} ...")
    with tarfile.open(archive_path, "r:bz2") as tf:
        tf.extractall(path=MODELS_DIR)

    archive_path.unlink(missing_ok=True)

    missing = [f for f in info["required_files"] if not (model_dir / f).exists() or (model_dir / f).stat().st_size == 0]
    if missing:
        raise RuntimeError(f"Missing files after extraction in {model_dir}: {missing}")
    print(f"OK ASR model ready: {model_dir}")
    return model_dir


def main() -> int:
    parser = argparse.ArgumentParser(description="Download WinSkydive CPU voice models")
    parser.add_argument(
        "--preset",
        choices=list(PRESETS.keys()),
        default="moonshine_tiny",
        help="ASR model preset (default: moonshine_tiny)",
    )
    args = parser.parse_args()

    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Models directory: {MODELS_DIR}")
    ensure_silero_vad()
    ensure_asr_preset(args.preset)
    print("Voice models verified successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
