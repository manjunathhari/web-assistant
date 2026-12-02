"""Download the Kokoro v1.0 files and check them against the SHA-256 values JARVIS pins
(crates/jarvis-helper/src/install.rs in manjunathhari/jarvisdesktop). Run once, at image build:

    python -m aria_voice.fetch_models /models

A file that does not match is deleted and the build fails, so a changed or tampered download
never reaches the server.
"""

import hashlib
import sys
import urllib.request
from pathlib import Path

BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
FILES = {
    "kokoro-v1.0.onnx": "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5",
    "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, want in FILES.items():
        dest = folder / name
        if not dest.is_file() or sha256(dest) != want:
            print(f"downloading {name}", flush=True)
            urllib.request.urlretrieve(BASE + name, dest)  # noqa: S310 (fixed https URL)
        got = sha256(dest)
        if got != want:
            dest.unlink()
            raise SystemExit(f"{name}: SHA-256 {got} does not match the pinned {want}")
        print(f"{name}: ok", flush=True)


if __name__ == "__main__":
    fetch(Path(sys.argv[1] if len(sys.argv) > 1 else "/models"))
