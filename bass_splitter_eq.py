"""Simple 12 band equalizer for BassSplitter, done by Equalizer APO.

BassSplitter only listens to HIGH and cannot change its sound. Equalizer APO
can: it runs inside the Windows audio service and reads its settings from text
files. This module writes such a file and adds one Include line to config.txt.
"""

import re
import shutil
import sys
import time
from pathlib import Path

import numpy as np

# label, frequency
BANDS = (
    ("31", 31), ("63", 63), ("90", 90), ("125", 125), ("250", 250), ("500", 500),
    ("800", 800), ("1k", 1000), ("2k", 2000), ("4k", 4000), ("8k", 8000),
    ("16k", 16000),
)
MAX_GAIN = 12
MAX_WIDTH = 200      # percent, 100 = unchanged, 0 = mono

CUSTOM = "Custom"     # the own setting, kept while a preset is used
PRESETS = {
    "Flat": [0] * len(BANDS),
    "Speech": [-12, -12, -8, -5, -3, -1, -2, 1, 4, 4, 0, -2],
    "Music": [2, 2, 2, 1, 0, -1, -1, -1, 0, 1, 2, 2],
    "Film": [3, 3, 3, 2, 0, 0, 0, 0, 2, 3, 1, 1],
}

FILE_NAME = "bass_splitter.txt"
INCLUDE = b"Include: bass_splitter.txt"


def apo_folder():
    """Config folder of Equalizer APO, or None if it is not installed."""
    if sys.platform != "win32":
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\EqualizerAPO", 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            folder = Path(winreg.QueryValueEx(key, "ConfigPath")[0])
    except OSError:
        return None
    return folder if folder.is_dir() else None


def valid_gains(value):
    return (isinstance(value, list) and len(value) == len(BANDS)
            and all(type(v) in (int, float) and abs(v) <= MAX_GAIN for v in value))


def convert_v11(gains):
    """BassSplitter 1.1 had 5 bands: read the new ones from the old curve."""
    old = np.log([100, 250, 1000, 3500, 10000])
    new = np.log([freq for _label, freq in BANDS])
    return [int(round(g)) for g in np.interp(new, old, gains)]


def device_pattern(device_id, name):
    """What Equalizer APO compares with: the GUID, or the words of the name."""
    patterns = [device_id.split(".")[-1]]
    match = re.match(r"(.*) \((.*)\)$", name)
    words = " ".join(match.groups()) if match else name
    if ";" not in words:
        patterns.append(words)
    return "; ".join(patterns)


def width_lines(percent):
    """Stereo width: the middle (L+R) stays, the sides (L-R) get the factor.

    The second line runs after the first one and only finds the new L, so its
    factors are chosen to undo that.
    """
    width = percent / 100.0
    own, other = (1 + width) / 2, (1 - width) / 2
    return ["Copy: L=%.5f*L+%.5f*R" % (own, other),
            "Copy: R=%.5f*R+%.5f*L" % (own - other * other / own, other / own)]


def file_text(on, gains, width, device_id, name):
    lines = ["# Written by BassSplitter, changes made here get lost"]
    if on and device_id and (any(gains) or width != 100):
        lines.append("Device: " + device_pattern(device_id, name))
        if any(gains):
            lines.append("GraphicEQ: " + "; ".join(
                "%d %.1f" % (freq, gain)
                for gain, (_label, freq) in zip(gains, BANDS)))
        if width != 100:
            lines += width_lines(width)
        lines.append("Device: all")
    return "\r\n".join(lines) + "\r\n"


def write(path, data):
    """Equalizer APO may be reading the file right now, so try a few times."""
    for attempt in range(5):
        try:
            path.write_bytes(data)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.05)


def apply(folder, on, gains, width, device_id, name):
    """Write the settings. Raises OSError if the folder is write protected."""
    data = file_text(on, gains, width, device_id, name).encode("utf-8")
    path = folder / FILE_NAME
    if not on and not path.exists():
        return  # equalizer never used: leave Equalizer APO alone
    if not path.exists() or path.read_bytes() != data:
        write(path, data)

    config = folder / "config.txt"
    old = config.read_bytes() if config.exists() else b""
    if INCLUDE.lower() not in [line.strip().lower() for line in old.splitlines()]:
        backup = folder / "config.txt.before_bass_splitter"
        if old and not backup.exists():
            shutil.copyfile(config, backup)
        if old and not old.endswith(b"\n"):
            old += b"\r\n"
        write(config, old + INCLUDE + b"\r\n")
