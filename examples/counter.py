#!/usr/bin/env python3
"""Counters through the NI 9401: count edges, measure frequency, generate a PWM / pulse train.

The cDAQ-9188 has four 32-bit counters (ctr0-ctr3) in the chassis. Their inputs and outputs are wired
to the lines of a 9401, which DAQmx calls PFI0-PFI7 (PFI n = line n). As with plain DIO, each group
of four lines (0-3, 4-7) is all-input or all-output. These commands default to inputs on PFI0 and
outputs on PFI4.

Usage:
  counter.py count [--term PFI0]               count rising edges, print total and rate every second
  counter.py freq  [--term PFI0]               measure the frequency of a signal (>= ~10 Hz)
  counter.py pwm   [--term PFI4] [--hz 1000] [--duty 0.25]   output a PWM signal until Ctrl+C
  counter.py selftest [--wire]                 generates 1 kHz and measures it, internally (no wiring)
                                               or with --wire through a wire PFI4 -> PFI0

Counters run in hardware, so edges are never missed by the network or by Python;
up to about 20 MHz in, 10 MHz out (TTL, 0 / 5 V).
"""
import argparse, time
import nidaqmx
from nidaqmx.constants import AcquisitionType, Edge, FrequencyUnits, TaskMode
from nidaqmx.types import CtrFreq
from nidaqmx.system import System


def find_module(product_type):
    for d in System.local().devices:
        if d.product_type == product_type:
            return d.name
    raise LookupError(f"no {product_type} found; is the chassis reserved? (nilsdev --verbose)")


MOD = None


def term(name):
    return f"/{MOD}/{name}"


def count_task(t, pfi):
    ch = t.ci_channels.add_ci_count_edges_chan(f"{MOD}/ctr0", edge=Edge.RISING, initial_count=0)
    ch.ci_count_edges_term = term(pfi)
    return ch


def freq_task(t, pfi, lo=10, hi=1e6):
    ch = t.ci_channels.add_ci_freq_chan(f"{MOD}/ctr1", min_val=lo, max_val=hi, units=FrequencyUnits.HZ,
                                        edge=Edge.RISING)
    ch.ci_freq_term = term(pfi)
    return ch


def pwm_task(t, pfi, hz, duty):
    ch = t.co_channels.add_co_pulse_chan_freq(f"{MOD}/ctr2", freq=hz, duty_cycle=duty)
    ch.co_pulse_term = term(pfi)
    t.timing.cfg_implicit_timing(sample_mode=AcquisitionType.CONTINUOUS)
    return ch


def cmd_count(args):
    with nidaqmx.Task() as t:
        count_task(t, args.term)
        t.start()
        print(f"counting rising edges on {MOD}/{args.term}, Ctrl+C stops")
        last, t0 = 0, time.time()
        try:
            while True:
                time.sleep(1)
                c = int(t.read())
                print(f"{time.time() - t0:7.1f} s   total {c:>12d}   {c - last:>10d} /s")
                last = c
        except KeyboardInterrupt:
            pass


def cmd_freq(args):
    with nidaqmx.Task() as t:
        freq_task(t, args.term)
        print(f"frequency on {MOD}/{args.term} (on-demand, each read waits for one period), Ctrl+C stops")
        try:
            while True:
                print(f"{t.read(timeout=2):12.3f} Hz")
                time.sleep(0.5)
        except nidaqmx.errors.DaqError as e:
            if e.error_code == -200474:  # timeout: no signal
                print("no signal (timeout)")
            else:
                raise
        except KeyboardInterrupt:
            pass


def cmd_pwm(args):
    with nidaqmx.Task() as t:
        ch = pwm_task(t, args.term, args.hz, args.duty)
        t.start()
        print(f"PWM on {MOD}/{args.term}: {args.hz:g} Hz, duty {args.duty:.0%}. "
              f"Type a new duty (0.01-0.99) and Enter, Ctrl+C stops")
        try:
            while True:
                line = input()
                try:
                    d = float(line)
                except ValueError:
                    continue
                # duty cycle can be changed while the task runs
                t.write(CtrFreq(freq=args.hz, duty_cycle=d))
                print(f"duty {d:.0%}")
        except (KeyboardInterrupt, EOFError):
            pass


def cmd_selftest(args):
    """Generate 1 kHz on ctr2 and measure it with ctr0 (edge count) and ctr1 (frequency).

    Default: the counters listen to ctr2's internal output inside the chassis, so no wiring is needed.
    --wire: they listen on PFI0 instead, which tests the 9401 lines too (wire line4 -> line0).
    """
    chassis = MOD[:MOD.rfind("Mod")]
    src = "PFI0" if args.wire else None
    with nidaqmx.Task() as gen, nidaqmx.Task() as cnt, nidaqmx.Task() as fr:
        pwm_task(gen, "PFI4", 1000, 0.5)
        ch = count_task(cnt, src or "PFI0")
        fch = freq_task(fr, src or "PFI0", 100, 10000)
        if not src:
            # internal signals are chassis terminals: /cDAQ9188-<serial>/Ctr2InternalOutput
            ch.ci_count_edges_term = fch.ci_freq_term = f"/{chassis}/Ctr2InternalOutput"
        # Reserve every task before starting any: the 9401 can only be (re)configured while
        # no other task uses it, otherwise the second start fails with -201133.
        for t in (gen, cnt, fr):
            t.control(TaskMode.TASK_RESERVE)
        gen.start(); cnt.start()
        time.sleep(1.0)
        c = int(cnt.read())
        try:
            f = fr.read(timeout=2)
        except nidaqmx.errors.DaqError:
            f = 0.0
        how = "PFI4 -> PFI0 wire" if src else "internal route"
        print(f"{how}: edges in ~1 s: {c}   measured frequency: {f:.2f} Hz (expected ~1000 / 1000.00)")
        if 990 < f < 1010:
            print("selftest OK")
        else:
            print("selftest FAILED" + (": is PFI4 (line4) wired to PFI0 (line0)?" if src else ""))


def main():
    global MOD
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("count"); p.add_argument("--term", default="PFI0")
    p = sub.add_parser("freq"); p.add_argument("--term", default="PFI0")
    p = sub.add_parser("pwm"); p.add_argument("--term", default="PFI4")
    p.add_argument("--hz", type=float, default=1000); p.add_argument("--duty", type=float, default=0.25)
    p = sub.add_parser("selftest")
    p.add_argument("--wire", action="store_true", help="measure on PFI0 (wire line4 -> line0) instead of internally")
    args = ap.parse_args()
    MOD = find_module("NI 9401")
    globals()["cmd_" + args.cmd](args)


if __name__ == "__main__":
    main()
