"""Run while the image is built: put the model and the runbooks into it."""

import hashlib
import shutil
import sys
from pathlib import Path

from huggingface_hub import snapshot_download

REPOSITORY = "Qdrant/bge-small-en-v1.5-onnx-Q"  # what fastembed uses for the model
REVISION = "aa8f8b060edb00e03bfdd08813a2949946c8ba55"
SHA256 = {  # public checksums
    "51f1bd0addd6e859e42c2c8021a5e5461385bb676a649f4b269aa445449f2431": "model_optimized.onnx",
    "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66": "tokenizer.json",
}


def download(directory: Path) -> None:
    """Download the pinned files and check them."""
    snapshot_download(
        REPOSITORY, revision=REVISION, local_dir=directory, allow_patterns=["*.json", "*.onnx"]
    )
    for expected, name in SHA256.items():
        if hashlib.sha256((directory / name).read_bytes()).hexdigest() != expected:
            raise SystemExit(f"{name} is not the pinned file")


if __name__ == "__main__":
    target = Path(sys.argv[1])
    download(target / "model")
    shutil.copytree("docs/runbooks", target / "runbooks", dirs_exist_ok=True)
