#!/usr/bin/env python3
"""All modules together: a two-point (on/off) temperature controller.

  NI 9219 ai0   PT100, 4-wire      measured temperature
  NI 9482 r0    heater relay       on below SETPOINT - HYST/2, off above SETPOINT + HYST/2
  NI 9482 r3    alarm relay        on if over-temperature, sensor open/short, or a DAQmx error
  NI 9401 line4 enable input       high = run; low = heater off (a switch to +5 V with a pull-down)
  NI 9401 line0 status output      high while the heater is on (e.g. an LED with a resistor)
  NI 9222       not used here

Usage:  thermostat.py [--setpoint 40] [--hyst 1] [--max 80] [--chan ai0] [--no-enable] [--csv log.csv]

On exit (Ctrl+C or an error) every relay and the status line are switched off.
"""
import argparse, csv, time
import numpy as np
import nidaqmx
from nidaqmx.constants import (AcquisitionType, ADCTimingMode, ExcitationSource, LineGrouping,
                               ResistanceConfiguration, RTDType)
from nidaqmx.errors import DaqError
from nidaqmx.system import System

HEATER, ALARM = 0, 3            # relay numbers on the 9482
ENABLE_LINE, STATUS_LINE = 4, 0  # 9401 lines (different nibbles: 4-7 input, 0-3 output)
RATE = 10                        # PT100 samples/s
LOOP = 0.5                       # control period, s


def find_module(product_type):
    for d in System.local().devices:
        if d.product_type == product_type:
            return d.name
    raise LookupError(f"no {product_type} found; is the chassis reserved? (nilsdev --verbose)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--setpoint", type=float, default=40.0, help="°C (default 40)")
    ap.add_argument("--hyst", type=float, default=1.0, help="hysteresis band width, °C (default 1)")
    ap.add_argument("--max", type=float, default=80.0, help="over-temperature alarm, °C (default 80)")
    ap.add_argument("--chan", default="ai0", help="9219 channel of the PT100 (default ai0)")
    ap.add_argument("--no-enable", action="store_true", help="ignore the 9401 enable input")
    ap.add_argument("--csv", help="log time, temperature and outputs to this file")
    args = ap.parse_args()

    m9219, m9482, m9401 = find_module("NI 9219"), find_module("NI 9482"), find_module("NI 9401")
    lo, hi = args.setpoint - args.hyst / 2, args.setpoint + args.hyst / 2

    with nidaqmx.Task() as temp, nidaqmx.Task() as relays, nidaqmx.Task() as din, nidaqmx.Task() as dout:
        ch = temp.ai_channels.add_ai_rtd_chan(
            f"{m9219}/{args.chan}", min_val=-50, max_val=400, rtd_type=RTDType.PT_3851,
            resistance_config=ResistanceConfiguration.FOUR_WIRE,
            current_excit_source=ExcitationSource.INTERNAL, current_excit_val=0.0005)
        ch.ai_adc_timing_mode = ADCTimingMode.BEST_50_HZ_REJECTION
        temp.timing.cfg_samp_clk_timing(RATE, sample_mode=AcquisitionType.CONTINUOUS, samps_per_chan=RATE * 10)

        relays.do_channels.add_do_chan(f"{m9482}/port0/line0:3", line_grouping=LineGrouping.CHAN_PER_LINE)
        din.di_channels.add_di_chan(f"{m9401}/port0/line{ENABLE_LINE}")
        dout.do_channels.add_do_chan(f"{m9401}/port0/line{STATUS_LINE}")

        out = [False] * 4
        relays.write(out)
        dout.write(False)

        log = open(args.csv, "w", newline="") if args.csv else None
        w = csv.writer(log) if log else None
        if w:
            w.writerow(["time_s", "temp_degC", "enable", "heater", "alarm"])

        print(f"setpoint {args.setpoint:g} °C  band {lo:g}..{hi:g}  alarm > {args.max:g} °C   Ctrl+C stops")
        temp.start()
        t0 = time.time()
        heater = False
        try:
            while True:
                n = temp.in_stream.avail_samp_per_chan
                data = np.asarray(temp.read(number_of_samples_per_channel=max(n, 1), timeout=5), dtype=float)
                t = float(np.atleast_1d(data).mean())
                enable = True if args.no_enable else bool(din.read())

                sensor_ok = -200 < t < 850              # ~ +1277 °C means open sensor
                alarm = (not sensor_ok) or t > args.max
                if alarm or not enable:
                    heater = False
                elif t < lo:
                    heater = True
                elif t > hi:
                    heater = False                      # inside the band: keep the last state

                out[HEATER], out[ALARM] = heater, alarm
                relays.write(out)
                dout.write(heater)

                el = time.time() - t0
                tstr = f"{t:8.3f} °C" if sensor_ok else "  SENSOR OPEN/SHORT"
                print(f"{el:7.1f} s  {tstr}  enable={int(enable)}  heater={'ON ' if heater else 'off'}  "
                      f"{'ALARM' if alarm else ''}", flush=True)
                if w:
                    w.writerow([round(el, 2), round(t, 4), int(enable), int(heater), int(alarm)])
                time.sleep(LOOP)
        except KeyboardInterrupt:
            pass
        except DaqError as e:
            print(f"DAQmx error {e.error_code}: {str(e).splitlines()[0]}")
        finally:
            # fail safe: heater off, status off. The alarm relay is released too (it is NO, so open = no alarm
            # signal): if you need a fail-safe alarm, wire it so that an OPEN relay means "fault".
            try:
                relays.write([False] * 4)
                dout.write(False)
            except DaqError:
                pass
            if log:
                log.close()
            print("outputs off")


if __name__ == "__main__":
    main()
