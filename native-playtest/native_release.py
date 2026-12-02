"""Locate and check the public release used by the native Spring Line tutorial."""

import hashlib
import os
from pathlib import Path


WORKSPACE = Path(__file__).resolve().parent.parent
SOURCE_REVISION = "1ae377c5211a851502989e9fca9ca7b72c60f02a"
SOURCE_FILES = {
    "veriworld/infra/interactive/engine.py": "6adcb033f61e80415d6f3076c1c479b53a28abe05d833bcc56ff9293c87eac10",
    "veriworld/common/runtime_args.py": "3536a4d4484fa8a97c6cf8271c2cbcaa28d2546725e107488fc63bce52ec196a",
    "veriworld/common/ws.py": "6acb33f68d69403326f62f2e34d8e8e95a609376bdce0baec871080b307799c0",
    "veriworld/common/screenshot.py": "30334337f0b4a2f8af10584634cf35036f9f7581cd47ef3458c984fa39239f0c",
    "veriworld/common/vlm.py": "5cb4516a0d8eda74626a44ac122cf71558c95dbe17cdfb646fff946a22a2cb9a",
}


def default_source():
    if os.environ.get("VERIWORLD_SOURCE"):
        return Path(os.environ["VERIWORLD_SOURCE"])
    if (WORKSPACE / "veriworld/infra/interactive/engine.py").is_file():
        return WORKSPACE
    return WORKSPACE / "VeriWorld"


def default_binary():
    if os.environ.get("VERIWORLD_BINARY"):
        return Path(os.environ["VERIWORLD_BINARY"])
    runtime = WORKSPACE / "runtime"
    matches = list(runtime.rglob("demo1-Win64-Shipping.exe")) if runtime.is_dir() else []
    return matches[0] if len(matches) == 1 else None


def validate_source(source):
    for name, expected in SOURCE_FILES.items():
        path = source / name
        if not path.is_file():
            raise ValueError(f"Missing release file {name}. Set VERIWORLD_SOURCE or pass --source. See README.md.")
        data = path.read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"{name} differs from release source {SOURCE_REVISION}. See README.md.")
