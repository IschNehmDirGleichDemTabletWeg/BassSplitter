#!/usr/bin/env python3
"""BassSplitter window: choose HIGH and LOW device, set cutoff, level, delay.

HIGH is the device Windows / Linux already plays on. It is only listened to
and keeps its full sound. LOW gets everything below the cutoff frequency.
The icon is always in the system tray. Minimizing hides the window there,
a click on the icon brings it back. With "Close to systray" the X does the same.
The equalizer is only there if Equalizer APO is installed.
"Start minimized" begins hidden in the tray, "Autostart devices" starts the
sound by itself, on request 30 seconds later ("30s start delay").
"""

import base64
import copy
import io
import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
import unicodedata
from pathlib import Path
from tkinter import messagebox, ttk

import bass_splitter as engine
import bass_splitter_eq as eq

# setting, label, minimum, maximum, unit
SLIDERS = (
    ("cutoff_hz", "Cutoff", 40, 250, "Hz"),
    ("gain_db", "Level", -40, 10, "dB"),
    ("delay_ms", "Delay", 0, 200, "ms"),
)

CHECKS = (
    ("invert_phase", "Invert phase"),
    ("start_minimized", "Start minimized"),
    ("autostart_devices", "Autostart devices"),
    ("start_delay_30s", "30s start delay"),
    ("close_to_tray", "Close to systray"),
)

HINT = "Note: Above 0 dB a limiter kicks in when the bass gets too loud."

MIN_WIDTH = 460
MAX_NAME = 24        # characters in the name of an own preset
TITLE_BAR = 30       # rough height, only used for centering

START_DELAY = 30     # seconds, for "30s start delay"
DEVICE_WAIT = 30     # seconds to wait for missing devices at autostart
DEVICE_RETRY = 3     # seconds between two looks


def config_path():
    """config.json next to the script, or next to the .exe."""
    here = sys.executable if getattr(sys, "frozen", False) else __file__
    return Path(here).resolve().with_name("config.json")


class AudioThread(threading.Thread):
    """Owns everything that touches audio, so the window never blocks.

    Windows audio (COM) also wants to be used from one thread only.
    """

    def __init__(self):
        super().__init__(daemon=True)
        self.commands = queue.Queue()
        self.events = queue.Queue()
        self.current_stop = threading.Event()

    def send(self, name, cfg=None):
        """Stop the current command and queue the next one (window thread only)."""
        self.current_stop.set()
        self.current_stop = threading.Event()
        self.commands.put((name, cfg, self.current_stop))

    def run(self):
        try:
            sc = engine.load_backend()
        except Exception as err:
            self.events.put(("fatal", "Cannot start audio backend: %s" % err))
            return
        while True:
            name, cfg, stop = self.commands.get()
            if name == "quit":
                return
            try:
                if name == "start":
                    engine.run_forever(
                        sc, cfg, stop,
                        lambda text: self.events.put(("status", text)))
                elif name == "list":
                    default = sc.default_speaker().id
                    found = [(s.id, s.name) for s in sc.all_speakers()]
                    self.events.put(("devices", (default, found)))
            except Exception as err:
                if not stop.is_set():
                    self.events.put(("stopped", "Error: %s" % err))


def sort_key(name):
    """A-Z without regard to case, umlauts next to their plain letters."""
    return unicodedata.normalize("NFKD", name).casefold()


def easy_scale(scale, step=1):
    """Focus on click, and arrow keys that go up when you press up."""
    def move(delta):
        low, high = sorted((float(scale.cget("from")), float(scale.cget("to"))))
        value = step * round(float(scale.get()) / step) + delta
        scale.set(min(max(value, low), high))
        return "break"  # Tk itself would move down when you press up

    for event, delta in (
            ("<<PrevLine>>", step), ("<<NextLine>>", -step),    # up, down
            ("<<PrevChar>>", -step), ("<<NextChar>>", step),    # left, right
            ("<<PrevPara>>", 10), ("<<NextPara>>", -10),        # Ctrl + up, down
            ("<<PrevWord>>", -10), ("<<NextWord>>", 10)):       # Ctrl + left, right
        scale.bind(event, lambda _event, d=delta: move(d))
    for button in ("<Button-1>", "<Button-2>", "<Button-3>"):
        scale.bind(button, lambda _event: scale.focus_set(), add="+")


def load_icon():
    """bass_splitter.ico, from inside the .exe or from the script folder."""
    from PIL import Image, ImageDraw
    folder = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    try:
        return Image.open(folder / "bass_splitter.ico").convert("RGBA")
    except OSError:
        # File missing: a plain blue dot is better than no program
        image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        ImageDraw.Draw(image).ellipse((4, 4, 59, 59), fill=(168, 216, 255, 255))
        return image


class Tray:
    """Icon in the system tray. Clicks end up as text in a queue."""

    def __init__(self, image):
        self.clicks = queue.Queue()
        self.icon = None
        try:
            import pystray

            def item(text, click, **options):
                return pystray.MenuItem(
                    text, lambda: self.clicks.put(click), **options)

            self.icon = pystray.Icon(
                "bass_splitter", image, "BassSplitter",
                pystray.Menu(item("Show window", "show", default=True),
                             item("Start / Stop", "toggle"),
                             pystray.Menu.SEPARATOR,
                             item("Quit", "quit")))
            ready = threading.Event()
            threading.Thread(target=self.icon.run, args=(lambda _i: ready.set(),),
                             daemon=True).start()
            if not ready.wait(3):
                self.icon = None
        except Exception as err:  # no tray on this desktop
            print("No system tray: %s" % err)
            self.icon = None

    def show(self):
        """Return False if there is no tray, the window must stay reachable."""
        if not self.icon:
            return False
        try:
            self.icon.visible = True
            # Plain X11 desktops without a tray do not raise an error
            if getattr(self.icon, "_systray_manager", self) is None:
                self.icon.visible = False
                return False
            return True
        except Exception:
            return False

    def close(self):
        if self.icon:
            self.icon.visible = False
            self.icon.stop()


class Window:
    def __init__(self, root, path):
        self.root = root
        self.path = path
        self.running = False
        self.labels = {}      # text in the dropdown -> device id
        self.names = {}       # device id -> device name
        self.save_job = None
        self.poll_job = None
        self.eq_job = None
        self.eq_folder = eq.apo_folder()
        self.status = tk.StringVar(value="Looking for audio devices ...")
        self.cfg = self.read_config()
        hidden = self.cfg["start_minimized"]
        root.withdraw()  # stay invisible until the window is in place

        # Autostart happens once after the program start, see auto_step()
        self.auto = self.cfg["autostart_devices"]
        self.auto_delayed = self.cfg["start_delay_30s"]
        self.auto_from = time.monotonic() + (START_DELAY if self.auto_delayed else 0)
        self.auto_retry = 0
        self.listing = True

        root.title("BassSplitter")
        root.minsize(MIN_WIDTH, 0)
        root.protocol("WM_DELETE_WINDOW", self.x_clicked)
        self.build()
        self.center()

        image = load_icon()
        self.icon_images = []
        for size in (64, 48, 32, 16):
            data = io.BytesIO()
            image.resize((size, size), resample=1).save(data, "PNG")  # 1 = Lanczos
            self.icon_images.append(
                tk.PhotoImage(data=base64.b64encode(data.getvalue())))
        root.iconphoto(True, *self.icon_images)
        self.tray = Tray(image)
        root.bind("<Unmap>", self.minimized)
        has_tray = self.tray.show()  # the icon is always there
        if not hidden:
            root.deiconify()
        elif not has_tray:
            root.deiconify()  # a window must be shown once to be minimized
            root.update_idletasks()
            root.iconify()

        self.audio = AudioThread()
        self.audio.start()
        self.audio.send("list")
        self.poll()

    # ---- settings ----

    def read_config(self):
        try:
            cfg = engine.load_config(self.path)
        except engine.ConfigError as err:
            cfg = copy.deepcopy(engine.DEFAULTS)
            if self.path.exists():
                # Keep the broken file, the next save would overwrite it
                backup = self.path.with_name("config.json.bak")
                try:
                    os.replace(self.path, backup)
                except OSError:
                    pass
                self.config_problem = "%s (old file: config.json.bak)" % err
                return cfg
        self.config_problem = None
        return cfg

    def save_soon(self):
        if self.save_job:
            self.root.after_cancel(self.save_job)
        self.save_job = self.root.after(500, self.save)

    def save(self):
        self.save_job = None
        try:
            temp = self.path.with_name("config.json.tmp")
            temp.write_text(json.dumps(self.cfg, indent=2) + "\n", encoding="utf-8")
            os.replace(temp, self.path)
        except OSError as err:
            self.status.set("Settings not saved: %s" % err)

    # ---- window ----

    def build(self):
        frame = ttk.Frame(self.root, padding=14)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)

        self.boxes = {}
        for row, (key, text) in enumerate((("source", "HIGH"), ("target", "LOW"))):
            ttk.Label(frame, text=text).grid(row=row, column=0, sticky="w", pady=4)
            box = ttk.Combobox(frame, state="readonly")
            box.grid(row=row, column=1, columnspan=2, sticky="ew", padx=(10, 0))
            box.bind("<<ComboboxSelected>>", lambda _e, k=key: self.device_chosen(k))
            self.boxes[key] = box

        for row, (key, text, low, high, unit) in enumerate(SLIDERS, start=2):
            self.cfg[key] = int(round(min(max(self.cfg[key], low), high)))
            ttk.Label(frame, text=text).grid(row=row, column=0, sticky="w", pady=6)
            value = ttk.Label(frame, width=8, anchor="e")
            value.grid(row=row, column=2)
            scale = ttk.Scale(frame, from_=low, to=high)
            scale.set(self.cfg[key])
            scale.configure(command=lambda v, k=key, l=value, u=unit:
                            self.slider_moved(k, v, l, u))
            easy_scale(scale)
            scale.grid(row=row, column=1, sticky="ew", padx=(10, 0))
            value.configure(text="%d %s" % (self.cfg[key], unit))

        checks = ttk.Frame(frame)
        checks.grid(row=5, column=1, columnspan=2, sticky="w", padx=(10, 0), pady=4)
        self.checks = {}
        self.check_widgets = {}
        for number, (key, text) in enumerate(CHECKS):
            self.checks[key] = tk.BooleanVar(value=self.cfg[key])
            widget = ttk.Checkbutton(checks, text=text, variable=self.checks[key],
                                     command=self.checks_changed)
            widget.grid(row=number // 2, column=number % 2, sticky="w",
                        padx=(0, 24), pady=3)
            self.check_widgets[key] = widget
        self.update_delay_check()

        if self.eq_folder:
            self.build_equalizer(frame)

        buttons = ttk.Frame(frame)
        buttons.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(10, 6))
        self.start_button = ttk.Button(buttons, text="Start", command=self.toggle,
                                       state="disabled")
        self.start_button.pack(side="left")
        self.refresh_button = ttk.Button(buttons, text="Refresh devices",
                                         command=self.refresh, state="disabled")
        self.refresh_button.pack(side="left", padx=8)

        ttk.Label(frame, textvariable=self.status, wraplength=430,
                  justify="left").grid(row=8, column=0, columnspan=3, sticky="w")
        ttk.Separator(frame).grid(row=9, column=0, columnspan=3, sticky="ew",
                                  pady=(10, 6))
        ttk.Label(frame, text=HINT, wraplength=430, justify="left").grid(
            row=10, column=0, columnspan=3, sticky="w")

    def build_equalizer(self, frame):
        box = ttk.LabelFrame(frame, text="Equalizer", padding=(10, 4, 10, 8))
        box.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(8, 4))

        self.eq_on = tk.BooleanVar(value=self.cfg["eq_on"])
        ttk.Checkbutton(box, text="On", variable=self.eq_on,
                        command=self.eq_changed).grid(row=0, column=0, columnspan=2,
                                                      sticky="w")
        row = ttk.Frame(box)
        row.grid(row=0, column=2, columnspan=len(eq.BANDS) - 2, sticky="e",
                 pady=(0, 6))
        self.eq_preset = ttk.Combobox(row, state="readonly", width=16,
                                      postcommand=self.eq_list_opened)
        self.eq_preset.pack(side="left")
        ttk.Button(row, text="Save", width=6, command=self.eq_save_dialog).pack(
            side="left", padx=(6, 0))
        self.eq_delete_button = ttk.Button(row, text="Delete", width=7,
                                           command=self.eq_delete)
        self.eq_delete_button.pack(side="left", padx=(6, 0))
        self.eq_own_name = ""  # suggested by the next Save
        self.eq_bind_keys()
        self.eq_preset.bind("<<ComboboxSelected>>", self.eq_preset_chosen)

        self.eq_scales = []
        self.eq_values = []
        for number, band in enumerate(eq.BANDS):
            box.columnconfigure(number, weight=1, uniform="bands")
            value = ttk.Label(box, anchor="center")
            value.grid(row=1, column=number)
            scale = ttk.Scale(box, orient="vertical", length=100,
                              from_=eq.MAX_GAIN, to=-eq.MAX_GAIN)
            scale.set(self.eq_gains()[number])
            scale.configure(command=lambda v, n=number: self.eq_moved(n, v))
            easy_scale(scale)
            scale.grid(row=2, column=number)
            ttk.Label(box, text=band[0], anchor="center").grid(row=3, column=number)
            self.eq_scales.append(scale)
            self.eq_values.append(value)

        row = ttk.Frame(box)
        row.grid(row=4, column=0, columnspan=len(eq.BANDS), sticky="ew",
                 pady=(12, 0))
        ttk.Label(row, text="Stereo width").pack(side="left")
        self.width_value = ttk.Label(row, width=7, anchor="e")
        self.width_value.pack(side="right")
        scale = ttk.Scale(row, from_=0, to=eq.MAX_WIDTH)
        scale.set(self.cfg["stereo_width"])
        scale.configure(command=self.width_moved)
        easy_scale(scale, step=5)
        scale.pack(side="left", fill="x", expand=True, padx=(10, 0))
        self.width_scale = scale
        self.eq_show()

    def center(self):
        """Put the window in the middle of the main screen."""
        root = self.root
        root.update_idletasks()
        # Before the first display only the requested size is known
        width = max(root.winfo_width(), root.winfo_reqwidth(), MIN_WIDTH)
        height = max(root.winfo_height(), root.winfo_reqheight())
        left = max(0, (root.winfo_screenwidth() - width) // 2)
        top = max(0, (root.winfo_screenheight() - height) // 2 - TITLE_BAR // 2)
        root.geometry("+%d+%d" % (left, top))

    def slider_moved(self, key, value, label, unit):
        number = int(round(float(value)))
        label.configure(text="%d %s" % (number, unit))
        if number != self.cfg[key]:
            self.cfg[key] = number  # the audio thread reads this live
            self.save_soon()

    def checks_changed(self):
        for key, variable in self.checks.items():
            self.cfg[key] = variable.get()
        if self.auto and not self.cfg["autostart_devices"]:
            self.auto = False
            self.status.set("Autostart cancelled.")
        self.update_delay_check()
        self.save_soon()

    def update_delay_check(self):
        # The delay only means something together with the autostart
        on = self.cfg["autostart_devices"]
        self.check_widgets["start_delay_30s"].configure(
            state="normal" if on else "disabled")

    def device_chosen(self, key):
        self.boxes[key].selection_clear()
        device = self.labels[self.boxes[key].get()]
        name = self.names[device]
        # The name is easier to read, the id is only needed for duplicates
        unique = sum(name.lower() in n.lower() for n in self.names.values()) == 1
        self.cfg[key] = name if unique else device
        self.save_soon()
        self.eq_soon()
        if self.running:
            self.start()

    def show_devices(self, default, found):
        self.names = dict(found)
        self.labels = {}
        for device, name in found:
            label, number = name, 2
            while label in self.labels:
                label, number = "%s (%d)" % (name, number), number + 1
            self.labels[label] = device
        by_id = {device: label for label, device in self.labels.items()}
        for key, box in self.boxes.items():
            box.configure(values=list(self.labels))
            wanted = self.cfg[key]
            hits = [d for d in self.names if d == wanted] or [
                d for d, n in found if wanted and wanted.lower() in n.lower()]
            if key == "source" and not wanted:
                hits = [default]
            if len(hits) == 1:
                box.set(by_id[hits[0]])
                if not wanted:
                    self.device_chosen(key)
            else:
                box.set("")
        self.eq_soon()
        self.status.set(self.config_problem or "Ready.")
        self.config_problem = None
        self.set_running(False)

    # ---- equalizer ----

    def eq_gains(self):
        """The values in use: those of the preset, or the own ones."""
        name = self.cfg["eq_preset"]
        return eq.PRESETS.get(name) or self.cfg["eq_presets"].get(
            name, self.cfg["eq_gains"])

    def eq_show(self):
        for label, gain in zip(self.eq_values, self.eq_gains()):
            label.configure(text="%+d" % gain if gain else "0")
        self.width_value.configure(text="%d %%" % self.cfg["stereo_width"])
        own = self.cfg["eq_presets"]
        names = sorted([*eq.PRESETS, eq.CUSTOM, *own], key=sort_key)
        preset = self.cfg["eq_preset"]
        self.eq_preset.configure(values=names)
        self.eq_preset.set(preset if preset in names else eq.CUSTOM)
        if preset in own:
            self.eq_own_name = preset
        self.eq_delete_button.configure(
            state="normal" if preset in own else "disabled")

    def eq_moved(self, number, value):
        gain = int(round(float(value)))
        if gain != int(round(self.eq_gains()[number])):
            # Moving a slider always means: this is my own setting now
            gains = list(self.eq_gains())
            gains[number] = gain
            self.cfg["eq_gains"] = gains
            self.cfg["eq_preset"] = eq.CUSTOM
            self.eq_changed()

    def width_moved(self, value):
        width = 5 * int(round(float(value) / 5))  # steps of 5, so 100 is easy to hit
        if width != self.cfg["stereo_width"]:
            self.cfg["stereo_width"] = width
            self.eq_changed()

    def eq_preset_chosen(self, _event):
        self.eq_preset.selection_clear()
        self.eq_select(self.eq_preset.get())
        self.eq_preset.focus_set()

    def eq_bind_keys(self):
        """Arrow keys and first letters choose a preset, list open or closed."""
        box, call = self.eq_preset, self.root.tk.call
        box.bind("<Up>", lambda _event: self.eq_step(-1))
        box.bind("<Down>", lambda _event: self.eq_step(1))
        box.bind("<Alt-Down>", lambda _event: call("ttk::combobox::Post", box)
                 or "break")
        box.bind("<Key>", lambda event: self.eq_letter(event.char))

        # The open list is a Tk window of its own that tkinter does not know.
        # If a future Tk builds it differently, only the closed list has keys
        self.eq_list = None
        try:
            path = "%s.f.l" % call("ttk::combobox::PopdownWindow", box)
            if not int(call("winfo", "exists", path)):
                return
        except tk.TclError:
            return
        self.eq_list = path
        step = self.root.register(lambda way: self.eq_step(int(way)))
        letter = self.root.register(lambda char: self.eq_letter(char) or "")
        undo = self.root.register(lambda: self.eq_select(self.eq_before))
        call("bind", self.eq_list, "<Up>", step + " -1; break")
        call("bind", self.eq_list, "<Down>", step + " 1; break")
        call("bind", self.eq_list, "<Key>",
             "if {[%s %%A] eq {break}} break" % letter)
        call("bind", self.eq_list, "<Escape>", undo)  # Tk then closes the list

    def eq_list_opened(self):
        self.eq_before = self.cfg["eq_preset"]

    def eq_is_open(self):
        return bool(self.eq_list) and bool(
            int(self.root.tk.call("winfo", "ismapped", self.eq_list)))

    def eq_position(self):
        """Index of the marked preset. In the open list the mouse moves it too."""
        if self.eq_is_open():
            marked = self.root.tk.call(self.eq_list, "curselection")
            if marked:
                return int(marked[0] if isinstance(marked, tuple) else marked)
        return self.eq_preset.current()

    def eq_go_to(self, index):
        if self.eq_is_open():
            call = self.root.tk.call
            call(self.eq_list, "selection", "clear", 0, "end")
            call(self.eq_list, "selection", "set", index)
            call(self.eq_list, "activate", index)
            call(self.eq_list, "see", index)
        self.eq_select(self.eq_preset.cget("values")[index])

    def eq_step(self, way):
        index = self.eq_position() + way
        if 0 <= index < len(self.eq_preset.cget("values")):
            self.eq_go_to(index)
        return "break"

    def eq_letter(self, char):
        """Jump to the next preset with this first letter, round and round."""
        if not char or not char.isprintable() or not char.strip():
            return None
        names = self.eq_preset.cget("values")
        start = self.eq_position() + 1
        for index in [*range(start, len(names)), *range(start)]:
            if sort_key(names[index])[0] == sort_key(char)[0]:
                self.eq_go_to(index)
                break
        return "break"

    def eq_select(self, name):
        self.cfg["eq_preset"] = name
        for scale, gain in zip(self.eq_scales, self.eq_gains()):
            scale.set(gain)
        self.eq_changed()

    def eq_save_dialog(self):
        """Small window that asks for the name of the preset."""
        dialog = tk.Toplevel(self.root)
        dialog.withdraw()
        dialog.title("Save preset")
        dialog.resizable(False, False)
        dialog.transient(self.root)
        frame = ttk.Frame(dialog, padding=14)
        frame.pack()
        ttk.Label(frame, text="Name:").grid(row=0, column=0, padx=(0, 8))
        entry = ttk.Entry(frame, width=28)
        entry.insert(0, self.eq_own_name)
        entry.select_range(0, "end")
        entry.grid(row=0, column=1, columnspan=2)
        problem = ttk.Label(frame, text="", wraplength=260)
        problem.grid(row=1, column=0, columnspan=3, sticky="w", pady=6)

        def ok(_event=None):
            text = self.eq_save(entry.get(), dialog)
            if text:
                problem.configure(text=text)
                entry.focus_set()
            elif text is None:
                dialog.destroy()

        ttk.Button(frame, text="OK", command=ok).grid(row=2, column=1, sticky="e")
        ttk.Button(frame, text="Cancel", command=dialog.destroy).grid(
            row=2, column=2, sticky="e", padx=(6, 0))
        dialog.bind("<Return>", ok)
        dialog.bind("<Escape>", lambda _event: dialog.destroy())

        dialog.update_idletasks()
        left = self.root.winfo_rootx() + (
            self.root.winfo_width() - dialog.winfo_reqwidth()) // 2
        top = self.root.winfo_rooty() + (
            self.root.winfo_height() - dialog.winfo_reqheight()) // 2
        dialog.geometry("+%d+%d" % (max(0, left), max(0, top)))
        dialog.deiconify()
        dialog.wait_visibility()
        dialog.grab_set()
        entry.focus_set()
        return dialog

    def eq_save(self, name, dialog):
        """Return None if saved, a text if the name is wrong, "" if refused."""
        name = " ".join(name.split())
        if not name:
            return "Please enter a name."
        if len(name) > MAX_NAME:
            return "Please use up to %d characters." % MAX_NAME
        if name.lower() in [n.lower() for n in [eq.CUSTOM, *eq.PRESETS]]:
            return "%s is built in, please choose another name." % name
        own = self.cfg["eq_presets"]
        same = [n for n in own if n.lower() == name.lower()]
        if same and not messagebox.askyesno(
                "Save preset", "Overwrite the preset %s?" % same[0], parent=dialog):
            return ""
        gains = list(self.eq_gains())
        for old in same:
            del own[old]
        own[name] = gains
        self.eq_select(name)
        return None

    def eq_delete(self):
        name = self.cfg["eq_preset"]
        if name in self.cfg["eq_presets"] and messagebox.askyesno(
                "Delete preset", "Delete the preset %s?" % name, parent=self.root):
            del self.cfg["eq_presets"][name]
            self.eq_own_name = ""
            self.eq_select(eq.CUSTOM)

    def eq_changed(self):
        self.cfg["eq_on"] = self.eq_on.get()
        self.eq_show()
        self.save_soon()
        self.eq_soon()

    def eq_soon(self):
        """Write shortly after the last movement, not for every pixel."""
        if self.eq_folder and not self.eq_job:
            self.eq_job = self.root.after(150, self.eq_apply)

    def eq_apply(self, on=None):
        self.eq_job = None
        device = self.labels.get(self.boxes["source"].get())
        try:
            eq.apply(self.eq_folder, self.cfg["eq_on"] if on is None else on,
                     self.eq_gains(), self.cfg["stereo_width"], device, self.names.get(device, ""))
        except OSError as err:
            self.status.set("Equalizer APO settings not written: %s" % err)

    # ---- autostart ----

    def auto_step(self):
        """Called again and again by poll() until the sound runs or fails."""
        if not self.auto or self.listing:
            return
        now = time.monotonic()
        if now < self.auto_from:
            self.status.set("Autostart in %d s ..." % (self.auto_from - now + 1))
            return
        if self.auto_delayed:
            self.auto_delayed = False
            self.refresh()  # the list is old by now
            return
        found = all(box.get() for box in self.boxes.values())
        chosen = all(self.cfg[key] for key in self.boxes)
        if found or not chosen or now > self.auto_from + DEVICE_WAIT:
            self.auto = False
            self.start()
            if not self.running:
                self.restore()  # could not start, show why
        elif now > self.auto_retry:
            self.auto_retry = now + DEVICE_RETRY
            self.refresh()
        else:
            self.status.set("Waiting for audio devices ...")

    # ---- start and stop ----

    def set_running(self, running):
        self.running = running
        self.start_button.configure(text="Stop" if running else "Start",
                                    state="normal")
        self.refresh_button.configure(state="disabled" if running else "normal")

    def refresh(self):
        self.status.set("Looking for audio devices ...")
        self.start_button.configure(state="disabled")
        self.refresh_button.configure(state="disabled")
        self.listing = True
        self.audio.send("list")

    def start(self):
        chosen = [self.labels.get(box.get()) for box in self.boxes.values()]
        problem = None
        if None in chosen:
            problem = "Please choose a HIGH and a LOW device."
            lost = [self.cfg[k] for k, box in self.boxes.items()
                    if self.cfg[k] and not box.get()]
            if lost:
                problem += " Not available: %s" % ", ".join(lost)
        elif chosen[0] == chosen[1]:
            problem = "HIGH and LOW must be two different devices."
        if problem:
            self.audio.send("stop")
            self.set_running(False)
            self.status.set(problem)
            return
        self.set_running(True)
        self.status.set("Starting ...")
        self.audio.send("start", self.cfg)

    def toggle(self):
        self.auto = False
        if self.running:
            self.audio.send("stop")
            self.set_running(False)
            self.status.set("Stopped.")
        else:
            self.start()

    # ---- system tray ----

    def minimized(self, event):
        if (event.widget is self.root and self.root.state() == "iconic"
                and self.tray.show()):
            self.root.withdraw()

    def x_clicked(self):
        if self.cfg["close_to_tray"] and self.tray.show():
            self.root.withdraw()
        else:
            self.close()

    def restore(self):
        if self.root.state() != "normal":
            self.center()
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def tray_clicked(self, click):
        if click == "show":
            self.restore()
        elif click == "quit":
            self.close()
        elif click == "toggle" and self.labels:
            self.toggle()
            if not self.running and self.status.get() != "Stopped.":
                self.restore()  # could not start, show why

    # ---- events from the other threads ----

    def poll(self):
        while not self.tray.clicks.empty():
            click = self.tray.clicks.get()
            self.tray_clicked(click)
            if click == "quit":
                return
        while True:
            try:
                kind, data = self.audio.events.get_nowait()
            except queue.Empty:
                break
            if kind in ("devices", "stopped"):
                self.listing = False
            if kind == "devices":
                self.show_devices(*data)
            elif kind == "status" and self.running:
                self.status.set(data)
            elif kind == "stopped":
                self.set_running(False)
                self.status.set(data)
                if not self.auto:
                    self.restore()
            elif kind == "fatal":
                self.auto = False
                self.status.set(data)
                self.restore()
        self.auto_step()
        self.poll_job = self.root.after(100, self.poll)

    def close(self):
        if self.poll_job:
            self.root.after_cancel(self.poll_job)
        if self.save_job:
            self.root.after_cancel(self.save_job)
            self.save()
        if self.eq_folder:
            if self.eq_job:
                self.root.after_cancel(self.eq_job)
            self.eq_apply(on=False)  # leave the sound as it was
        self.audio.send("quit")
        self.audio.join(timeout=2)
        self.tray.close()
        self.root.destroy()


def main():
    if sys.platform == "win32":
        try:  # sharp text on scaled displays
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    root = tk.Tk()
    Window(root, config_path())
    root.mainloop()


if __name__ == "__main__":
    main()
