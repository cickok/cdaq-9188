#!/usr/bin/env python3
"""Finite, hardware-timed read from every AI module; prints mean/std/min/max per channel."""
import time
import numpy as np
import nidaqmx
from nidaqmx.constants import AcquisitionType
from nidaqmx.system import System

RATES = {"NI 9222": 10000, "NI 9219": 50}  # S/s per channel; 100 for anything else

for dev in System.local().devices:
    chans = list(dev.ai_physical_chans.channel_names)
    if not chans:
        continue  # e.g. the chassis itself
    rate = RATES.get(dev.product_type, 100)
    n = rate  # one second of data
    with nidaqmx.Task() as t:
        t.ai_channels.add_ai_voltage_chan(", ".join(chans), min_val=-10, max_val=10)
        t.timing.cfg_samp_clk_timing(rate, sample_mode=AcquisitionType.FINITE, samps_per_chan=n)
        t0 = time.time()
        data = np.array(t.read(number_of_samples_per_channel=n, timeout=30)).reshape(-1, n)
        print(f"{dev.name} ({dev.product_type}): {n} samples/ch @ {rate} S/s in {time.time() - t0:.2f} s")
        for i, row in enumerate(data):
            print(f"   ai{i}: mean={row.mean():+.5f} V  std={row.std():.5f}  "
                  f"min={row.min():+.4f}  max={row.max():+.4f}")
