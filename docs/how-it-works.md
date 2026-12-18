# How it works

NI-DAQmx for Linux (2026 Q4) ships the full driver for the first-generation Ethernet cDAQ chassis
(the cDAQ-9188, internal name "Yellowfin"), including its FPGA images in
`/usr/share/ni-daqmx/fpgaFiles/mionetwork/ni9188/`. Out of the box, two things block it, and a third is only
a convenience. These were found with `tcpdump`, `strace` and `gdb`.

## 1. Old firmware: missing "NI System Web Server" → error -201401

**Symptom:** `DAQmxAddNetworkDevice` (or `nidaqmx.system.Device.add_network_device`) fails with
**-201401** "Retrieving properties from the network device failed".

**Cause:** before talking to the chassis, the Linux driver asks the chassis' **NI Service Locator** (TCP port 3580)
where the service `National Instruments/Web Servers/NI System Web Server/http` is. Old cDAQ-9188 firmware doesn't
have that service and answers **404**. The information the driver actually needs (the NISysAPI endpoint
`/nisysapi/server`) is served by the chassis' built-in web server on **port 80**.

**Fix:** [`files/svcloc_proxy.py`](../files/svcloc_proxy.py), a tiny fake Service Locator (Python standard library only).
- An iptables rule in the `nat/OUTPUT` chain redirects connections from this PC to `<chassis>:3580` to the proxy on
  `<host>:3581`.
- The proxy answers that one lookup with `Mapping=80` and passes every other request through to the real
  Service Locator unchanged.
- The proxy's own upstream connection carries firewall mark `0x77`, which the rule skips, so it doesn't loop.

`cdaq-svcproxy.service` adds the iptables rule, runs the proxy, and removes the rule again when it stops.

## 2. The 9188 is on a "disabled devices" list → error -201427

**Symptom:** `DAQmxReserveNetworkDevice` fails with **-201427** "not supported".

**Cause:** `libnicsru.so` (the CompactDAQ chassis driver client) refuses devices that are on a built-in
"disabled devices" list, and the cDAQ-9188 is on it in the Linux build.

**Fix:** the driver already has an override switch for this list. [`files/nidaqmx.ini`](../files/nidaqmx.ini),
installed as `/etc/ni-daqmx/nidaqmx.ini`:

```ini
[nicsru]
OverrideDisabledDevices=1
```

A newer NI release could rename or remove this switch. That is why the setup pins the NI repository to **2026 Q4**.

## 3. Reservation after every boot

A network chassis has to be added to DAQmx and **reserved** before you can use it, and the reservation doesn't survive
a reboot. `cdaq-reserve.service` runs [`files/cdaq_reserve.py`](../files/cdaq_reserve.py) at boot. The script adds the chassis
if it isn't known yet and reserves it (taking the reservation over from any other host), retrying for up to
2.5 minutes while the network comes up.

To do it by hand:

```python
from nidaqmx.system import Device
dev = Device.add_network_device("192.168.21.2", attempt_reservation=False, timeout=10)  # first time only
dev.reserve_network_device(override_reservation=True)
```

## Files installed

| Path | From | Purpose |
|---|---|---|
| `/etc/ni-daqmx/nidaqmx.ini` | `files/nidaqmx.ini` | Workaround 2 |
| `/opt/cdaq/svcloc_proxy.py` | `files/svcloc_proxy.py` | Workaround 1 |
| `/opt/cdaq/cdaq_reserve.py` | `files/cdaq_reserve.py` | Workaround 3 |
| `/etc/systemd/system/cdaq-svcproxy.service` | `files/cdaq-svcproxy.service` | Runs the proxy and adds the iptables rule |
| `/etc/systemd/system/cdaq-reserve.service` | `files/cdaq-reserve.service` | Reserves the chassis at boot |
| `/opt/cdaq/venv/` | | Python venv with `nidaqmx` + `numpy` |
| `/etc/apt/sources.list.d/ni-daqmx.list`, `/usr/share/keyrings/ni-archive-keyring.gpg` | `files/ni-archive-keyring.gpg` | NI's apt repository and its public signing key |
| NetworkManager profile `cdaq` | | Static IP on the chassis port |

## Why not Windows?

On Windows, NI MAX can show the same -201401 error. The usual cause is that the PC isn't in the chassis' subnet.
Give the network card a static address in the chassis' /24 subnet. If that doesn't help, newer NI-DAQmx versions on
Windows may make the same Service Locator lookup that old firmware can't answer.
