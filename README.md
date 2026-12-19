# NI cDAQ-9188 on Ubuntu 24.04 LTS

Use the Ethernet **NI cDAQ-9188** CompactDAQ chassis from Linux with the official
**NI-DAQmx for Linux** driver and the official **`nidaqmx` Python package**.

NI does not list the cDAQ-9188 as supported on Linux. The Linux driver does contain the code for it, though,
and three small workarounds make it work. Once set up, the chassis behaves like any other DAQmx device:
you write ordinary `nidaqmx` Python code.

> **Unofficial.** NI does not support this. Analog voltage input, PT100 (RTD) input, digital input,
> hardware-timed digital input and counters have been tested (see [Tested](#tested)); other features may or may not work.

## Requirements

- **Ubuntu 24.04 LTS** (desktop, x86-64). No other release or distribution is supported; `setup.sh` refuses to run
  on anything else.
- An NI **cDAQ-9188** chassis, connected by Ethernet **directly** to a wired port on the PC.
- The chassis' IP address (see [Finding the chassis](#finding-the-chassis)).
- Internet access during setup (about 1 GB of downloads: the NI driver, compiler and kernel headers).
- Secure Boot either **off**, or on with a one-time key enrollment (the setup script guides you through it).

## Install

```bash
git clone https://github.com/cickok/cdaq-9188 && cd cdaq9188-linux
sudo CHASSIS_IP=192.168.21.2 ./setup.sh
sudo reboot
```

`setup.sh` is safe to re-run. It:

1. Gives the Ethernet port a static IP (`HOST_IP`, default `192.168.21.1/24`) in a NetworkManager profile
   named `cdaq`. The profile has no gateway, so your normal internet connection is untouched.
2. Checks Secure Boot.
3. Adds NI's signed apt repository (pinned to **2026 Q4**) and installs `ni-daqmx`. DKMS builds NI's kernel modules.
4. Writes `/etc/ni-daqmx/nidaqmx.ini` to re-enable the cDAQ-9188 in the driver.
5. Installs the helper scripts into `/opt/cdaq/` and creates a Python venv `/opt/cdaq/venv` with `nidaqmx` + `numpy`.
6. Installs and enables two systemd services: `cdaq-svcproxy` (a small proxy the driver needs to talk to old
   chassis firmware) and `cdaq-reserve` (adds and reserves the chassis at every boot).

| Option | Default | Meaning |
|---|---|---|
| `CHASSIS_IP` | `192.168.21.2` | IP address of the cDAQ-9188 |
| `HOST_IP` | `192.168.21.1` | IP for this PC on the chassis link (same /24 subnet as the chassis) |
| `IFACE` | first wired port | Ethernet interface the chassis is plugged into, e.g. `enp3s0` |
| `SKIP_NET=1` | off | Don't touch NetworkManager; set the IP yourself |
| `NI_RELEASE` | `2026/Q4` | NI repository release. **Keep the default**: it is the tested one |

Setup takes about 15 minutes, mostly compiling the kernel modules.

**Secure Boot on?** At the end the script asks for a one-time password. At the next reboot a blue
"MOK management" screen appears: choose **Enroll MOK → Continue → Yes**, type the password, then **Reboot**.
If you skip that screen, the NI modules won't load. Disabling Secure Boot in the BIOS/UEFI avoids this step.

## Check it works

After the reboot:

```bash
systemctl status cdaq-svcproxy cdaq-reserve --no-pager     # both active
nilsdev --verbose                                          # the chassis and its modules, "Reserved: 1"
/opt/cdaq/venv/bin/python examples/list_devices.py
/opt/cdaq/venv/bin/python examples/read_once.py
```

DAQmx names the chassis `cDAQ9188-<serial>` and its modules `cDAQ9188-<serial>Mod1`, `…Mod2` and so on, one per slot.

## Use it from Python

Use the venv's Python, or activate it:

```bash
source /opt/cdaq/venv/bin/activate
```

```python
import nidaqmx
from nidaqmx.constants import AcquisitionType
from nidaqmx.system import System

mod = next(d.name for d in System.local().devices if d.product_type == "NI 9222")

with nidaqmx.Task() as task:
    task.ai_channels.add_ai_voltage_chan(f"{mod}/ai0:3", min_val=-10, max_val=10)
    task.timing.cfg_samp_clk_timing(10000, sample_mode=AcquisitionType.FINITE, samps_per_chan=1000)
    data = task.read(number_of_samples_per_channel=1000)   # 4 lists of 1000 floats
```

There is no extra library. After setup, this is plain [`nidaqmx`](https://github.com/ni/nidaqmx-python).
**[docs/python.md](docs/python.md)** covers using it in your own projects: on-demand reads, continuous streaming,
several modules at once, and NumPy readers.

## Examples

| File | What it does |
|---|---|
| [`examples/list_devices.py`](examples/list_devices.py) | Lists the chassis, its modules and their channels |
| [`examples/read_once.py`](examples/read_once.py) | One-second finite read from every module; prints statistics per channel |
| [`examples/stream.py`](examples/stream.py) | Continuous streaming, NI 9222 at 100 kS/s/ch together with NI 9219 at 50 S/s/ch |
| [`examples/live_tui.py`](examples/live_tui.py) | Live terminal display of every analog input (values, min/max, bar, trend); `--pt100 ai0` shows a 9219 channel in °C |
| [`examples/pt100.py`](examples/pt100.py) | 4-wire PT100 on the NI 9219: temperature + resistance, open-sensor detection, CSV logging |
| [`examples/relays.py`](examples/relays.py) | NI 9482 relays: show state, switch, pulse, wiring test. Contains a small `Relays` class to copy |
| [`examples/dio.py`](examples/dio.py) | NI 9401 digital lines: read, write, hardware-timed edge watch, loopback test, blink |
| [`examples/counter.py`](examples/counter.py) | Chassis counters on NI 9401 lines: edge counting, frequency, PWM output, self-test |
| [`examples/thermostat.py`](examples/thermostat.py) | Everything together: PT100 → on/off control of a heater relay, enable input and status output on the 9401, alarm relay |

```bash
/opt/cdaq/venv/bin/python examples/live_tui.py                   # q quits
/opt/cdaq/venv/bin/python examples/live_tui.py --rate 9222=5000 --pt100 ai0
/opt/cdaq/venv/bin/python examples/pt100.py --chan ai0 --csv temp.csv
/opt/cdaq/venv/bin/python examples/relays.py 0=on               # relay 0 closes
/opt/cdaq/venv/bin/python examples/dio.py watch                  # every edge on the 9401, timestamped
```

## Finding the chassis

The chassis must be in the same subnet as the PC. If you don't know its IP address, plug it in directly and run:

```bash
python3 tools/find_chassis.py          # mDNS browse, no root and no extra packages
```

You can also watch for the chassis' announcement after power-on with
`sudo tcpdump -ni <iface> udp port 5353`.

## Configuring the chassis (IP address, DHCP, hostname)

The chassis' own configuration web page (`http://<chassis>/`) needs Microsoft Silverlight, which no current browser
runs. `tools/chassis_config.py` replaces it in the terminal:

```bash
python3 tools/chassis_config.py                       # TUI, default address 192.168.21.2
python3 tools/chassis_config.py --target 169.254.5.7  # another address
python3 tools/chassis_config.py --show                # print the settings and exit
```

It shows product, serial number, MAC address, firmware, link speed and the modules. You can change the hostname,
the comment and the network settings: **Static** (IP address, subnet mask, gateway, DNS server), **DHCP or link-local**,
**DHCP only** or **Link-local only**. Then you can restart the chassis. After a restart it finds the chassis again with
mDNS and shows its new address. `d` lists all NI devices on the network.

The tool uses NI System Configuration (`libnisyscfg.so`, installed with NI-DAQmx) at `http://<ip>:80`, the same
interface NI MAX uses. It needs no root and no extra packages, and it doesn't use `cdaq-svcproxy`, so it reaches
the chassis at any address.

After you change the chassis' address, rerun `sudo CHASSIS_IP=<new ip> ./setup.sh`: the proxy rule and the boot-time
reservation use a fixed address. With DHCP, reserve an address for the chassis' MAC address in the DHCP server.
On a direct cable there is no DHCP server: **DHCP or link-local** falls back to a 169.254.x.x address, and
**DHCP only** leaves the chassis unreachable.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `ping <CHASSIS_IP>` fails | Cable or power, or the `cdaq` profile isn't active: `nmcli con up cdaq`. The PC and chassis must be in the same subnet |
| `dkms status` shows "added"/"built", not "installed", or the modules don't load | Kernel headers are missing (`sudo apt install linux-headers-$(uname -r) && sudo dkms autoinstall`), or Secure Boot is on and the key isn't enrolled |
| Error **-201401** "Retrieving properties from the network device failed" | The proxy isn't running: `systemctl status cdaq-svcproxy`. Check the redirect rule with `sudo iptables -t nat -S OUTPUT` |
| Error **-201427** "device not supported" | `/etc/ni-daqmx/nidaqmx.ini` is missing or has the wrong section (it must be `[nicsru]`) |
| Chassis listed, but no modules / `Reserved: 0` | `sudo systemctl restart cdaq-reserve` |
| A kernel update broke the driver | `sudo apt install linux-headers-$(uname -r) && sudo dkms autoinstall && sudo reboot` |
| Setup waits at "Waiting for cache lock" | Ubuntu's automatic updates are running. The script waits up to 30 minutes by itself |
| Ubuntu offers an upgrade to a newer release | **Decline.** Stay on 24.04 LTS |

Only one computer can reserve the chassis at a time. The last one to reserve it wins.

## Tested

- Ubuntu 24.04 LTS, kernel 7.0 (the 24.04.5 installer's kernel) and 6.8, NI-DAQmx 2026 Q4, `nidaqmx` 1.7.0.
- cDAQ-9188 with original firmware, NI 9222 (slot 1), NI 9219 (slot 2), NI 9482 (slot 3), NI 9401 (slot 4).
- Finite reads on both modules. Continuous streaming of 4 ch × 100 kS/s (NI 9222) together with 4 ch × 50 S/s
  (NI 9219), with no errors.
- NI 9219 4-wire PT100 (RTD mode, 500 µA excitation) and 2/4-wire resistance, continuous at 10 S/s.
- NI 9401: static digital input, hardware-timed digital input (10 kS/s, whole port), counter edge counting and
  frequency measurement (no signal connected, so only the "no edges" / timeout paths).
- NI 9482: all four relays switched (cycle, set, pulse) and read back.
- NI 9401 outputs: static DO write, blink, loopback DO→DI (run without wires). Counter PWM output (duty changed
  while running) and counter self-test over the internal route: 1 kHz generated, 1000.00 Hz measured.
- `thermostat.py` with all modules at once (heater relay on/off, outputs switched off at exit).
- Without wiring, nothing checked that a relay contact really closes or that a 9401 line really goes high.
  To check that, run `examples/dio.py loopback` and `examples/counter.py selftest --wire` with wires connected.
- **Not tested:** 9219 thermocouple and bridge modes, triggering, analog output, other C Series modules.
  Reports and fixes are welcome.

## Uninstall

```bash
sudo systemctl disable --now cdaq-reserve cdaq-svcproxy
sudo rm /etc/systemd/system/cdaq-{reserve,svcproxy}.service && sudo systemctl daemon-reload
sudo rm -r /opt/cdaq /etc/ni-daqmx/nidaqmx.ini
sudo apt remove ni-daqmx && sudo apt autoremove
sudo rm /etc/apt/sources.list.d/ni-daqmx.list /etc/apt/apt.conf.d/99ni-net /usr/share/keyrings/ni-archive-keyring.gpg
sudo nmcli con del cdaq
```

## How it works

See **[docs/how-it-works.md](docs/how-it-works.md)** for the three workarounds and why each one is needed.

## License

[MIT](LICENSE) for the files in this repository. The NI driver and the `nidaqmx` package have their own licenses.

## Disclaimer

Not affiliated with or endorsed by NI (National Instruments). "NI", "CompactDAQ" and "NI-DAQmx" are trademarks of
their owner. The NI driver is downloaded from NI's own repository under NI's license and is not part of this repository.
