#!/usr/bin/env python3
"""List the NI-DAQmx devices this PC sees: the chassis, its modules and their channels
(analog in, digital in/out, counters)."""
from nidaqmx.system import System


def names(collection):
    try:
        return list(collection.channel_names)
    except Exception:
        return []


def short(chans):
    """'Mod4/port0/line0', ... -> 'port0/line0:7' style, for readability."""
    if len(chans) <= 2:
        return ", ".join(c.split("/", 1)[1] for c in chans)
    first, last = chans[0].split("/", 1)[1], chans[-1].rsplit("/", 1)[1]
    return f"{first} … {last}  ({len(chans)})"


s = System.local()
print("NI-DAQmx driver", s.driver_version)
for d in s.devices:
    print(f"{d.name:24s} {d.product_type:12s} SN={d.serial_num:X}")
    for label, attr in [("AI", "ai_physical_chans"), ("DI", "di_lines"), ("DO", "do_lines"),
                        ("CI", "ci_physical_chans"), ("CO", "co_physical_chans")]:
        chans = names(getattr(d, attr))
        if chans:
            print(f"    {label}: {short(chans)}")
