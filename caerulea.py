#!/usr/bin/env python3
"""Caerulea — live microphone → mouth image, for animating an avatar.

Audio is read from the mic (PipeWire), each ~16 ms frame is analysed:
  * loudness          → silent (rest) / just stopped talking (MBP)
  * hiss / noise      → fricatives (etc = s/sh/t…, FV = softer f/v/th)
  * vowel formants    → AI / E / O / U (nearest calibrated vowel)
and the matching image is shown in a separate preview window (capture it in
OBS etc.; there's a green-screen option).
"""
import json
import os
import re
import subprocess
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from collections import Counter, deque
from tkinter import filedialog, messagebox, ttk

import numpy as np
from PIL import Image, ImageDraw, ImageTk
from scipy.linalg import solve_toeplitz

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_MOUTHS = os.path.join(APP_DIR, "mouths")
CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                          "caerulea")
CONFIG_PATH = os.path.join(CONFIG_DIR, "settings.json")
_OLD_CONFIG = os.path.join(APP_DIR, "settings.json")  # pre-1.0 location, migrated on start


_OLD_CONFIG_DIR = os.path.join(os.path.dirname(CONFIG_DIR), "lipsync")  # before the rename


def _migrate_config():
    if os.path.isdir(_OLD_CONFIG_DIR) and not os.path.exists(CONFIG_DIR):
        os.replace(_OLD_CONFIG_DIR, CONFIG_DIR)
    if os.path.exists(_OLD_CONFIG) and not os.path.exists(CONFIG_PATH):
        os.makedirs(CONFIG_DIR, exist_ok=True)
        os.replace(_OLD_CONFIG, CONFIG_PATH)

RATE = 16000
HOP = 256        # 16 ms
WIN = 512        # 32 ms analysis window

SHAPES = ["rest", "MBP", "AI", "E", "O", "U", "FV", "etc"]
SHAPE_HINT = {
    "rest": "silence", "MBP": "m, b, p / closing", "AI": "ah, cat, I", "E": "ee, bed",
    "O": "oh, law", "U": "oo, w", "FV": "f, v, th", "etc": "s, sh, t, k…",
}
SHAPE_COLORS = {
    "rest": "#777", "MBP": "#61afef", "AI": "#e06c75", "E": "#e5c07b", "O": "#d19a66",
    "U": "#c678dd", "FV": "#56b6c2", "etc": "#7f848e",
}
VOWELS = ["AI", "E", "O", "U"]
CAL_PROMPT = {"AI": "aah", "E": "eee", "O": "ohh", "U": "ooo"}
# typical adult (F1, F2) in Hz — recalibrate for your own voice
DEFAULT_CENTROIDS = {"AI": [750, 1300], "E": [380, 2100], "O": [520, 900], "U": [330, 800]}


# ---------------------------------------------------------------- analysis
def formants(x, rate=RATE, order=14):
    """Estimate F1, F2 via LPC. Returns (f1, f2) or None."""
    x = np.append(x[0], x[1:] - 0.94 * x[:-1]) * np.hamming(len(x))
    r = np.correlate(x, x, "full")[len(x) - 1:len(x) + order]
    if r[0] <= 0:
        return None
    r[0] *= 1.0001
    try:
        a = solve_toeplitz(r[:-1], -r[1:])
    except Exception:
        return None
    roots = np.roots(np.concatenate(([1.0], a)))
    roots = roots[np.imag(roots) > 0]
    f = np.angle(roots) * rate / (2 * np.pi)
    bw = -np.log(np.abs(roots)) * rate / np.pi
    f = np.sort(f[(f > 200) & (f < 3500) & (bw < 500)])
    if len(f) < 2:
        return None
    return float(f[0]), float(f[1])


class Analyzer:
    def __init__(self):
        self.centroids = {k: list(v) for k, v in DEFAULT_CENTROIDS.items()}
        self.sensitivity = 12.0     # dB above noise floor to count as voice
        self.noise_floor = -60.0
        self.last_voice = 0.0
        self.peak = -30.0

    def classify(self, x, now):
        """x: float array in [-1,1]. Returns (shape, info dict)."""
        rms = np.sqrt(np.mean(x * x)) + 1e-9
        db = 20 * np.log10(rms)
        # noise floor: falls fast, rises slowly
        self.noise_floor = db if db < self.noise_floor else self.noise_floor + 0.01
        self.noise_floor = max(self.noise_floor, -90.0)
        gate = max(self.noise_floor + self.sensitivity, -65.0)
        info = {"db": db, "gate": gate, "f1": None, "f2": None}
        if db < gate:
            # just stopped making sound → lips closing
            return ("MBP" if now - self.last_voice < 0.12 else "rest"), info
        self.last_voice = now
        self.peak = max(db, self.peak - 0.05)

        spec = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
        freqs = np.fft.rfftfreq(len(x), 1 / RATE)
        total = spec[freqs > 80].sum() + 1e-12
        hf = spec[freqs > 3500].sum() / total
        zcr = np.mean(np.abs(np.diff(np.signbit(x).astype(np.int8))))
        info.update(hf=hf, zcr=zcr)
        if hf > 0.35 and zcr > 0.2:
            # hiss: loud hiss = s/sh (teeth), quiet broadband = f/v/th
            return ("etc" if db > self.peak - 18 else "FV"), info

        fm = formants(x)
        if not fm:
            return "etc", info
        f1, f2 = fm
        info.update(f1=f1, f2=f2)
        return self.nearest_vowel(f1, f2), info

    def nearest_vowel(self, f1, f2):
        best, bd = "AI", 1e9
        for k, (c1, c2) in self.centroids.items():
            d = (1.5 * np.log(f1 / c1)) ** 2 + np.log(f2 / c2) ** 2
            if d < bd:
                best, bd = k, d
        return best


class MicThread(threading.Thread):
    def __init__(self, analyzer, target=None, on_error=None):
        super().__init__(daemon=True)
        self.an = analyzer
        self.target = target
        self.on_error = on_error
        self.proc = None
        self.running = True
        self.shape = "rest"
        self.info = {}
        self.history = deque(maxlen=4)
        self.calib = None   # (shape, list) while calibrating
        self.smoothing = 4

    def run(self):
        cmd = ["pw-record", "--raw", "--rate", str(RATE), "--channels", "1",
               "--format", "s16", "--latency", "16ms"]
        if self.target:
            cmd += ["--target", self.target]
        cmd.append("-")
        try:
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except FileNotFoundError:
            self.on_error and self.on_error("pw-record not found (needs PipeWire).")
            return
        buf = np.zeros(WIN, dtype=np.float32)
        nbytes = HOP * 2
        while self.running:
            data = self.proc.stdout.read(nbytes)
            if not data or len(data) < nbytes:
                if self.running:
                    err = self.proc.stderr.read().decode(errors="ignore").strip()
                    self.on_error and self.on_error(err or "Microphone stream ended.")
                break
            buf = np.roll(buf, -HOP)
            buf[-HOP:] = np.frombuffer(data, "<i2").astype(np.float32) / 32768.0
            now = time.monotonic()
            shape, info = self.an.classify(buf, now)
            if self.calib and info.get("f1"):
                self.calib[1].append((info["f1"], info["f2"]))
            # smoothing: majority vote over the last few frames, silence wins instantly
            if self.history.maxlen != self.smoothing:
                self.history = deque(self.history, maxlen=max(1, self.smoothing))
            self.history.append(shape)
            if shape == "rest" or self.shape == "rest":
                self.shape = shape          # start/stop talking reacts instantly
            else:
                top, n = Counter(self.history).most_common(1)[0]
                if n > len(self.history) // 2:
                    self.shape = top
            self.info = info

    def stop(self):
        self.running = False
        if self.proc:
            self.proc.terminate()


def list_sources():
    """[(label, target)] from wpctl, first entry = default."""
    out = [("Default microphone", None)]
    try:
        txt = subprocess.run(["wpctl", "status"], capture_output=True, text=True, timeout=3).stdout
    except Exception:
        return out
    audio = txt.split("Video")[0]
    sect = audio.split("Sources:")[1].split("Filters:")[0] if "Sources:" in audio else ""
    for m in re.finditer(r"(\*?)\s*(\d+)\.\s+(.+?)(?:\s+\[vol:.*)?$", sect, re.M):
        out.append((m.group(3).strip() + (" (default)" if m.group(1) else ""), m.group(2)))
    return out


# ---------------------------------------------------------------- placeholder art
def make_default_mouths():
    os.makedirs(DEFAULT_MOUTHS, exist_ok=True)
    W, H = 400, 300
    cx, cy = W // 2, H // 2
    lip, inside, teeth, tongue = "#b8404f", "#3a0f18", "#f4f1ea", "#d96a7a"
    for v in SHAPES:
        p = os.path.join(DEFAULT_MOUTHS, f"{v}.png")
        if os.path.exists(p):
            continue
        im = Image.new("RGBA", (W, H), "#f2d3b6")
        d = ImageDraw.Draw(im)

        def oval(w, h, width=14):
            d.ellipse([cx - w, cy - h, cx + w, cy + h], fill=inside, outline=lip, width=width)

        if v == "rest":
            d.line([cx - 90, cy, cx + 90, cy], fill=lip, width=16)
        elif v == "MBP":
            d.line([cx - 80, cy, cx + 80, cy], fill=lip, width=24)
        elif v == "AI":
            oval(110, 70)
            d.rectangle([cx - 70, cy - 62, cx + 70, cy - 40], fill=teeth)
            d.ellipse([cx - 50, cy + 15, cx + 50, cy + 60], fill=tongue)
        elif v == "E":
            oval(115, 38)
            d.rectangle([cx - 85, cy - 26, cx + 85, cy - 6], fill=teeth)
            d.rectangle([cx - 85, cy + 8, cx + 85, cy + 24], fill=teeth)
        elif v == "O":
            oval(60, 70)
        elif v == "U":
            oval(32, 34, width=20)
        elif v == "FV":
            oval(95, 30)
            d.rectangle([cx - 65, cy - 22, cx + 65, cy + 4], fill=teeth)
            d.line([cx - 95, cy + 14, cx + 95, cy + 14], fill=lip, width=18)
        elif v == "etc":
            oval(100, 32)
            d.rectangle([cx - 80, cy - 22, cx + 80, cy + 22], fill=teeth)
            d.line([cx - 80, cy, cx + 80, cy], fill="#c9c4b8", width=3)
        d.text((12, 10), v, fill="#6b4a3a")
        im.save(p)


# ---------------------------------------------------------------- preview window
class Preview(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title("Caerulea — Preview")
        f = float(self.tk.call("tk", "scaling")) / 1.333
        self.geometry(f"{int(520 * f)}x{int(420 * f)}")
        self.canvas = tk.Canvas(self, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.caption = tk.Label(self, text="", font=("Sans", 14), fg="#ddd", bg="#1e1e1e")
        self._cache, self._shown, self._photo = {}, None, None
        self.set_bg()
        self.canvas.bind("<Configure>", lambda e: self.show(self.app.current, force=True))
        self.protocol("WM_DELETE_WINDOW", self.withdraw)

    def set_bg(self):
        c = "#00ff00" if self.app.green_bg.get() else "#1e1e1e"
        self.configure(bg=c)
        self.canvas.configure(bg=c)

    def invalidate(self):
        self._cache.clear()
        self.show(self.app.current, force=True)

    def show(self, shape, force=False):
        if self.app.show_caption.get():
            self.caption.configure(text=shape)
            if not self.caption.winfo_ismapped():
                self.caption.pack(fill="x")
        elif self.caption.winfo_ismapped():
            self.caption.pack_forget()
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        key = (shape, w, h)
        if key == self._shown and not force:
            return
        self._shown = key
        self.canvas.delete("all")
        src = self.app.images.get(shape)
        if not src or w < 2 or h < 2:
            self.canvas.create_text(w // 2, h // 2, text=f"[{shape}]\n(no image)", fill="#aaa",
                                    font=("Sans", 20), justify="center")
            return
        if key not in self._cache:
            r = min(w / src.width, h / src.height)
            im = src.resize((max(1, int(src.width * r)), max(1, int(src.height * r))), Image.LANCZOS)
            if len(self._cache) > 40:
                self._cache.clear()
            self._cache[key] = ImageTk.PhotoImage(im)
        self._photo = self._cache[key]
        self.canvas.create_image(w // 2, h // 2, image=self._photo)


# ---------------------------------------------------------------- main window
class App:
    def __init__(self, root):
        self.root = root
        root.title("Caerulea")
        make_default_mouths()
        self.an = Analyzer()
        self.mic = None
        self.paths = {v: os.path.join(DEFAULT_MOUTHS, f"{v}.png") for v in SHAPES}
        self.images, self.thumbs = {}, {}
        self.current = "rest"
        self.manual_until = 0.0

        self.sens = tk.DoubleVar(value=12.0)
        self.smooth = tk.IntVar(value=4)
        self.show_caption = tk.BooleanVar(value=False)
        self.green_bg = tk.BooleanVar(value=False)
        self.device = tk.StringVar()
        self.sources = list_sources()
        self.saved_device = None

        self._load_config()
        self._build_ui()
        self._load_all_images()
        self.preview = Preview(self)
        root.protocol("WM_DELETE_WINDOW", self.quit)
        self.start_mic()
        self._tick()

    # ---- UI
    def _build_ui(self):
        r = self.root
        top = ttk.Frame(r, padding=8); top.pack(fill="x")
        self.mic_btn = ttk.Button(top, text="■ Stop mic", width=11, command=self.toggle_mic)
        self.mic_btn.pack(side="left")
        labels = [s[0] for s in self.sources]
        self.dev_box = ttk.Combobox(top, values=labels, textvariable=self.device, state="readonly", width=36)
        self.device.set(next((l for l, t in self.sources if t == self.saved_device), labels[0]))
        self.dev_box.pack(side="left", padx=8)
        self.dev_box.bind("<<ComboboxSelected>>", lambda e: (self.stop_mic(), self.start_mic(), self._save_config()))
        ttk.Button(top, text="Show preview", command=self.show_preview).pack(side="right")

        row = ttk.Frame(r, padding=(8, 0)); row.pack(fill="x")
        ttk.Label(row, text="Sensitivity").pack(side="left")
        ttk.Scale(row, from_=30, to=3, variable=self.sens, length=150,
                  command=lambda _=None: self._apply_settings()).pack(side="left", padx=4)
        ttk.Label(row, text="Smoothing").pack(side="left", padx=(12, 0))
        ttk.Scale(row, from_=1, to=10, variable=self.smooth, length=110,
                  command=lambda _=None: self._apply_settings()).pack(side="left", padx=4)
        ttk.Checkbutton(row, text="Caption", variable=self.show_caption,
                        command=lambda: self.preview.show(self.current, force=True)).pack(side="left", padx=(12, 0))
        ttk.Checkbutton(row, text="Green screen", variable=self.green_bg,
                        command=lambda: (self.preview.set_bg(), self.preview.invalidate())).pack(side="left", padx=8)

        # level meter
        self.font = tkfont.Font(family="Sans", size=9)
        mh = self.font.metrics("linespace") + 6
        self.meter = tk.Canvas(r, height=mh, bg="#222", highlightthickness=0)
        self.meter.pack(fill="x", padx=8, pady=(8, 0))
        self.meter_h = mh
        self.readout = ttk.Label(r, text="", foreground="#666", padding=(8, 2))
        self.readout.pack(anchor="w")

        cal = ttk.Frame(r, padding=(8, 4)); cal.pack(fill="x")
        ttk.Label(cal, text="Calibrate vowels — hold a button and say the sound:").pack(side="left")
        for v in VOWELS:
            b = ttk.Button(cal, text=f"{v}: “{CAL_PROMPT[v]}”")
            b.pack(side="left", padx=2)
            b.bind("<ButtonPress-1>", lambda e, v=v: self.cal_start(v))
            b.bind("<ButtonRelease-1>", lambda e, v=v: self.cal_stop(v))
        ttk.Button(cal, text="Reset", command=self.cal_reset).pack(side="left", padx=6)

        ttk.Label(r, text="Mouth images — click a tile to choose an image, right-click to preview it",
                  padding=(8, 4)).pack(anchor="w")
        grid = ttk.Frame(r, padding=8); grid.pack(fill="both", expand=True)
        self.tiles = {}
        for i, v in enumerate(SHAPES):
            f = tk.Frame(grid, bd=0, highlightthickness=4, highlightbackground="#d9d9d9", cursor="hand2")
            f.grid(row=i // 4, column=i % 4, padx=4, pady=4, sticky="nsew")
            grid.columnconfigure(i % 4, weight=1)
            img = tk.Label(f, cursor="hand2"); img.pack(padx=4, pady=(4, 0))
            name = tk.Label(f, text=v, font=("Sans", 11, "bold"), fg=SHAPE_COLORS[v]); name.pack()
            hint = tk.Label(f, text=SHAPE_HINT[v], font=("Sans", 9), fg="#888"); hint.pack(pady=(0, 4))
            for w in (f, img, name, hint):
                w.bind("<Button-1>", lambda e, v=v: self.choose_image(v))
                w.bind("<Button-3>", lambda e, v=v: self.preview_one(v))
            self.tiles[v] = (f, img)

        bot = ttk.Frame(r, padding=8); bot.pack(fill="x")
        ttk.Button(bot, text="Load folder…", command=self.load_folder).pack(side="left")
        ttk.Button(bot, text="Reset to placeholders", command=self.reset_images).pack(side="left", padx=4)

    # ---- mic
    def _target(self):
        return dict(self.sources).get(self.device.get())

    def start_mic(self):
        if self.mic:
            return
        self.mic = MicThread(self.an, self._target(), on_error=self._mic_error)
        self.mic.smoothing = int(self.smooth.get())
        self.mic.start()
        self.mic_btn.configure(text="■ Stop mic")

    def stop_mic(self):
        if self.mic:
            self.mic.stop()
            self.mic = None
        self.mic_btn.configure(text="● Start mic")

    def toggle_mic(self):
        self.stop_mic() if self.mic else self.start_mic()

    def _mic_error(self, msg):
        self.root.after(0, lambda: (self.stop_mic(), messagebox.showerror("Microphone", msg)))

    def _apply_settings(self):
        self.an.sensitivity = float(self.sens.get())
        if self.mic:
            self.mic.smoothing = int(round(self.smooth.get()))

    # ---- calibration
    def cal_start(self, v):
        if self.mic:
            self.mic.calib = (v, [])

    def cal_stop(self, v):
        if not self.mic or not self.mic.calib:
            return
        pts = self.mic.calib[1]
        self.mic.calib = None
        if len(pts) < 8:
            messagebox.showinfo("Calibrate", f"Didn't hear enough of “{CAL_PROMPT[v]}”. "
                                "Hold the button and keep saying it for about a second.")
            return
        a = np.array(pts)
        self.an.centroids[v] = [float(np.median(a[:, 0])), float(np.median(a[:, 1]))]
        self._save_config()
        self.readout.configure(text=f"{v} calibrated: F1 {self.an.centroids[v][0]:.0f} Hz, "
                                    f"F2 {self.an.centroids[v][1]:.0f} Hz")
        self.manual_until = time.monotonic() + 1.5

    def cal_reset(self):
        self.an.centroids = {k: list(v) for k, v in DEFAULT_CENTROIDS.items()}
        self._save_config()

    # ---- images
    def _load_all_images(self):
        for v in SHAPES:
            self._load_image(v)

    def _load_image(self, v):
        try:
            im = Image.open(self.paths.get(v)).convert("RGBA")
        except Exception:
            im = None
        self.images[v] = im
        lbl = self.tiles[v][1]
        if im:
            t = im.copy(); t.thumbnail((150, 110), Image.LANCZOS)
            self.thumbs[v] = ImageTk.PhotoImage(t)
            lbl.configure(image=self.thumbs[v], text="", width=150, height=110)
        else:
            lbl.configure(image="", text="(click to set)", width=20, height=6)

    def choose_image(self, v):
        p = filedialog.askopenfilename(
            title=f"Image for mouth shape '{v}'",
            initialdir=os.path.dirname(self.paths.get(v) or APP_DIR),
            filetypes=[("Images", "*.png *.jpg *.jpeg *.gif *.webp *.bmp"), ("All files", "*")])
        if p:
            self.paths[v] = p
            self._load_image(v)
            self.preview.invalidate()
            self._save_config()

    def load_folder(self):
        d = filedialog.askdirectory(title="Folder with images named rest, MBP, AI, E, O, U, FV, etc")
        if not d:
            return
        files = {os.path.splitext(f)[0].lower(): os.path.join(d, f) for f in os.listdir(d)
                 if f.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"))}
        aliases = {"etc": ["etc", "other", "s"], "rest": ["rest", "closed", "silence"],
                   "U": ["u", "wq", "oo"], "MBP": ["mbp", "m"], "AI": ["ai", "a"], "E": ["e"],
                   "O": ["o"], "FV": ["fv", "f"]}
        found = 0
        for v in SHAPES:
            for a in aliases[v]:
                if a in files:
                    self.paths[v] = files[a]; self._load_image(v); found += 1; break
        self.preview.invalidate()
        self._save_config()
        messagebox.showinfo("Load folder", f"Matched {found} of {len(SHAPES)} mouth shapes by filename.")

    def reset_images(self):
        self.paths = {v: os.path.join(DEFAULT_MOUTHS, f"{v}.png") for v in SHAPES}
        self._load_all_images(); self.preview.invalidate(); self._save_config()

    def preview_one(self, v):
        self.manual_until = time.monotonic() + 1.5
        self._set_shape(v)

    def show_preview(self):
        self.preview.deiconify(); self.preview.lift()

    # ---- live loop
    def _set_shape(self, v):
        if v != self.current:
            self.tiles[self.current][0].configure(highlightbackground="#d9d9d9")
            self.current = v
        self.tiles[v][0].configure(highlightbackground=SHAPE_COLORS[v])
        self.preview.show(v)

    def _tick(self):
        if self.mic and time.monotonic() > self.manual_until:
            self._set_shape(self.mic.shape)
            info = self.mic.info
            if info:
                self._draw_meter(info)
                if info.get("f1"):
                    self.readout.configure(text=f"F1 {info['f1']:.0f} Hz   F2 {info['f2']:.0f} Hz   → {self.mic.shape}")
        elif not self.mic:
            self._set_shape("rest")
        self.root.after(15, self._tick)

    def _draw_meter(self, info):
        c, W, H = self.meter, self.meter.winfo_width(), self.meter_h
        lo, hi = -80.0, 0.0
        x = lambda db: (min(max(db, lo), hi) - lo) / (hi - lo) * W
        c.delete("all")
        on = info["db"] >= info["gate"]
        c.create_rectangle(0, 0, x(info["db"]), H, fill=SHAPE_COLORS.get(self.mic.shape, "#888") if on else "#4a4a4a",
                           width=0)
        gx = x(info["gate"])
        c.create_line(gx, 0, gx, H, fill="#fff", width=2)
        c.create_text(gx + 4, H / 2, text="gate", anchor="w", fill="#ccc", font=self.font)

    # ---- settings
    def _load_config(self):
        try:
            with open(CONFIG_PATH) as f:
                d = json.load(f)
        except Exception:
            return
        for v, p in d.get("images", {}).items():
            if v in self.paths and p:
                self.paths[v] = p
        for v, c in d.get("centroids", {}).items():
            if v in self.an.centroids:
                self.an.centroids[v] = c
        self.sens.set(d.get("sensitivity", 12.0)); self.an.sensitivity = self.sens.get()
        self.smooth.set(d.get("smoothing", 4))
        self.green_bg.set(d.get("green", False))
        self.show_caption.set(d.get("caption", False))
        self.saved_device = d.get("device")

    def _save_config(self):
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with open(CONFIG_PATH, "w") as f:
                json.dump({"images": self.paths, "centroids": self.an.centroids,
                           "sensitivity": self.sens.get(), "smoothing": int(round(self.smooth.get())),
                           "green": self.green_bg.get(), "caption": self.show_caption.get(),
                           "device": self._target()}, f, indent=2)
        except Exception:
            pass

    def quit(self):
        self._save_config()
        self.stop_mic()
        self.root.destroy()


if __name__ == "__main__":
    _migrate_config()
    root = tk.Tk(className="Caerulea")
    try:
        ttk.Style().theme_use("clam")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()
