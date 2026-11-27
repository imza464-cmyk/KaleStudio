#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Portable single-file Windows executable builder for KaleStudio."""

import hashlib
import os
import subprocess
import sys
import time

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PKG_DIR = os.path.join(ROOT_DIR, "kalestudio")
DIST_DIR = os.path.join(ROOT_DIR, "dist")
BUILD_DIR = os.path.join(ROOT_DIR, "build", "pyinstaller")
MAIN_SCRIPT = os.path.join(PKG_DIR, "main.py")
EXE_NAME = "KaleStudio.exe" if sys.platform == "win32" else "KaleStudio"


def build_exe() -> str:
    t0 = time.time()
    os.makedirs(DIST_DIR, exist_ok=True)
    os.makedirs(BUILD_DIR, exist_ok=True)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onefile",
        "--windowed",
        "--paths",
        PKG_DIR,
        "--collect-all",
        "windows_capture",
        "--name",
        "KaleStudio",
        "--distpath",
        DIST_DIR,
        "--workpath",
        BUILD_DIR,
        "--specpath",
        BUILD_DIR,
        MAIN_SCRIPT,
    ]
    print("[*] Building standalone KaleStudio executable...", flush=True)
    res = subprocess.run(cmd, cwd=ROOT_DIR, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        print(res.stdout[-2000:] + res.stderr[-2000:])
        raise RuntimeError(f"PyInstaller failed with exit code {res.returncode}")

    final_exe = os.path.join(DIST_DIR, EXE_NAME)
    if not os.path.isfile(final_exe):
        raise RuntimeError(f"Expected output binary not found: {final_exe}")

    h = hashlib.sha256()
    with open(final_exe, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)

    sz_mb = os.path.getsize(final_exe) / (1024 * 1024)
    print(f"[+] Built: {final_exe} ({sz_mb:.2f} MB) in {time.time() - t0:.1f}s")
    print(f"[+] SHA-256: {h.hexdigest()}")
    return final_exe


if __name__ == "__main__":
    build_exe()
