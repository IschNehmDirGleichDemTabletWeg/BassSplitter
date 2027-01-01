#!/usr/bin/env python3
"""BassSplitter - send only the bass of one output device to a second one.

Listens to SOURCE via loopback (the source keeps playing as usual),
mixes it to mono, applies a low-pass and plays the result on TARGET.
Runs on Windows (WASAPI) and Linux (PulseAudio / PipeWire).

Usage:
  python bass_splitter.py --list   show all output devices
  python bass_splitter.py --tone   play a quiet 60 Hz tone on TARGET only
  python bass_splitter.py          start (stop with Ctrl+C)
  python bass_splitter_gui.py      the same with a window
"""

import argparse
import copy
import json
import sys
import threading
import time
import warnings
from pathlib import Path

import numpy as np
from scipy.signal import butter, sosfilt

import bass_splitter_eq as eq

DEFAULTS = {
    "source": "",
    "target": "",
    "cutoff_hz": 160,
    "gain_db": -12.0,
    "delay_ms": 0,
    "invert_phase": False,
    "samplerate": 48000,
    "blocksize": 480,
    "buffer_ms": 30,
    "reconnect_seconds": 3,
    "start_minimized": False,
    "close_to_tray": False,
    "autostart_devices": False,
    "start_delay_30s": False,
    "eq_on": False,
    "eq_preset": "Flat",
    "eq_gains": [0] * len(eq.BANDS),
    "eq_presets": {},
    "stereo_width": 100,
}

SILENCE = 1e-6        # about -120 dB
IDLE_AFTER_SECONDS = 0.1
MAX_DELAY_MS = 2000
RAMP_SECONDS = 2.0    # soft start, so that running music does not bang in
RAMP_FROM_DB = -30.0
LIMIT = 0.98          # highest output, 1.0 is full scale
LIMIT_RELEASE = 0.3   # seconds until the limiter lets go again


class ConfigError(Exception):
    """Wrong settings: retrying will not help."""


class DeviceMissing(Exception):
    """Device not there right now: retrying may help."""


class BassProcessor:
    """Stereo in, mono bass out. Keeps its state between blocks.

    cutoff_hz, gain_db, delay_ms and invert_phase are read from cfg for every
    block, so they can be changed while running. Changes are faded over one
    block to avoid clicks.
    """

    def __init__(self, cfg):
        self.cfg = cfg
        self.rate = cfg["samplerate"]
        self.cutoff = cfg["cutoff_hz"]
        self.sos = self._design(self.cutoff)
        self.state = np.zeros((self.sos.shape[0], 2))
        self.ramp_len = int(self.rate * RAMP_SECONDS)
        self.ramp_pos = 0
        self.gain = 0.0
        self.delay = self._wanted_delay()
        self.history = np.zeros(int(MAX_DELAY_MS * self.rate / 1000)
                                + cfg["blocksize"])
        self.limiter = Limiter(self.rate)
        self.pos = 0
        self.quiet_samples = len(self.history)

    def _design(self, cutoff):
        # Two cascaded 2nd order Butterworth = Linkwitz-Riley, 24 dB/octave
        stage = butter(2, cutoff, "lowpass", fs=self.rate, output="sos")
        return np.vstack([stage, stage])

    def _wanted_gain(self):
        level = self.cfg["gain_db"]
        if self.ramp_pos < self.ramp_len:
            begin = min(RAMP_FROM_DB, level)
            level = begin + (level - begin) * self.ramp_pos / self.ramp_len
        gain = 10.0 ** (level / 20.0)
        return -gain if self.cfg["invert_phase"] else gain

    def _wanted_delay(self):
        return int(round(self.cfg["delay_ms"] * self.rate / 1000.0))

    def _read_history(self, count, delay):
        start = self.pos - delay
        return self.history[np.arange(start, start + count) % len(self.history)]

    def process(self, block):
        mono = np.asarray(block, dtype=np.float64).mean(axis=1)
        count = len(mono)
        ramp = np.arange(1, count + 1) / count

        out, new_state = sosfilt(self.sos, mono, zi=self.state)
        cutoff = self.cfg["cutoff_hz"]
        if cutoff != self.cutoff:
            self.cutoff = cutoff
            self.sos = self._design(cutoff)
            changed, new_state = sosfilt(self.sos, mono, zi=self.state)
            out = out * (1.0 - ramp) + changed * ramp
        self.state = new_state

        gain = self._wanted_gain()
        out = out * (self.gain + (gain - self.gain) * ramp)
        self.gain = gain
        self.ramp_pos += count

        if np.abs(out).max() < SILENCE:
            self.quiet_samples += count
        else:
            self.quiet_samples = 0

        size = len(self.history)
        self.history[np.arange(self.pos, self.pos + count) % size] = out
        delay = self._wanted_delay()
        out = self._read_history(count, delay)
        if delay != self.delay:
            out = self._read_history(count, self.delay) * (1.0 - ramp) + out * ramp
            self.delay = delay
        self.pos = (self.pos + count) % size

        out = self.limiter.process(out)
        return np.column_stack([out, out]).astype(np.float32)

    def is_silent(self):
        """True if nothing is audible now and nothing waits in the delay."""
        return self.quiet_samples > self.delay + IDLE_AFTER_SECONDS * self.rate


class Limiter:
    """Turns loud passages down instead of cutting off their peaks.

    The envelope jumps up with every peak and then falls slowly, so the
    following waves keep their shape. Quieter sound passes unchanged.
    """

    def __init__(self, rate):
        self.fall = np.exp(-1.0 / (LIMIT_RELEASE * rate))
        self.envelope = 0.0

    def process(self, samples):
        # envelope[n] = max(level[n], envelope[n-1] * fall), without a loop
        falling = self.fall ** np.arange(1, len(samples) + 1)
        highest = np.maximum.accumulate(np.abs(samples) / falling)
        envelope = np.maximum(highest, self.envelope) * falling
        self.envelope = envelope[-1]
        return samples * (LIMIT / np.maximum(envelope, LIMIT))


class LatencyKeeper:
    """Keeps LOW in step with HIGH by watching the output buffer.

    After a hiccup the buffer stays fuller than before, which is a lasting
    offset. The keeper then plays up to 5 % faster (or slower) for a moment
    until the wanted fill level is reached again.
    """

    WINDOW = 25  # blocks per measurement

    def __init__(self, target, size):
        self.target = target  # None: take the first measurement
        self.tolerance = size // 2
        self.max_step = max(1, size // 20)
        self.pending = 0
        self.last = np.zeros((1, 2), dtype=np.float32)
        self.restart()

    def restart(self):
        self.count = 0
        self.lowest = None

    def fit(self, out, fill):
        """Return the block, a little shorter or longer if necessary."""
        if self.pending == 0:
            self.lowest = fill if self.lowest is None else min(self.lowest, fill)
            self.count += 1
            if self.count >= self.WINDOW:
                if self.target is None:
                    self.target = self.lowest
                error = self.lowest - self.target
                if abs(error) > self.tolerance:
                    self.pending = error
                self.restart()
        joined = np.concatenate([self.last, out])
        self.last = out[-1:]
        if self.pending == 0:
            return out
        step = max(-self.max_step, min(self.max_step, self.pending))
        self.pending -= step
        places = np.linspace(0, len(out), len(out) - step + 1)[1:]
        left = np.interp(places, np.arange(len(joined)), joined[:, 0])
        return np.column_stack([left, left]).astype(np.float32)


def frames_queued(player, capacity):
    """Frames written to the output but not played yet."""
    if sys.platform == "win32":
        return player.currentpadding
    from soundcard import pulseaudio
    free = pulseaudio._pulse._pa_stream_writable_size(player.stream) // 8
    return max(0, capacity - free)


def skip_backlog(recorder, size):
    """Throw away what was recorded while the devices were being opened."""
    for _ in range(200):
        begin = time.perf_counter()
        recorder.record(numframes=size)
        if time.perf_counter() - begin > 0.002:
            return  # had to wait for new audio: up to date


def windows_play(self, data):
    """Replacement for play() of soundcard 0.4.6 on Windows.

    The original always hands the whole free buffer to WASAPI, even if the
    data is shorter. The rest is then random memory, audible as crackle.
    """
    from soundcard import mediafoundation as mf
    data = np.ascontiguousarray(data, dtype=np.float32)
    while len(data):
        count = min(self._render_available_frames(), len(data))
        if count == 0:
            time.sleep(0.001)
            continue
        raw = data[:count].tobytes()
        buffer = self._render_buffer(count)
        mf._ffi.memmove(buffer[0], raw, len(raw))
        self._render_release(count)
        data = data[count:]


def load_backend():
    import soundcard as sc
    if sys.platform == "win32":
        from soundcard import mediafoundation as mf
        mf._Player.play = windows_play
    # Short gaps are normal in loopback mode, do not flood the console
    warnings.filterwarnings("ignore", message="data discontinuity")
    return sc


def load_config(path):
    cfg = copy.deepcopy(DEFAULTS)
    try:
        # utf-8-sig also accepts files saved with a BOM by Windows editors
        user = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise ConfigError("Config file not found: %s" % path)
    except json.JSONDecodeError as err:
        raise ConfigError("Config file is not valid JSON: %s" % err)

    if not isinstance(user, dict):
        raise ConfigError("Config file must contain one { ... } block")
    unknown = sorted(set(user) - set(DEFAULTS))
    if unknown:
        raise ConfigError("Unknown setting(s): %s" % ", ".join(unknown))
    cfg.update(user)
    old = cfg["eq_gains"]
    if isinstance(old, list) and len(old) == 5 and all(
            type(v) in (int, float) for v in old):
        cfg["eq_gains"] = eq.convert_v11(old)

    for key, default in DEFAULTS.items():
        value = cfg[key]
        if key == "eq_gains":
            valid = eq.valid_gains(value)
        elif key == "eq_presets":
            valid = isinstance(value, dict) and all(
                name.strip() and eq.valid_gains(v) for name, v in value.items())
        elif isinstance(default, (bool, str)):
            valid = isinstance(value, type(default))
        else:
            valid = isinstance(value, (int, float)) and not isinstance(value, bool)
        if not valid:
            raise ConfigError("%s has a wrong value: %r" % (key, value))
    for key in ("samplerate", "blocksize"):
        if not isinstance(cfg[key], int) or cfg[key] <= 0:
            raise ConfigError("%s must be a positive whole number" % key)
    if not 20 <= cfg["cutoff_hz"] <= 1000:
        raise ConfigError("cutoff_hz must be between 20 and 1000")
    if not -60 <= cfg["gain_db"] <= 12:
        raise ConfigError("gain_db must be between -60 and 12")
    if not 0 <= cfg["delay_ms"] <= MAX_DELAY_MS:
        raise ConfigError("delay_ms must be between 0 and %d" % MAX_DELAY_MS)
    if not 5 <= cfg["buffer_ms"] <= 500:
        raise ConfigError("buffer_ms must be between 5 and 500")
    if not 0 <= cfg["stereo_width"] <= eq.MAX_WIDTH:
        raise ConfigError("stereo_width must be between 0 and %d" % eq.MAX_WIDTH)
    if cfg["reconnect_seconds"] <= 0:
        raise ConfigError("reconnect_seconds must be greater than 0")
    return cfg


def find_speaker(sc, wanted, role):
    """Find one output device by exact id or by part of its name."""
    if not wanted:
        raise ConfigError("'%s' is empty in the config. Run --list first." % role)
    speakers = sc.all_speakers()
    hits = [s for s in speakers if s.id == wanted]
    if not hits:
        hits = [s for s in speakers if wanted.lower() in s.name.lower()]
    if not hits:
        raise DeviceMissing("%s device not found: %s" % (role, wanted))
    if len(hits) > 1:
        names = "; ".join("%s [%s]" % (s.name, s.id) for s in hits)
        raise ConfigError("'%s' matches several devices, use the id: %s"
                          % (wanted, names))
    return hits[0]


def find_loopback(sc, speaker):
    """Windows reuses the speaker id, Linux appends '.monitor'."""
    ids = (speaker.id, "%s.monitor" % speaker.id)
    for mic in sc.all_microphones(include_loopback=True):
        if mic.isloopback and mic.id in ids:
            return mic
    raise DeviceMissing("No loopback found for: %s" % speaker.name)


def check_still_there(sc, *speakers):
    """Linux does not report a lost output by itself, Windows does."""
    present = {s.id for s in sc.all_speakers()}
    for spk in speakers:
        if spk.id not in present:
            raise DeviceMissing("device is gone: %s" % spk.id)


def list_devices(sc):
    default_id = sc.default_speaker().id
    print("Output devices (* = default):")
    for spk in sc.all_speakers():
        mark = "*" if spk.id == default_id else " "
        print(" %s %s" % (mark, spk.name))
        print("     id: %s" % spk.id)


def play_tone(sc, cfg):
    target = find_speaker(sc, cfg["target"], "target")
    rate = cfg["samplerate"]
    t = np.arange(rate * 3) / rate
    tone = np.sin(2 * np.pi * 60 * t) * 10.0 ** (min(cfg["gain_db"], 0) / 20.0)
    ramp = np.minimum(1.0, np.minimum(t, t[::-1]) / 0.2)
    # Half a second of silence so that the end is not cut off
    tone = np.concatenate([tone * ramp, np.zeros(rate // 2)]).astype(np.float32)
    print("Playing 60 Hz for 3 s on: %s" % target.name)
    target.play(np.column_stack([tone, tone]), samplerate=rate)


def run_once(sc, cfg, stop, report):
    source = find_speaker(sc, cfg["source"], "source")
    target = find_speaker(sc, cfg["target"], "target")
    if source.id == target.id:
        raise ConfigError("source and target are the same device (feedback!)")
    loopback = find_loopback(sc, source)

    processor = BassProcessor(cfg)
    rate, size = cfg["samplerate"], cfg["blocksize"]
    cushion = int(rate * cfg["buffer_ms"] / 1000)
    device_buffer = 2 * max(cushion, size)
    # On Windows this is the buffer capacity, on Linux the fragment size
    rec_size = device_buffer if sys.platform == "win32" else size
    check_every = max(1, rate // size)  # blocks, about one second
    blocks = 0
    idle = True
    # Windows reports the exact fill level, Linux only a comparable one
    wanted = max(cushion - size // 2, size // 2) if sys.platform == "win32" else None
    keeper = LatencyKeeper(wanted, size)
    with loopback.recorder(samplerate=rate, channels=2, blocksize=rec_size) as rec, \
            target.player(samplerate=rate, channels=2,
                          blocksize=device_buffer) as player:
        report("Running: %s -> %s" % (source.name, target.name))
        skip_backlog(rec, size)
        while not stop.is_set():
            blocks += 1
            if sys.platform != "win32" and blocks % check_every == 0:
                check_still_there(sc, source, target)
            out = processor.process(rec.record(numframes=size))
            if processor.is_silent():
                # Play nothing, so that no latency piles up during pauses
                idle = True
                continue
            fill = frames_queued(player, device_buffer)
            if idle:
                # Small reserve against dropouts, same latency every time
                missing = max(0, cushion - fill)
                player.play(np.zeros((missing, 2), dtype=np.float32))
                idle = False
                keeper.restart()
                player.play(out)
                continue
            player.play(keeper.fit(out, fill))


def run_forever(sc, cfg, stop=None, report=print):
    """Run until stop is set. Reconnects by itself after audio errors."""
    stop = stop or threading.Event()
    for role in ("source", "target"):
        if not cfg[role]:
            raise ConfigError("'%s' is empty in the config. Run --list first." % role)
    last_message = None
    while not stop.is_set():
        try:
            run_once(sc, cfg, stop, report)
            last_message = None
        except ConfigError:
            raise
        except Exception as err:  # driver errors come in many types
            message = "%s: %s" % (type(err).__name__, err)
            if message != last_message:
                report("Audio not available (%s). Retrying every %s s."
                       % (message, cfg["reconnect_seconds"]))
                last_message = message
            stop.wait(cfg["reconnect_seconds"])


def main():
    parser = argparse.ArgumentParser(description="BassSplitter - send bass to a second output.")
    parser.add_argument("--list", action="store_true", help="list output devices")
    parser.add_argument("--tone", action="store_true", help="60 Hz tone on target")
    parser.add_argument("--config",
                        default=str(Path(__file__).with_name("config.json")))
    args = parser.parse_args()

    try:
        sc = load_backend()
    except Exception as err:
        print("Cannot start audio backend: %s" % err, file=sys.stderr)
        return 1

    try:
        if args.list:
            list_devices(sc)
            return 0
        cfg = load_config(args.config)
        if args.tone:
            play_tone(sc, cfg)
        else:
            print("BassSplitter - stop with Ctrl+C")
            run_forever(sc, cfg)
    except (ConfigError, DeviceMissing) as err:
        print("Error: %s" % err, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
