#!/usr/bin/env python3
"""Continuous streaming: NI 9222 (fast) and NI 9219 (slow) at the same time.

Usage: stream.py [seconds=60] [9222 rate S/s=100000]
"""
import sys, time
import numpy as np
import nidaqmx
from nidaqmx.constants import AcquisitionType
from nidaqmx.stream_readers import AnalogMultiChannelReader
from nidaqmx.system import System

DUR = float(sys.argv[1]) if len(sys.argv) > 1 else 60
FAST = float(sys.argv[2]) if len(sys.argv) > 2 else 100000

mods = {d.product_type: d.name for d in System.local().devices}
m9222, m9219 = mods["NI 9222"], mods["NI 9219"]

with nidaqmx.Task() as fast, nidaqmx.Task() as slow:
    fast.ai_channels.add_ai_voltage_chan(f"{m9222}/ai0:3", min_val=-10, max_val=10)
    fast.timing.cfg_samp_clk_timing(FAST, sample_mode=AcquisitionType.CONTINUOUS, samps_per_chan=int(FAST * 4))
    slow.ai_channels.add_ai_voltage_chan(f"{m9219}/ai0:3", min_val=-10, max_val=10)
    slow.timing.cfg_samp_clk_timing(50, sample_mode=AcquisitionType.CONTINUOUS, samps_per_chan=500)

    rf, rs = AnalogMultiChannelReader(fast.in_stream), AnalogMultiChannelReader(slow.in_stream)
    bf, bs = np.zeros((4, int(FAST / 10))), np.zeros((4, 5))
    fast.start(); slow.start()
    t0 = time.time(); nf = ns = 0
    while time.time() - t0 < DUR:
        nf += rf.read_many_sample(bf, bf.shape[1], timeout=10)          # blocks ~0.1 s
        if slow.in_stream.avail_samp_per_chan >= 5:
            ns += rs.read_many_sample(bs, 5, timeout=10)
    el = time.time() - t0
    print(f"{el:.1f} s   9222: {nf} samples/ch ({nf / el:.0f} S/s/ch, expected {FAST:.0f})   "
          f"9219: {ns} samples/ch ({ns / el:.1f} S/s/ch)")
    print("last 9222 means:", np.round(bf.mean(axis=1), 4), "  last 9219:", np.round(bs.mean(axis=1), 6))
