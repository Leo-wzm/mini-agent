"""Install the optional, revision-pinned BGE model. Requires only Python 3.10+."""

import argparse
import hashlib
import tempfile
import urllib.request
from pathlib import Path

REVISION = "75c43b069aac4d136ba6bc1122f995fedcfd2781"
MODEL = f"https://huggingface.co/Xenova/bge-small-zh-v1.5/resolve/{REVISION}/"
FILES = {
    "onnx/model_quantized.onnx": "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc",
    "tokenizer.json": "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
}


def install(directory, verify_only=False):
    directory.mkdir(exist_ok=True, parents=True)
    for remote, expected in FILES.items():
        path = directory / Path(remote).name
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == expected:
            print("Verified", path.name, path.stat().st_size, "bytes")
            continue
        if verify_only:
            raise SystemExit(f"Model missing or checksum mismatch: {path.name}")
        print("Downloading", path.name, flush=True)
        with tempfile.TemporaryDirectory(dir=directory) as scratch:
            pending = Path(scratch) / path.name
            req = urllib.request.Request(MODEL + remote, headers={"User-Agent": "MiniAgent/1.0"})
            with urllib.request.urlopen(req, timeout=90) as response, pending.open("wb") as out:
                while block := response.read(1024 * 256):
                    out.write(block)
                    if out.tell() > 32 * 1024 * 1024:
                        raise SystemExit("Unexpected file length")
            if hashlib.sha256(pending.read_bytes()).hexdigest() != expected:
                raise SystemExit(f"Checksum mismatch, not installing {path.name}")
            pending.replace(path)
            print("Verified", path.name, path.stat().st_size, "bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="only verify existing files")
    parser.add_argument(
        "--directory", type=Path, default=Path(__file__).resolve().parents[1] / "models"
    )
    args = parser.parse_args()
    install(args.directory, args.check)
