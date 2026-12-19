#!/usr/bin/env python3
"""PT100 temperature on the NI 9219 (4-wire RTD), continuous, hardware timed.

Prints temperature (°C) and sensor resistance (Ω) once per second, with min/max. Detects an open or
shorted sensor. Optionally logs every sample to a CSV file.

Wiring, 4-wire (per 9219 channel): one end of the PT100 to EX+ and HI, the other end to EX- and LO.
The EX pair carries the 500 µA excitation current; HI/LO sense the voltage at the sensor itself,
so the lead resistance cancels out.

Usage:  pt100.py [--chan ai0] [--chan ai1 ...] [--rate 10] [--seconds 0] [--csv temp.csv]
        [--adc 50hz|60hz|hires|fast] [--wires 4|2]
"""
import argparse, csv, sys, time
import numpy as np
import nidaqmx
from nidaqmx.constants import (AcquisitionType, ADCTimingMode, ExcitationSource, ResistanceConfiguration,
                               RTDType, TemperatureUnits)
from nidaqmx.errors import DaqError
from nidaqmx.stream_readers import AnalogMultiChannelReader
from nidaqmx.system import System

ADC = {"50hz": ADCTimingMode.BEST_50_HZ_REJECTION, "60hz": ADCTimingMode.BEST_60_HZ_REJECTION,
       "hires": ADCTimingMode.HIGH_RESOLUTION, "fast": ADCTimingMode.HIGH_SPEED}
EXCITATION = 0.0005            # A; the only value the 9219 accepts for a PT100 (1 mA is refused)
R0 = 100.0                     # Ω at 0 °C (PT100). Use 1000 for a PT1000


def find_module(product_type):
    for d in System.local().devices:
        if d.product_type == product_type:
            return d.name
    raise LookupError(f"no {product_type} found; is the chassis reserved? (nilsdev --verbose)")


def pt100_resistance(t, r0=R0):
    """Callendar-Van Dusen (IEC 60751, alpha 0.00385): temperature °C -> resistance Ω."""
    a, b, c = 3.9083e-3, -5.775e-7, -4.183e-12
    t = np.asarray(t, dtype=float)
    r = r0 * (1 + a * t + b * t ** 2)
    return np.where(t < 0, r + r0 * c * (t - 100) * t ** 3, r)


def sensor_state(t):
    """The 9219 returns its full-scale value (≈1050 Ω, ≈ +1277 °C) when the sensor is open."""
    if t > 850:
        return "OPEN (check wiring)"
    if t < -200:
        return "SHORT"
    return "ok"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--chan", action="append", help="9219 channel(s), e.g. ai0 (default ai0)")
    ap.add_argument("--rate", type=float, default=10, help="samples/s per channel (default 10)")
    ap.add_argument("--seconds", type=float, default=0, help="stop after this long (default: run until Ctrl+C)")
    ap.add_argument("--csv", help="log every sample to this CSV file")
    ap.add_argument("--adc", choices=ADC, default="50hz", help="9219 conversion mode (default 50hz rejection)")
    ap.add_argument("--wires", type=int, choices=(2, 4), default=4,
                    help="sensor wiring; the 9219 has no 3-wire mode (default 4)")
    args = ap.parse_args()
    chans = args.chan or ["ai0"]

    mod = find_module("NI 9219")
    phys = [f"{mod}/{c}" for c in chans]
    cfg = ResistanceConfiguration.FOUR_WIRE if args.wires == 4 else ResistanceConfiguration.TWO_WIRE

    with nidaqmx.Task() as task:
        for p in phys:
            ch = task.ai_channels.add_ai_rtd_chan(
                p, min_val=-50, max_val=400, units=TemperatureUnits.DEG_C,
                rtd_type=RTDType.PT_3851, resistance_config=cfg,
                current_excit_source=ExcitationSource.INTERNAL, current_excit_val=EXCITATION, r_0=R0)
            ch.ai_adc_timing_mode = ADC[args.adc]
        task.timing.cfg_samp_clk_timing(args.rate, sample_mode=AcquisitionType.CONTINUOUS,
                                        samps_per_chan=max(int(args.rate * 10), 100))
        reader = AnalogMultiChannelReader(task.in_stream)
        block = max(1, int(args.rate))                        # one second per printed line
        buf = np.zeros((len(phys), block))
        tmin = np.full(len(phys), np.inf)
        tmax = np.full(len(phys), -np.inf)

        out = open(args.csv, "w", newline="") if args.csv else None
        writer = csv.writer(out) if out else None
        if writer:
            writer.writerow(["time_s"] + [f"{c}_degC" for c in chans])

        print(f"{mod}  {', '.join(chans)}  PT100 {args.wires}-wire  {args.rate:g} S/s  adc={args.adc}"
              f"{'  -> ' + args.csv if args.csv else ''}   Ctrl+C stops")
        task.start()
        t0 = time.time()
        n = 0
        try:
            while not args.seconds or time.time() - t0 < args.seconds:
                reader.read_many_sample(buf, block, timeout=10 + block / args.rate)
                if writer:
                    ts = (n + np.arange(block)) / args.rate
                    writer.writerows(np.column_stack([ts, buf.T]).round(4).tolist())
                n += block
                mean = buf.mean(axis=1)
                ok = mean < 850
                tmin = np.where(ok, np.minimum(tmin, buf.min(axis=1)), tmin)
                tmax = np.where(ok, np.maximum(tmax, buf.max(axis=1)), tmax)
                parts = []
                for i, c in enumerate(chans):
                    state = sensor_state(mean[i])
                    if state == "ok":
                        r = float(pt100_resistance(mean[i]))
                        parts.append(f"{c}: {mean[i]:8.3f} °C  {r:8.3f} Ω  (min {tmin[i]:.3f}  max {tmax[i]:.3f})")
                    else:
                        parts.append(f"{c}: {state}")
                print(f"{time.time() - t0:7.1f} s   " + "   |   ".join(parts), flush=True)
        except KeyboardInterrupt:
            pass
        except DaqError as e:
            sys.exit(f"DAQmx error {e.error_code}: {str(e).splitlines()[0]}")
        finally:
            if out:
                out.close()


if __name__ == "__main__":
    main()
