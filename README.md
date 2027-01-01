# BassSplitter

Turn any second audio output into a subwoofer channel.

<img src="screenshot.png" width="462" alt="BassSplitter window" />

BassSplitter listens to the device your computer is playing on, filters out
everything above an adjustable cutoff frequency and sends the remaining bass to
a second device. For example: a soundbar on the digital output, and a bass
guitar amp on the headphone jack as subwoofer.

It does not install a driver or a virtual sound card, and it does not change
your default audio device.

```
Apps --> HIGH device (soundbar, full sound, untouched)
             |
             +--> loopback --> mono --> low-pass --> LOW device (subwoofer)
```

## Features

- Two dropdowns: **HIGH** (main device) and **LOW** (subwoofer)
- Cutoff, level and delay can be changed while music is playing
- 24 dB/octave low-pass (Linkwitz-Riley)
- Up to 10 dB of extra gain with a limiter against clipping
- Optional 12 band graphic equalizer with your own presets (needs Equalizer APO, Windows only)
- Optional stereo width control, from mono to extra wide (also Equalizer APO)
- Soft start: the bass fades in from -30 dB within 2 seconds
- Keeps LOW in step with HIGH and catches up after short hiccups
- Reconnects by itself when a device disappears and comes back
- Always in the system tray, minimizing hides the window there
- Optional autostart, all settings are saved automatically

## Requirements

- Windows 10 or later, or Linux with PulseAudio or PipeWire
- Python 3 (not needed to run a finished `BassSplitter.exe`)
- Two audio outputs that can play at the same time

## Quick start (Windows)

Download `BassSplitter.exe` from the
[Releases](https://github.com/IschNehmDirGleichDemTabletWeg/BassSplitter/releases)
page, put it in a folder of its own and start it. Windows may show a warning,
because the file is not signed.

Or run it with Python:

```powershell
pip install -r requirements.txt
python bass_splitter_gui.py
```

Then:

1. **Turn the subwoofer amp all the way down first.**
2. **HIGH**: choose the device Windows is playing on.
3. **LOW**: choose the output your subwoofer is connected to.
4. Press **Start**, play some music and slowly turn up the amp.

## Quick start (Linux)

Example for Debian, Ubuntu and Mint:

```bash
sudo apt install python3-tk python3-venv
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python bass_splitter_gui.py
```

If your desktop has no system tray, the window minimizes to the taskbar as usual.

## Build the .exe

Double-click `build_exe.bat`. It creates its own Python environment and builds
`dist\BassSplitter.exe`. Keep `config.json` in the same folder as the `.exe`.

Close a running BassSplitter before you build again. Some virus scanners report
false positives for programs packed with PyInstaller.

## Controls

| Control | Range | Meaning |
|---|---|---|
| Cutoff | 40 - 250 Hz | Everything above is removed from LOW |
| Level | -40 - +10 dB | Volume of LOW, a limiter prevents clipping |
| Delay | 0 - 200 ms | Plays LOW later, if the bass arrives before HIGH |
| Invert phase | on / off | Try both, keep the one with more bass at your seat |
| Start minimized | on / off | Start hidden in the system tray |
| Autostart devices | on / off | Start the sound together with the program |
| 30s start delay | on / off | Wait 30 seconds before the autostart |
| Close to systray | on / off | The X only hides the window, the sound keeps running. To quit, right-click the tray icon and choose Quit |

Above 0 dB a limiter kicks in on loud bass, so the output never clips.

Click a slider and fine-tune it with the keyboard: up and right raise the value,
down and left lower it, in bigger steps together with Ctrl.

## Equalizer (optional, Windows only)

BassSplitter only listens to HIGH, so it cannot change its sound by itself. If
[Equalizer APO](https://sourceforge.net/projects/equalizerapo/) is installed, an
equalizer section appears in the window and Equalizer APO does the work. No
virtual sound card is needed.

1. Install Equalizer APO, tick your **HIGH** device in its *Device Selector* and
   restart Windows. Do not tick the LOW device.
2. Start BassSplitter, tick **On** and choose a preset or move the sliders.

- Bands: 31, 63, 90, 125, 250, 500, 800, 1k, 2k, 4k, 8k and 16k Hz, +/- 12 dB.
- Presets: Flat (all sliders at 0), Speech, Music and Film. As soon as you move a slider, the setting
  becomes **Custom**. It is saved and comes back whenever you choose Custom.
- **Save** stores the current sliders under a name of your choice, **Delete**
  removes the chosen preset. The built-in presets cannot be changed.
- Click the preset list and use the keyboard: up and down choose the next preset, a
  letter jumps to the presets that begin with it. You hear every preset at once. In
  the open list, Enter keeps the choice and Esc goes back.
- **Stereo width** changes the difference between left and right: 0 % is mono,
  100 % is unchanged, 200 % is very wide. It works while **On** is ticked and is not
  part of the presets. Mono sources do not change, and LOW is not affected. Above
  100 %, sounds far to one side get louder (3.5 dB at 200 %).
- The sliders do exactly what they show. Nothing is turned down automatically, so
  large boosts can clip with loud music.
- The equalizer also changes the bass on LOW, because BassSplitter hears HIGH
  after Equalizer APO.
- It works without pressing Start, and it is switched off when you quit.
- BassSplitter writes `bass_splitter.txt` into the Equalizer APO config folder and
  adds one `Include` line to `config.txt`, after making a backup copy.
- Do not use it together with Peace, otherwise two equalizers add up.

## What BassSplitter does by itself

No hidden surprises. These are all the automatic functions that change the sound:

| Function | What it does | Affects |
|---|---|---|
| Limiter | Holds peaks at -0.2 dBFS, at any level setting | LOW |
| Soft start | After every start, LOW rises from -30 dB to your level within 2 seconds | LOW |
| Sync | After a hiccup, LOW plays up to 5 % faster or slower for a moment to catch up | LOW |
| Equalizer reset | Sets the equalizer to neutral when you quit | HIGH and LOW |

These do not change the sound:

- Settings are saved as soon as you change them.
- Lost devices are searched for every 3 seconds (`reconnect_seconds`).
- With **Autostart devices**, missing devices are searched for up to 30 seconds.
- A faulty `config.json` is renamed to `config.json.bak`, and BassSplitter starts
  with default settings.

HIGH is only changed by the equalizer and the stereo width, and only by what the
sliders show.

## Start with Windows

Tick **Start minimized** and **Autostart devices**, then run this in PowerShell
(no admin rights needed, adjust the path):

```powershell
Set-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'BassSplitter' -Value '"C:\Tools\BassSplitter\BassSplitter.exe"'
```

To remove it again:

```powershell
Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'BassSplitter'
```

## config.json

The included file is an example. BassSplitter updates it whenever you change
something in the window. These settings can only be changed in the file:

| Setting | Default | Meaning |
|---|---|---|
| `buffer_ms` | 30 | Safety buffer. Raise it if LOW crackles, lower it for less latency |
| `reconnect_seconds` | 3 | Time between two attempts to reconnect |
| `samplerate` | 48000 | Sample rate in Hz |
| `blocksize` | 480 | Samples per processing step |

The equalizer is stored as `eq_on`, `eq_preset`, `eq_gains` (your 12 Custom
values in dB, from 31 Hz to 16 kHz) and `eq_presets` (your saved presets). `stereo_width`
is in percent.

`source` is the HIGH device and `target` the LOW device. A part of the device
name is enough, as long as only one device matches.

## Command line

```
python bass_splitter.py --list   show all output devices
python bass_splitter.py --tone   play a 60 Hz test tone on LOW
python bass_splitter.py          run without a window, stop with Ctrl+C
```

## Troubleshooting

- **LOW is silent:** HIGH must be the device that is really playing. Also check
  that the LOW output is enabled and plugged in.
- **LOW crackles:** raise `buffer_ms` in `config.json`, for example to 50.
- **The bass comes too late:** lower `buffer_ms`. LOW is always slightly behind,
  because the sound has to be recorded first.
- **The bass comes too early:** raise **Delay**.
- **You can hear where the subwoofer is:** lower **Cutoff**.

## Good to know

- HIGH always keeps its full sound, BassSplitter does not remove the bass there.
- `soundcard` is pinned to version 0.4.6, because BassSplitter works around a
  playback bug in the Windows part of exactly that version.

## Changelog

### v1.4

- New: "Close to systray", the X hides the window instead of quitting
- New: a slider gets the keyboard focus as soon as you touch it
- New: choose presets with the arrow keys or their first letter
- Changed: the preset list is always sorted from A to Z
- Fixed: the up key lowered the sliders instead of raising them
- Fixed: every key press now moves the stereo width by 5 %

### v1.3

- New: stereo width control, from mono to extra wide (needs Equalizer APO, Windows only)

### v1.2.1

- Changed: the equalizer no longer turns the whole signal down when you boost a band
- New: Flat preset, also the default
- New: all automatic functions are listed in this README

### v1.2

- New: 12 equalizer bands instead of 5, Custom settings are converted
- New: save and delete your own equalizer presets
- Better Speech preset

### v1.1

- New: 5 band equalizer with presets (needs Equalizer APO, Windows only)
- New: level up to +10 dB, with a limiter against clipping
- Removed the note about restarting the music, HIGH and LOW stay in sync

### v1.0

- First release

## License

[MIT](LICENSE).

BassSplitter uses these libraries, which are also part of the `.exe` and have
their own licenses: [NumPy](https://github.com/numpy/numpy),
[SciPy](https://github.com/scipy/scipy),
[SoundCard](https://github.com/bastibe/SoundCard),
[Pillow](https://github.com/python-pillow/Pillow) and
[pystray](https://github.com/moses-palmer/pystray) (LGPL v3).
