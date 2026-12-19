#!/usr/bin/env python3
"""NI 9482: four electromechanical relays (SPST, normally open, up to 250 VAC / 60 VDC, 1.5 A).

Software timed: every write switches the relays immediately. A relay keeps its state after the
script ends, until it is written again or the chassis loses power (then all open).

Usage:
  relays.py                      show the state of all relays
  relays.py 0=on 2=off           switch relay 0 on and relay 2 off (others unchanged)
  relays.py all=off              open every relay
  relays.py --pulse 1 0.5        close relay 1 for 0.5 s, then open it again
  relays.py --cycle 2            switch each relay on, then off, in turn (wiring test), 2 s per step

Relays are mechanical: don't switch them faster than a few times per second (the driver limits a
hardware-timed task to 25 Hz anyway), and add a snubber or diode across inductive loads.
"""
import argparse, sys, time
import nidaqmx
from nidaqmx.constants import LineGrouping
from nidaqmx.system import System

N = 4


def find_module(product_type):
    for d in System.local().devices:
        if d.product_type == product_type:
            return d.name
    raise LookupError(f"no {product_type} found; is the chassis reserved? (nilsdev --verbose)")


class Relays:
    """The NI 9482 as a list of four booleans. Use it with `with Relays() as r:`."""

    def __init__(self, module=None):
        self.module = module or find_module("NI 9482")
        self.task = nidaqmx.Task()
        # one channel per line, so write() takes a list of N booleans
        self.task.do_channels.add_do_chan(f"{self.module}/port0/line0:{N - 1}",
                                          line_grouping=LineGrouping.CHAN_PER_LINE)

    def state(self):
        """Read back what the relays are switched to now (reading an output task returns its state)."""
        return list(self.task.read())

    def write(self, states):
        self.task.write([bool(s) for s in states])

    def set(self, index, on):
        s = self.state()
        s[index] = bool(on)
        self.write(s)

    def all_off(self):
        self.write([False] * N)

    def pulse(self, index, seconds):
        self.set(index, True)
        try:
            time.sleep(seconds)
        finally:
            self.set(index, False)

    def close(self):
        self.task.close()        # the relays stay as they are

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def show(states):
    print("  ".join(f"relay{i}: {'ON ' if s else 'off'}" for i, s in enumerate(states)))


def parse_on(v):
    v = v.lower()
    if v in ("1", "on", "true", "close", "closed"):
        return True
    if v in ("0", "off", "false", "open"):
        return False
    raise ValueError(f"bad state {v!r}; use on/off")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("set", nargs="*", metavar="N=on|off", help="relay index (0-3) or 'all', = on/off")
    ap.add_argument("--pulse", nargs=2, metavar=("N", "SECONDS"), help="close relay N for SECONDS")
    ap.add_argument("--cycle", type=float, metavar="SECONDS", help="switch each relay on/off in turn")
    args = ap.parse_args()

    with Relays() as r:
        print(r.module, "(NI 9482)")
        try:
            if args.set:
                s = r.state()
                for item in args.set:
                    k, _, v = item.partition("=")
                    if k == "all":
                        s = [parse_on(v)] * N
                    else:
                        s[int(k)] = parse_on(v)
                r.write(s)
            if args.pulse:
                i, sec = int(args.pulse[0]), float(args.pulse[1])
                print(f"pulse relay{i} for {sec:g} s")
                r.pulse(i, sec)
            if args.cycle:
                for i in range(N):
                    r.set(i, True); show(r.state()); time.sleep(args.cycle)
                    r.set(i, False); show(r.state()); time.sleep(args.cycle / 2)
        except (ValueError, IndexError) as e:
            sys.exit(f"error: {e}")
        except KeyboardInterrupt:
            r.all_off()
            print("interrupted: all relays off")
        show(r.state())


if __name__ == "__main__":
    main()
