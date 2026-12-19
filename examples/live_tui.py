#!/usr/bin/env python3
"""Live TUI: continuously read every AI channel of every module in the cDAQ chassis.

Each module gets its own continuous hardware-timed task (modules may run at different rates).
Per channel it shows: last value, mean / RMS / std over the last display window, running min/max,
a bar for the value inside the +-range, and a sparkline of recent window means.

A 9219 channel given with --pt100 is read as a 4-wire PT100 and shown in °C instead of volts.
Digital modules (NI 9482 relays, NI 9401 DIO) have no analog inputs and are listed only by name.

Usage:  /opt/cdaq/venv/bin/python live_tui.py [--rate 9222=1000] [--rate 9219=50] [--range 10] [--fps 10]
                                              [--pt100 ai0]
Keys:   q quit   p pause/resume display   r reset min/max   space clear history
"""
import argparse, collections, curses, locale, time
import numpy as np
import nidaqmx
from nidaqmx.constants import (AcquisitionType, ExcitationSource, ResistanceConfiguration,
                               RTDType)
from nidaqmx.errors import DaqError
from nidaqmx.stream_readers import AnalogMultiChannelReader
from nidaqmx.system import System

DEFAULT_RATES = {"NI 9222": 1000.0, "NI 9219": 50.0}  # S/s per channel
SPARK = " ▁▂▃▄▅▆▇█"
HIST = 200
PT100_BAR = 100.0  # °C at the end of the bar


class Module:
    def __init__(self, dev, rate, vrange, pt100=()):
        self.name, self.ptype = dev.name, dev.product_type
        self.chans = list(dev.ai_physical_chans.channel_names)
        # channels read as PT100 (only on the 9219)
        self.rtd = [self.ptype == "NI 9219" and ch.split("/")[-1] in pt100 for ch in self.chans]
        self.units = ["°C" if r else "V" for r in self.rtd]
        self.brange = [PT100_BAR if r else vrange for r in self.rtd]
        self.rate, self.vrange = rate, vrange
        self.task = None
        self.error = ""
        self.total = 0
        self.restarts = 0
        self.reset_stats()
        self.hist = [collections.deque(maxlen=HIST) for _ in self.chans]

    def reset_stats(self):
        self.vmin = np.full(len(self.chans), np.inf)
        self.vmax = np.full(len(self.chans), -np.inf)

    def start(self):
        self.stop()
        t = nidaqmx.Task()
        try:
            for ch, rtd in zip(self.chans, self.rtd):
                if rtd:
                    # (no ADC timing mode here: on the 9219 it must be the same for every channel of a task)
                    t.ai_channels.add_ai_rtd_chan(
                        ch, min_val=-50, max_val=400, rtd_type=RTDType.PT_3851,
                        resistance_config=ResistanceConfiguration.FOUR_WIRE,
                        current_excit_source=ExcitationSource.INTERNAL, current_excit_val=0.0005)
                else:
                    t.ai_channels.add_ai_voltage_chan(ch, min_val=-self.vrange, max_val=self.vrange)
            # buffer = 5 s of data so display hiccups never overflow
            t.timing.cfg_samp_clk_timing(self.rate, sample_mode=AcquisitionType.CONTINUOUS,
                                         samps_per_chan=max(int(self.rate * 5), 100))
            t.start()
        except Exception:
            t.close()
            raise
        self.task = t
        self.reader = AnalogMultiChannelReader(t.in_stream)
        self.error = ""

    def stop(self):
        if self.task is not None:
            try:
                self.task.close()
            except Exception:
                pass
            self.task = None

    def read(self):
        """Return array (nchan, n) of newly available samples, or None."""
        if self.task is None:
            return None
        n = self.task.in_stream.avail_samp_per_chan
        if n == 0:
            return None
        buf = np.empty((len(self.chans), n))
        got = self.reader.read_many_sample(buf, n, timeout=2.0)
        self.total += got
        return buf[:, :got]


def sparkline(vals, width):
    v = np.asarray(list(vals)[-width:])
    if v.size == 0:
        return ""
    lo, hi = v.min(), v.max()
    if hi - lo < 1e-12:
        return SPARK[4] * v.size
    idx = np.clip(((v - lo) / (hi - lo) * (len(SPARK) - 2)).astype(int) + 1, 1, len(SPARK) - 1)
    return "".join(SPARK[i] for i in idx)


def bar(val, vrange, width):
    """Centered bar: zero in the middle, fills left for negative, right for positive."""
    if width < 3:
        return ""
    half = width // 2
    frac = max(-1.0, min(1.0, val / vrange))
    n = int(round(abs(frac) * half))
    cells = [" "] * width
    cells[half] = "│"
    if frac >= 0:
        for i in range(half + 1, min(width, half + 1 + n)):
            cells[i] = "█"
    else:
        for i in range(max(0, half - n), half):
            cells[i] = "█"
    return "".join(cells)


def fmt(v):
    return "    --    " if not np.isfinite(v) else f"{v:+10.5f}"


def main(scr, args):
    curses.curs_set(0)
    scr.nodelay(True)
    curses.start_color()
    curses.use_default_colors()
    curses.init_pair(1, curses.COLOR_CYAN, -1)    # headers
    curses.init_pair(2, curses.COLOR_GREEN, -1)   # bars
    curses.init_pair(3, curses.COLOR_RED, -1)     # errors / clipping
    curses.init_pair(4, curses.COLOR_YELLOW, -1)  # sparkline

    rates = dict(DEFAULT_RATES)
    for r in args.rate:
        k, v = r.split("=")
        rates[k if k.startswith("NI ") else f"NI {k}"] = float(v)

    chassis = None
    mods, others = [], []
    for d in System.local().devices:
        if d.product_type.startswith("cDAQ"):
            chassis = d
            continue
        try:
            if not list(d.ai_physical_chans.channel_names):
                others.append(f"Mod{d.name.rsplit('Mod', 1)[-1]} {d.product_type}")
                continue
        except DaqError:
            continue
        mods.append(Module(d, rates.get(d.product_type, 100.0), args.range, set(args.pt100)))
    if not mods:
        raise SystemExit("No modules with AI channels found (is the chassis reserved?)")

    for m in mods:
        try:
            m.start()
        except DaqError as e:
            m.error = str(e).splitlines()[0]

    paused = False
    win = {m.name: np.zeros((len(m.chans), 0)) for m in mods}
    last_retry = time.time()
    t0 = time.time()
    period = 1.0 / args.fps

    try:
        while True:
            tick = time.time()
            key = scr.getch()
            if key in (ord("q"), ord("Q"), 27):
                break
            elif key in (ord("p"), ord("P")):
                paused = not paused
            elif key in (ord("r"), ord("R")):
                for m in mods:
                    m.reset_stats()
            elif key == ord(" "):
                for m in mods:
                    for h in m.hist:
                        h.clear()

            # --- acquire ---
            for m in mods:
                try:
                    data = m.read()
                except DaqError as e:
                    m.error = f"{e.error_code}: {str(e).splitlines()[0]}"
                    m.stop()
                    data = None
                if data is not None and data.shape[1]:
                    win[m.name] = data
                    m.vmin = np.minimum(m.vmin, data.min(axis=1))
                    m.vmax = np.maximum(m.vmax, data.max(axis=1))
                    if not paused:
                        for i, h in enumerate(m.hist):
                            h.append(float(data[i].mean()))
            # restart failed tasks every 3 s
            if time.time() - last_retry > 3:
                last_retry = time.time()
                for m in mods:
                    if m.task is None:
                        try:
                            m.start()
                            m.restarts += 1
                        except DaqError as e:
                            m.error = f"{e.error_code}: {str(e).splitlines()[0]}"

            # --- draw ---
            if not paused:
                draw(scr, chassis, mods, win, time.time() - t0, others)
            else:
                h, w = scr.getmaxyx()
                try:
                    scr.addstr(0, max(0, w - 10), " PAUSED ", curses.A_REVERSE)
                except curses.error:
                    pass
                scr.refresh()

            time.sleep(max(0.0, period - (time.time() - tick)))
    finally:
        for m in mods:
            m.stop()


def draw(scr, chassis, mods, win, elapsed, others=()):
    scr.erase()
    H, W = scr.getmaxyx()

    def put(y, x, s, attr=0):
        if 0 <= y < H and x < W:
            try:
                scr.addstr(y, x, s[: max(0, W - x - 1)], attr)
            except curses.error:
                pass

    title = f" cDAQ live  {chassis.name if chassis else ''} ({chassis.product_type if chassis else '?'})"
    put(0, 0, title.ljust(W - 1), curses.A_REVERSE | curses.A_BOLD)
    put(0, max(0, W - 24), f" up {int(elapsed)//60:02d}:{int(elapsed)%60:02d} ", curses.A_REVERSE)

    fixed = 9 + 10 * 6 + 7  # name + unit + 6 number cols + spacing
    rest = max(0, W - fixed - 2)
    bw = max(0, min(31, rest // 2)) | 1  # odd width so zero sits in the middle
    sw = max(0, rest - bw - 2)

    y = 2
    for m in mods:
        status = "RUN" if m.task is not None else "ERR"
        put(y, 0, f"{m.name}  {m.ptype}  {m.rate:g} S/s/ch  ±{m.vrange:g} V  "
                  f"[{status}]  samples/ch {m.total}  restarts {m.restarts}", curses.color_pair(1) | curses.A_BOLD)
        y += 1
        if m.error:
            put(y, 2, m.error, curses.color_pair(3))
            y += 1
        hdr = f"{'ch':<5} {'':<2} {'last':>10} {'mean':>10} {'rms':>10} {'std':>10} {'min':>10} {'max':>10}  "
        put(y, 0, hdr + "bar".center(bw) + "  " + "trend (window means)"[:sw], curses.A_DIM)
        y += 1
        d = win[m.name]
        for i, ch in enumerate(m.chans):
            if d.shape[1]:
                row = d[i]
                last, mean = row[-1], row.mean()
                rms, std = np.sqrt(np.mean(row ** 2)), row.std()
            else:
                last = mean = rms = std = np.nan
            label = ch.split("/")[-1]
            line = (f"{label:<5} {m.units[i]:<2} {fmt(last)} {fmt(mean)} {fmt(rms)} {fmt(std)} "
                    f"{fmt(m.vmin[i])} {fmt(m.vmax[i])}  ")
            put(y, 0, line)
            x = len(line)
            if bw and np.isfinite(last):
                clip = abs(last) >= 0.98 * m.brange[i]
                put(y, x, bar(last, m.brange[i], bw), curses.color_pair(3 if clip else 2))
            if sw:
                put(y, x + bw + 2, sparkline(m.hist[i], sw), curses.color_pair(4))
            y += 1
        y += 1

    if others:
        put(y, 0, "no analog inputs: " + ",  ".join(others), curses.A_DIM)

    put(H - 1, 0, " q quit   p pause   r reset min/max   space clear trend ".ljust(W - 1), curses.A_REVERSE)
    scr.refresh()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rate", action="append", default=[], metavar="TYPE=S/s",
                    help="per-module sample rate, e.g. --rate 9222=5000 (defaults: 9222=1000, 9219=50)")
    ap.add_argument("--range", type=float, default=10.0, help="input range ± volts (default 10)")
    ap.add_argument("--fps", type=float, default=10.0, help="display refresh rate (default 10)")
    ap.add_argument("--pt100", action="append", default=[], metavar="CHAN",
                    help="read this NI 9219 channel as a 4-wire PT100 in °C, e.g. --pt100 ai0 (repeatable)")
    args = ap.parse_args()
    locale.setlocale(locale.LC_ALL, "")
    curses.wrapper(main, args)
