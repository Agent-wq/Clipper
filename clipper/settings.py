# ───────────────────────────── settings schema ─────────────────────────────
# One line per setting. The UI, saving, presets and the pipeline all read from this.
# (key, label, kind, default, options, hint, advanced)
import math, os, re
from pathlib import Path
from clipper.sysutil import WIN, DEFAULT_FONT
from clipper.edit import CAP_PRESETS   # no import cycle (edit.py imports only sysutil)

PRESETS = CAP_PRESETS