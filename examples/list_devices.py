#!/usr/bin/env python3
"""List the NI-DAQmx devices this PC sees: the chassis, its modules and their AI channels."""
from nidaqmx.system import System

s = System.local()
print("NI-DAQmx driver", s.driver_version)
for d in s.devices:
    print(f"{d.name:24s} {d.product_type:12s} SN={d.serial_num:X}")
    try:
        chans = list(d.ai_physical_chans.channel_names)
        if chans:
            print("    AI:", ", ".join(chans))
    except Exception:
        pass
