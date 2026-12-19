#!/usr/bin/env python3
"""NI 9401: eight 5 V TTL digital lines, each usable as input or output.

Direction is chosen per group of four ("nibble"): lines 0-3 together and lines 4-7 together.
DAQmx sets it from the task that uses the lines: a DI task makes them inputs, a DO task outputs.
One nibble can't mix inputs and outputs, so the commands below use lines 0-3 as outputs and
lines 4-7 as inputs when they need both.

Usage:
  dio.py read                    read all 8 lines once (makes them all inputs)
  dio.py write 0=1 3=1           drive lines 0 and 3 high, lines 1 and 2 low (lines 0-3 become outputs)
  dio.py watch [--rate 1000]     hardware-timed sampling of lines 0-7, prints every edge with its time
  dio.py loopback                wire line0->line4 ... line3->line7, then this checks all 16 patterns
  dio.py blink 0 [--hz 2]        toggle line 0 until Ctrl+C

Levels: output 0 / 5 V (TTL, max ±30 mA per line, don't drive a relay coil directly).
Input low < 0.8 V, high > 2.0 V, 5 V max. An unconnected input reads high or low at random.
"""
import argparse, sys, time
import numpy as np
import nidaqmx
from nidaqmx.constants import AcquisitionType, LineGrouping
from nidaqmx.stream_readers import DigitalSingleChannelReader
from nidaqmx.system import System


def find_module(product_type):
    for d in System.local().devices:
        if d.product_type == product_type:
            return d.name
    raise LookupError(f"no {product_type} found; is the chassis reserved? (nilsdev --verbose)")


MOD = None


def lines(a, b):
    return f"{MOD}/port0/line{a}:{b}"


def bits(states):
    return " ".join(f"{i}:{int(s)}" for i, s in enumerate(states))


def cmd_read(args):
    with nidaqmx.Task() as t:
        t.di_channels.add_di_chan(lines(0, 7), line_grouping=LineGrouping.CHAN_PER_LINE)
        print(bits(t.read()))


def cmd_write(args):
    s = [False] * 4
    for item in args.set:
        k, _, v = item.partition("=")
        i = int(k)
        if not 0 <= i <= 3:
            sys.exit("write uses lines 0-3 (one nibble); lines 4-7 are the input nibble in these examples")
        s[i] = v.lower() in ("1", "on", "high", "true")
    with nidaqmx.Task() as t:
        t.do_channels.add_do_chan(lines(0, 3), line_grouping=LineGrouping.CHAN_PER_LINE)
        t.write(s)
    print("lines 0-3 =", bits(s), "(they keep this level after the script ends)")


def cmd_watch(args):
    """Continuous, hardware-timed DI: the chassis samples all 8 lines at --rate, we look for changes.

    The whole port is read as one 8-bit number per sample, so a block of samples is just a uint32 array.
    """
    rate = args.rate
    block = max(1, int(rate / 10))
    with nidaqmx.Task() as t:
        t.di_channels.add_di_chan(f"{MOD}/port0", line_grouping=LineGrouping.CHAN_FOR_ALL_LINES)
        t.timing.cfg_samp_clk_timing(rate, sample_mode=AcquisitionType.CONTINUOUS, samps_per_chan=int(rate * 5))
        reader = DigitalSingleChannelReader(t.in_stream)
        buf = np.zeros(block, dtype=np.uint32)
        t.start()
        n, prev = 0, None
        print(f"sampling {MOD}/port0 at {rate:g} S/s, Ctrl+C stops")
        try:
            while True:
                reader.read_many_sample_port_uint32(buf, block, timeout=10)
                if prev is None:
                    prev = int(buf[0])
                    print(f"{0:10.4f} s  start  {prev:08b}  (bit 7 ... bit 0)")
                seq = np.concatenate(([prev], buf))
                for k in np.nonzero(np.diff(seq.astype(np.int64)))[0]:
                    old, new = int(seq[k]), int(seq[k + 1])
                    ch = old ^ new
                    desc = ", ".join(f"line{b} {'↑' if new >> b & 1 else '↓'}" for b in range(8) if ch >> b & 1)
                    print(f"{(n + k) / rate:10.4f} s  {new:08b}  {desc}")
                prev = int(buf[-1])
                n += block
        except KeyboardInterrupt:
            pass


def cmd_loopback(args):
    with nidaqmx.Task() as do, nidaqmx.Task() as di:
        do.do_channels.add_do_chan(lines(0, 3), line_grouping=LineGrouping.CHAN_PER_LINE)
        di.di_channels.add_di_chan(lines(4, 7), line_grouping=LineGrouping.CHAN_PER_LINE)
        bad = 0
        for pattern in range(16):
            out = [bool(pattern >> b & 1) for b in range(4)]
            do.write(out)
            time.sleep(0.01)
            got = di.read()
            ok = got == out
            bad += not ok
            print(f"out {pattern:04b}  in {''.join(str(int(x)) for x in reversed(got))}  {'ok' if ok else 'MISMATCH'}")
        do.write([False] * 4)
    print("loopback OK" if not bad else f"{bad} mismatches: check the wires line0->4, 1->5, 2->6, 3->7")


def cmd_blink(args):
    if not 0 <= args.line <= 3:
        sys.exit("blink uses lines 0-3")
    with nidaqmx.Task() as t:
        t.do_channels.add_do_chan(f"{MOD}/port0/line{args.line}")
        state = False
        try:
            while True:
                state = not state
                t.write(state)
                time.sleep(0.5 / args.hz)
        except KeyboardInterrupt:
            t.write(False)


def main():
    global MOD
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("read")
    p = sub.add_parser("write"); p.add_argument("set", nargs="+", metavar="LINE=0|1")
    p = sub.add_parser("watch"); p.add_argument("--rate", type=float, default=1000)
    sub.add_parser("loopback")
    p = sub.add_parser("blink"); p.add_argument("line", type=int); p.add_argument("--hz", type=float, default=2)
    args = ap.parse_args()
    MOD = find_module("NI 9401")
    globals()["cmd_" + args.cmd](args)


if __name__ == "__main__":
    main()
