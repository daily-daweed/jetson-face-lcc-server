#!/usr/bin/env python3
"""
Standalone launcher for jetson-face-lcc-server.
Allows running from any cloned directory name (e.g., `jetson-face-lcc-server/` or `lcc_server/`)
without breaking `lcc_server.app.*` package imports.
"""

import os
import sys
import types
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# Register `lcc_server` package alias pointing to this repository root if folder name differs
if "lcc_server" not in sys.modules:
    pkg = types.ModuleType("lcc_server")
    pkg.__path__ = [str(BASE_DIR)]
    pkg.__file__ = str(BASE_DIR / "__init__.py")
    sys.modules["lcc_server"] = pkg

if str(BASE_DIR.parent) not in sys.path:
    sys.path.insert(0, str(BASE_DIR.parent))
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import uvicorn  # noqa: E402


def main() -> None:
    host = os.getenv("LCC_WEB_HOST", "0.0.0.0")
    port = int(os.getenv("LCC_WEB_PORT", "8000"))
    uvicorn.run("lcc_server.app.main:app", host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
