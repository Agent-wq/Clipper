# ───────────────────── platform helpers ─────────────────────
import ctypes, glob, importlib, importlib.util, os, shlex, shutil, subprocess, sys, sysconfig, unicodedata
from pathlib import Path

VERSION = "2.3.0"
WIN = os.name == "nt"
NOWIN = subprocess.CREATE_NO_WINDOW if WIN else 0  # keeps black console windows from flashing up on Windows