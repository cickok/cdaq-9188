#!/usr/bin/env python3
"""Add (if needed) and reserve the cDAQ-9188. Safe to run repeatedly (boot service / before acquisitions)."""
import sys, time
from nidaqmx.system import System, Device
from nidaqmx.errors import DaqError
IP = sys.argv[1] if len(sys.argv) > 1 else "192.168.21.2"
for attempt in range(30):
    try:
        devs = [d for d in System.local().devices if d.product_type.startswith("cDAQ-9188")]
        d = devs[0] if devs else Device.add_network_device(IP, attempt_reservation=False, timeout=10)
        d.reserve_network_device(override_reservation=True)
        mods = [f"{m.name}={m.product_type}" for m in System.local().devices if m.name.startswith(d.name + "Mod")]
        print("reserved", d.name, mods, flush=True); sys.exit(0)
    except DaqError as e:
        print("attempt", attempt, e.error_code, str(e).splitlines()[0], flush=True); time.sleep(5)
sys.exit(1)
