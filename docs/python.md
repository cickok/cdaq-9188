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

## Module notes

| Module | Channels | Notes |
|---|---|---|
| **NI 9222** | 4 × ±10 V, 16 bit, simultaneous | Up to 500 kS/s/ch. 100 kS/s/ch has been tested streaming over the network |
| **NI 9219** | 4 × universal, 24 bit | Slow (about 50–100 S/s/ch, depending on the conversion mode). Voltage mode tested; thermocouple, RTD and bridge modes are untested (`add_ai_thrmcpl_chan`, `add_ai_rtd_chan`, …) |

## Errors you may see

| Error | Meaning |
|---|---|
| `-200279` | Buffer overflow: your loop reads too slowly. Read bigger blocks, enlarge the buffer, or move processing to another thread |
| `-201401` / `-201427` / device not found | Setup or service problem, see [Troubleshooting](../README.md#troubleshooting) |
| `-50103` "resource is reserved" | Another task (or another program) is already using that module. Close it first |

Always use `with nidaqmx.Task() as task:` (or call `task.close()`), so that the module is freed again if your script crashes.
