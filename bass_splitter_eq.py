"""Simple 5 band equalizer for BassSplitter, done by Equalizer APO.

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

# label, filter type, frequency, Q
# The shelves are moved inwards, so that they do most of their work at the label
BANDS = (
    ("100", "LSC", 150, 0.7),
    ("250", "PK", 300, 1.0),
    ("1k", "PK", 1000, 1.0),
    ("3.5k", "PK", 3500, 1.0),
    ("10k", "HSC", 7000, 0.7),
)
MAX_GAIN = 12

CUSTOM = "Custom"     # the own setting, kept while a preset is used
PRESETS = {
    "Speech": [-6, -2, 1, 4, 1],
    "Music": [2, 0, -1, 1, 2],
    "Film": [3, 0, 0, 3, 1],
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


def response_db(gains, rate=48000):
    """Frequency response of all bands together (formulas: RBJ cookbook)."""
    freqs = np.geomspace(20, 20000, 400)
    z = np.exp(-2j * np.pi * freqs / rate)
    total = np.zeros(len(freqs))
    for gain, (_label, kind, freq, q) in zip(gains, BANDS):
        a = 10.0 ** (gain / 40.0)
        w = 2 * np.pi * freq / rate
        cos, alpha = np.cos(w), np.sin(w) / (2 * q)
        if kind == "PK":
            top = (1 + alpha * a, -2 * cos, 1 - alpha * a)
            bottom = (1 + alpha / a, -2 * cos, 1 - alpha / a)
        else:
            s = 1 if kind == "LSC" else -1
            root = 2 * np.sqrt(a) * alpha
            top = (a * ((a + 1) - s * (a - 1) * cos + root),
                   s * 2 * a * ((a - 1) - s * (a + 1) * cos),
                   a * ((a + 1) - s * (a - 1) * cos - root))
            bottom = ((a + 1) + s * (a - 1) * cos + root,
                      -s * 2 * ((a - 1) + s * (a + 1) * cos),
                      (a + 1) + s * (a - 1) * cos - root)
        h = (top[0] + top[1] * z + top[2] * z * z) / (
            bottom[0] + bottom[1] * z + bottom[2] * z * z)
        total += 20 * np.log10(np.abs(h))
    return freqs, total


def device_pattern(device_id, name):
    """What Equalizer APO compares with: the GUID, or the words of the name."""
    patterns = [device_id.split(".")[-1]]
    match = re.match(r"(.*) \((.*)\)$", name)
    words = " ".join(match.groups()) if match else name
    if ";" not in words:
        patterns.append(words)
    return "; ".join(patterns)


def file_text(on, gains, device_id, name):
    lines = ["# Written by BassSplitter, changes made here get lost"]
    if on and device_id and any(gains):
        # Turn everything down by the highest boost, so that nothing clips
        loudest = max(0.0, response_db(gains)[1].max())
        lines.append("Device: " + device_pattern(device_id, name))
        lines.append("Preamp: %.1f dB" % (0.0 - np.ceil(loudest * 10) / 10))
        for gain, (_label, kind, freq, q) in zip(gains, BANDS):
            if gain:
                lines.append("Filter: ON %s Fc %d Hz Gain %.1f dB Q %.2f"
                             % (kind, freq, gain, q))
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


def apply(folder, on, gains, device_id, name):
    """Write the settings. Raises OSError if the folder is write protected."""
    data = file_text(on, gains, device_id, name).encode("utf-8")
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
