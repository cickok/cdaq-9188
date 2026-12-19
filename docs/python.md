# Using the cDAQ-9188 from Python

After [setup](../README.md#install), the chassis is a normal NI-DAQmx device, and you program it with NI's official
[`nidaqmx`](https://github.com/ni/nidaqmx-python) package
([API docs](https://nidaqmx-python.readthedocs.io/)). Nothing in this repository has to be imported.

## Python environment

`setup.sh` creates `/opt/cdaq/venv` with `nidaqmx` and `numpy`. Either use that venv:

```bash
/opt/cdaq/venv/bin/python my_script.py
# or
source /opt/cdaq/venv/bin/activate
```

or install the package into your own project's environment. It only needs the NI driver, which the setup
installed system-wide:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt     # nidaqmx==1.7.0 (tested), numpy
```

## Device and channel names

| Thing | Name |
|---|---|
| Chassis | `cDAQ9188-<serial>` |
| Module in slot *n* | `cDAQ9188-<serial>Mod<n>` |
| Channel | `<module>/ai0`; ranges such as `<module>/ai0:3`; lists such as `"<mod>/ai0, <mod>/ai2"` |

Don't hard-code the serial number. Look the modules up instead:

```python
from nidaqmx.system import System

def find_module(product_type):
    """Return the DAQmx name of the first module of this type, e.g. find_module("NI 9222")."""
    for d in System.local().devices:
        if d.product_type == product_type:
            return d.name
    raise LookupError(f"no {product_type} found; is the chassis reserved? (nilsdev --verbose)")

M9222 = find_module("NI 9222")
M9219 = find_module("NI 9219")
```

## Read a single value (software timed)

```python
import nidaqmx

with nidaqmx.Task() as task:
    task.ai_channels.add_ai_voltage_chan(f"{M9222}/ai0:3", min_val=-10, max_val=10)
    print(task.read())            # [v0, v1, v2, v3]
```

Fine for occasional readings. Each call is a network round trip, so don't call it in a tight loop.
Use hardware timing (below) for anything regular.

## Finite acquisition (hardware timed)

```python
import numpy as np
import nidaqmx
from nidaqmx.constants import AcquisitionType

RATE, N = 10_000, 10_000          # 1 s at 10 kS/s per channel

with nidaqmx.Task() as task:
    task.ai_channels.add_ai_voltage_chan(f"{M9222}/ai0:3", min_val=-10, max_val=10)
    task.timing.cfg_samp_clk_timing(RATE, sample_mode=AcquisitionType.FINITE, samps_per_chan=N)
    data = np.array(task.read(number_of_samples_per_channel=N, timeout=30))   # shape (4, N)

print(data.mean(axis=1))
```

## Continuous streaming

For high rates, read into a preallocated NumPy array with a stream reader. That avoids building Python lists:

```python
import numpy as np
import nidaqmx
from nidaqmx.constants import AcquisitionType
from nidaqmx.stream_readers import AnalogMultiChannelReader

RATE = 100_000                     # S/s per channel
BLOCK = RATE // 10                 # read 0.1 s at a time

with nidaqmx.Task() as task:
    task.ai_channels.add_ai_voltage_chan(f"{M9222}/ai0:3", min_val=-10, max_val=10)
    # samps_per_chan sets the driver's buffer size in continuous mode: give it a few seconds of data
    task.timing.cfg_samp_clk_timing(RATE, sample_mode=AcquisitionType.CONTINUOUS, samps_per_chan=RATE * 4)
    reader = AnalogMultiChannelReader(task.in_stream)
    buf = np.zeros((4, BLOCK))
    task.start()
    for _ in range(100):           # 10 s
        reader.read_many_sample(buf, BLOCK, timeout=10)   # blocks until BLOCK samples are ready
        process(buf)               # your code; keep it faster than 0.1 s, or the buffer overflows
```

If processing is slow, read in a thread and pass the blocks through a `queue.Queue`, or save the raw data
with `task.in_stream.configure_logging(...)` (TDMS logging, see the nidaqmx docs).

## Several modules at once

A task can only have one sample rate. To run modules at different rates, use one task per module, as
[`examples/stream.py`](../examples/stream.py) does:

```python
with nidaqmx.Task() as fast, nidaqmx.Task() as slow:
    fast.ai_channels.add_ai_voltage_chan(f"{M9222}/ai0:3", min_val=-10, max_val=10)
    fast.timing.cfg_samp_clk_timing(100_000, sample_mode=AcquisitionType.CONTINUOUS, samps_per_chan=400_000)
    slow.ai_channels.add_ai_voltage_chan(f"{M9219}/ai0:3", min_val=-10, max_val=10)
    slow.timing.cfg_samp_clk_timing(50, sample_mode=AcquisitionType.CONTINUOUS, samps_per_chan=500)
    fast.start(); slow.start()
    # read each task in turn; check slow.in_stream.avail_samp_per_chan before reading it
    # so the slow task doesn't block the fast one
```

## Temperature: PT100 on the NI 9219

Wire the PT100 **4-wire**: one end to **EX+** and **HI**, the other end to **EX−** and **LO** of the same channel.
The EX pair carries the excitation current; HI/LO measure the voltage at the sensor, so the lead resistance
drops out. The 9219 has 2-wire and 4-wire modes only (no 3-wire).

```python
import nidaqmx
from nidaqmx.constants import AcquisitionType, ExcitationSource, ResistanceConfiguration, RTDType

M9219 = find_module("NI 9219")

with nidaqmx.Task() as task:
    task.ai_channels.add_ai_rtd_chan(
        f"{M9219}/ai0", min_val=-50, max_val=400,
        rtd_type=RTDType.PT_3851,                         # IEC 60751, alpha 0.00385
        resistance_config=ResistanceConfiguration.FOUR_WIRE,
        current_excit_source=ExcitationSource.INTERNAL,
        current_excit_val=0.0005)                         # 500 µA: the only value the 9219 accepts for PT100
    print(task.read(), "°C")                              # e.g. 22.31
```

- The default `current_excit_val` (1 mA) is refused with error `-200077` … `DAQmx_AI_Excit_Val`. Use `0.0005`.
- An **open sensor** does not raise an error. The 9219 returns full scale: about **+1277 °C** (1050 Ω). Check for it.
- Use `add_ai_resistance_chan(...)` with the same arguments to read ohms instead of °C (ranges 0–1050 Ω / 0–10.5 kΩ).
- `chan.ai_adc_timing_mode = ADCTimingMode.BEST_50_HZ_REJECTION` (or `_60_HZ_`) gives the quietest readings in the
  mains frequency of your country. It must be the **same for every channel in a 9219 task**
  (error `-200106` otherwise).
- RTD and voltage channels can be mixed in one 9219 task (`live_tui.py --pt100 ai0` does this).
- For hardware-timed reading use `cfg_samp_clk_timing` and `AnalogMultiChannelReader` exactly as for voltage;
  10 S/s is plenty for temperature. See [`examples/pt100.py`](../examples/pt100.py).

## Relays: NI 9482

Four SPST normally-open relays, one digital output line each (`<mod>/port0/line0:3`). Writing switches them
immediately; they stay switched after the task closes, until the next write or a chassis power cycle.

```python
from nidaqmx.constants import LineGrouping

M9482 = find_module("NI 9482")

with nidaqmx.Task() as relays:
    relays.do_channels.add_do_chan(f"{M9482}/port0/line0:3", line_grouping=LineGrouping.CHAN_PER_LINE)
    relays.write([True, False, False, False])   # relay 0 closed, others open
    print(relays.read())                        # reading an output task returns the current state
    relays.write([False] * 4)                   # all open
```

A single line: `add_do_chan(f"{M9482}/port0/line2")`, then `write(True)`. Relays are mechanical, so switch them at
most a few times per second. [`examples/relays.py`](../examples/relays.py) has a small `Relays` class
(`set(i, on)`, `pulse(i, seconds)`, `all_off()`) you can copy.

## Digital I/O: NI 9401

Eight 5 V TTL lines (`<mod>/port0/line0:7`). **Direction is per nibble**: lines 0–3 are all inputs or all outputs,
and so are lines 4–7. DAQmx sets the direction from the task, so a DI task and a DO task can't share a nibble.
The examples use lines 0–3 as outputs and 4–7 as inputs.

```python
M9401 = find_module("NI 9401")

with nidaqmx.Task() as do, nidaqmx.Task() as di:
    do.do_channels.add_do_chan(f"{M9401}/port0/line0:3", line_grouping=LineGrouping.CHAN_PER_LINE)
    di.di_channels.add_di_chan(f"{M9401}/port0/line4:7", line_grouping=LineGrouping.CHAN_PER_LINE)
    do.write([True, False, True, False])
    print(di.read())                            # [bool, bool, bool, bool]
```

**Hardware-timed input**: the chassis samples the port with its own clock (tested at 10 kS/s), so short pulses
are not lost to network latency. Read the whole port as one integer per sample:

```python
import numpy as np
from nidaqmx.stream_readers import DigitalSingleChannelReader

with nidaqmx.Task() as t:
    t.di_channels.add_di_chan(f"{M9401}/port0", line_grouping=LineGrouping.CHAN_FOR_ALL_LINES)
    t.timing.cfg_samp_clk_timing(10_000, sample_mode=AcquisitionType.CONTINUOUS, samps_per_chan=50_000)
    reader = DigitalSingleChannelReader(t.in_stream)
    buf = np.zeros(1000, dtype=np.uint32)
    t.start()
    reader.read_many_sample_port_uint32(buf, 1000, timeout=10)
    line5 = (buf >> 5) & 1                      # one line as a 0/1 array
```

## Counters (through the NI 9401)

The cDAQ-9188 has four counters (`ctr0`–`ctr3`). Their signals go through the 9401 lines, which DAQmx calls
`PFI0`–`PFI7` (PFI *n* = line *n*); the nibble rule above applies. The counters count in hardware, so no edge is
missed however slow Python or the network is.

```python
from nidaqmx.constants import AcquisitionType, Edge

with nidaqmx.Task() as cnt:                                       # count rising edges on line 0
    ch = cnt.ci_channels.add_ci_count_edges_chan(f"{M9401}/ctr0", edge=Edge.RISING)
    ch.ci_count_edges_term = f"/{M9401}/PFI0"
    cnt.start()
    ...
    print(cnt.read())                                             # total count so far

with nidaqmx.Task() as freq:                                      # frequency on line 0
    ch = freq.ci_channels.add_ci_freq_chan(f"{M9401}/ctr1", min_val=10, max_val=1e6)
    ch.ci_freq_term = f"/{M9401}/PFI0"
    print(freq.read(timeout=2), "Hz")                             # -200474 timeout = no signal

with nidaqmx.Task() as pwm:                                       # 1 kHz, 25 % PWM on line 4
    ch = pwm.co_channels.add_co_pulse_chan_freq(f"{M9401}/ctr2", freq=1000, duty_cycle=0.25)
    ch.co_pulse_term = f"/{M9401}/PFI4"
    pwm.timing.cfg_implicit_timing(sample_mode=AcquisitionType.CONTINUOUS)
    pwm.start()                                                   # runs until the task stops
```

Always set the terminal explicitly: the defaults are not obvious (for example `ctr1` outputs on `PFI7`).

**Several counter tasks on one 9401 at once:** starting the second one can fail with `-201133` ("lines and/or
terminals … in use by another task"). The 9401 can only be configured while no other task uses it. Reserve every
task first with `task.control(TaskMode.TASK_RESERVE)`, then start them.

To test a counter without wiring, route a counter's output to another counter's input inside the chassis. The internal
signal is a *chassis* terminal: `ch.ci_count_edges_term = "/cDAQ9188-<serial>/Ctr2InternalOutput"`
(the module name in front of it doesn't work).
See [`examples/counter.py`](../examples/counter.py), whose `selftest` checks the counters with one wire.

## Putting it together

[`examples/thermostat.py`](../examples/thermostat.py) uses every module type at once: a PT100 on the 9219 drives a
heater relay on the 9482 with hysteresis, a 9401 input enables it, a 9401 output shows the heater state, and a
second relay signals an alarm (over-temperature or open sensor). Each module has its own task, and every output
is switched off in a `finally:` block.

## Module notes

| Module | Channels | Notes |
|---|---|---|
| **NI 9222** | 4 × ±10 V, 16 bit, simultaneous | Up to 500 kS/s/ch. 100 kS/s/ch has been tested streaming over the network |
| **NI 9219** | 4 × universal, 24 bit | Slow (up to 100 S/s/ch). Voltage, 4-wire PT100 (`add_ai_rtd_chan`, 500 µA) and resistance tested; thermocouple and bridge modes untested |
| **NI 9482** | 4 × relay, SPST NO | 250 VAC / 60 VDC, 1.5 A. Static digital output, `port0/line0:3`. Output state can be read back |
| **NI 9401** | 8 × 5 V TTL DIO | Direction per nibble (0–3, 4–7). Hardware-timed DI/DO up to 10 MHz; chassis counters on `PFI0`–`PFI7` |

## Errors you may see

| Error | Meaning |
|---|---|
| `-200279` | Buffer overflow: your loop reads too slowly. Read bigger blocks, enlarge the buffer, or move processing to another thread |
| `-201401` / `-201427` / device not found | Setup or service problem, see [Troubleshooting](../README.md#troubleshooting) |
| `-200077` … `DAQmx_AI_Excit_Val` | 9219 RTD/resistance: set `current_excit_val=0.0005` |
| `-200106` "must have the same value for all channels" | 9219: ADC timing mode differs between channels of one task |
| `-200474` timeout on a counter read | No signal on the counter input |
| `-201133` "… in use by another task or route" | Several tasks on one 9401: reserve them all (`TaskMode.TASK_RESERVE`) before starting any |
| `-50103` "resource is reserved" | Another task (or another program) is already using that module. Close it first |

Always use `with nidaqmx.Task() as task:` (or call `task.close()`), so that the module is freed again if your script crashes.
