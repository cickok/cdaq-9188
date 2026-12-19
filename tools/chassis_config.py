#!/usr/bin/env python3
"""Terminal replacement for the cDAQ-9188's Silverlight "NI Web-based Configuration & Monitoring" page.

Shows the chassis' identity, link and modules, and lets you change its hostname, comment and network
settings (static IP or DHCP), then restart it. It talks to the chassis the same way NI MAX does, through
NI System Configuration (libnisyscfg.so, installed with NI-DAQmx), at http://<ip>:80, so it does not need
the cdaq-svcproxy service and it reaches the chassis at any address. No root, no extra Python packages.

Usage:  python3 chassis_config.py [--target 192.168.21.2] [--show]
Keys:   up/down move   Enter edit field   left/right change IP mode   s save   u undo edits   r reload
        R restart chassis   c connect to another address   d discover chassis (mDNS)   q quit
"""
import argparse, ctypes, curses, ipaddress, re, select, socket, struct, subprocess, sys, textwrap, time

# ---------------------------------------------------------------- NI System Configuration (ctypes)
P_HOSTNAME, P_IP, P_MODE, P_MASK, P_GW, P_DNS = 16941063, 16941064, 16941065, 16941083, 16941062, 16941059
P_COMMENT, P_MAC, P_FW, P_PRODUCT, P_SERIAL = 16941081, 16941077, 16941061, 16941078, 16941080
R_PRODUCT, R_SERIAL, R_SLOT, R_LINK, R_ADAPTER = 16801792, 16805888, 16822272, 219222016, 219332608
MODES = [(1, "Static"), (2, "DHCP or link-local"), (8, "DHCP only"), (4, "Link-local only")]
MODE_NAME = dict(MODES)
LINK = {2: "10 Mbit/s half", 4: "10 Mbit/s full", 8: "100 Mbit/s half", 16: "100 Mbit/s full",
        32: "1 Gbit/s half", 64: "1 Gbit/s full", 0: "no link", 1: "auto"}


class NIError(Exception):
    pass


class Chassis:
    def __init__(self):
        self.lib = ctypes.CDLL("libnisyscfg.so.5")
        self.lib.NISysCfgInitializeSession.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
            ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        for f in ("GetSystemProperty", "GetResourceProperty"):
            getattr(self.lib, "NISysCfg" + f).argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p]
        self.lib.NISysCfgCloseHandle.argtypes = [ctypes.c_void_p]
        self.lib.NISysCfgFreeDetailedString.argtypes = [ctypes.c_void_p]
        self.session = None

    def _check(self, rc, what):
        if rc < 0:
            p = ctypes.c_void_p()
            self.lib.NISysCfgGetStatusDescription(self.session, ctypes.c_int(rc), ctypes.byref(p))
            msg = ctypes.cast(p, ctypes.c_char_p).value.decode(errors="replace") if p.value else ""
            if p.value:
                self.lib.NISysCfgFreeDetailedString(p)
            raise NIError(f"{what}: {msg.strip() or 'error'} ({rc})")
        return rc

    def connect(self, ip, user="admin", password="", timeout_s=10):
        self.close()
        target = ip if "://" in ip else f"http://{ip}:80"
        h = ctypes.c_void_p()
        self._check(self.lib.NISysCfgInitializeSession(target.encode(), user.encode(), password.encode(),
                    0, 1, int(timeout_s * 1000), None, ctypes.byref(h)), f"connect to {ip}")
        self.session = h

    def close(self):
        if self.session:
            self.lib.NISysCfgCloseHandle(self.session)
            self.session = None

    def get(self, prop, kind=str):
        if kind is str:
            buf = ctypes.create_string_buffer(1024)
            self._check(self.lib.NISysCfgGetSystemProperty(self.session, prop, buf), "read")
            return buf.value.decode(errors="replace")
        v = ctypes.c_int()
        self._check(self.lib.NISysCfgGetSystemProperty(self.session, prop, ctypes.byref(v)), "read")
        return v.value

    def set(self, prop, value):
        arg = ctypes.c_char_p(value.encode()) if isinstance(value, str) else ctypes.c_int(value)
        self._check(self.lib.NISysCfgSetSystemProperty(self.session, ctypes.c_uint(prop), arg), "set")

    def save(self):
        rr, det = ctypes.c_int(), ctypes.c_void_p()
        rc = self.lib.NISysCfgSaveSystemChanges(self.session, ctypes.byref(rr), ctypes.byref(det))
        details = ctypes.cast(det, ctypes.c_char_p).value.decode(errors="replace") if det.value else ""
        if det.value:
            self.lib.NISysCfgFreeDetailedString(det)
        self._check(rc, "save" + (f" ({details.strip()})" if details.strip() else ""))
        return bool(rr.value)

    def restart(self):
        newip = ctypes.create_string_buffer(1024)  # don't wait: the address may change
        self._check(self.lib.NISysCfgRestart(self.session, 0, 0, 0, 10000, newip), "restart")

    def _res(self, h, prop, kind):
        if kind is str:
            buf = ctypes.create_string_buffer(1024)
            rc = self.lib.NISysCfgGetResourceProperty(h, prop, buf)
            return buf.value.decode(errors="replace") if rc >= 0 else None
        v = ctypes.c_int()
        return v.value if self.lib.NISysCfgGetResourceProperty(h, prop, ctypes.byref(v)) >= 0 else None

    def hardware(self):
        """Returns (link speed text, [(slot, product, serial)])."""
        enum, link, mods = ctypes.c_void_p(), "?", []
        self._check(self.lib.NISysCfgFindHardware(self.session, 1, None, b"", ctypes.byref(enum)), "list hardware")
        try:
            while True:
                h = ctypes.c_void_p()
                if self.lib.NISysCfgNextResource(self.session, enum, ctypes.byref(h)) != 0 or not h.value:
                    break
                if self._res(h, R_ADAPTER, int) == 1:
                    link = LINK.get(self._res(h, R_LINK, int), "?")
                slot = self._res(h, R_SLOT, int)
                if slot:
                    mods.append((slot, self._res(h, R_PRODUCT, str) or "?", self._res(h, R_SERIAL, str) or ""))
                self.lib.NISysCfgCloseHandle(h)
        finally:
            self.lib.NISysCfgCloseHandle(enum)
        return link, sorted(mods)

    def read(self):
        d = {k: self.get(p) for k, p in (("hostname", P_HOSTNAME), ("comment", P_COMMENT), ("ip", P_IP),
             ("mask", P_MASK), ("gateway", P_GW), ("dns", P_DNS), ("mac", P_MAC), ("firmware", P_FW),
             ("product", P_PRODUCT), ("serial", P_SERIAL))}
        d["mode"] = self.get(P_MODE, int)
        d["link"], d["modules"] = self.hardware()
        return d


# ---------------------------------------------------------------- mDNS discovery
def _qname(n):
    return b"".join(bytes([len(p)]) + p.encode() for p in n.split(".")) + b"\0"


def _rdname(buf, off):
    labels, end = [], None
    while True:
        n = buf[off]
        if n == 0:
            off += 1
            break
        if n & 0xC0 == 0xC0:
            end = end or off + 2
            off = ((n & 0x3F) << 8) | buf[off + 1]
            continue
        labels.append(buf[off + 1:off + 1 + n].decode(errors="replace"))
        off += 1 + n
    return ".".join(labels), end or off


def discover(seconds=3.0):
    """Asks for NI devices (_ni._tcp) on every local interface. Returns {ip: {MAC, ProdName, SerialNo, host}}."""
    out = subprocess.run(["ip", "-4", "-o", "addr"], capture_output=True, text=True).stdout
    addrs = [l.split()[3].split("/")[0] for l in out.splitlines() if not l.split()[3].startswith("127.")]
    query = struct.pack(">6H", 0, 0, 1, 0, 0, 0) + _qname("_ni._tcp.local") + struct.pack(">HH", 12, 0x8001)
    socks = []
    for a in addrs:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(a))
            s.bind((a, 0))
            socks.append(s)
        except OSError:
            pass
    found, t0 = {}, time.time()
    for s in socks:
        s.sendto(query, ("224.0.0.251", 5353))
    while time.time() - t0 < seconds and socks:
        r, _, _ = select.select(socks, [], [], 0.2)
        for s in r:
            try:
                buf, (src, _) = s.recvfrom(9000)
                _, _, qd, an, ns, ar = struct.unpack(">6H", buf[:12])
                off = 12
                for _ in range(qd):
                    off = _rdname(buf, off)[1] + 4
                for _ in range(an + ns + ar):
                    name, off = _rdname(buf, off)
                    t, _, _, rl = struct.unpack(">HHIH", buf[off:off + 10])
                    off += 10
                    rd = buf[off:off + rl]
                    if t == 16:  # TXT
                        i, info = 0, found.setdefault(src, {})
                        while i < len(rd):
                            kv = rd[i + 1:i + 1 + rd[i]].decode(errors="replace")
                            i += 1 + rd[i]
                            if "=" in kv:
                                info[kv.split("=", 1)[0]] = kv.split("=", 1)[1]
                    elif t == 33:  # SRV
                        found.setdefault(src, {})["host"] = _rdname(buf, off + 6)[0].replace(".local", "")
                    off += rl
            except (OSError, ValueError, IndexError, struct.error):
                pass
    for s in socks:
        s.close()
    return {ip: i for ip, i in found.items() if "MAC" in i or "ProdName" in i}


def local_nets():
    out = subprocess.run(["ip", "-4", "-o", "addr"], capture_output=True, text=True).stdout
    return [(l.split()[1], ipaddress.ip_interface(l.split()[3])) for l in out.splitlines()
            if not l.split()[3].startswith("127.")]


# ---------------------------------------------------------------- validation
def validate(v):
    errs = []
    h = v["hostname"]
    if not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?", h):
        errs.append("Hostname: 1-63 letters, digits or '-', not starting or ending with '-'.")
    if v["mode"] != 1:
        return errs
    try:
        ip = ipaddress.IPv4Address(v["ip"])
    except ValueError:
        return errs + [f"IP address '{v['ip']}' is not valid."]
    try:
        net = ipaddress.IPv4Network(f"{ip}/{v['mask']}", strict=False)
    except ValueError:
        return errs + [f"Subnet mask '{v['mask']}' is not valid."]
    if ip.is_loopback or ip.is_multicast or ip.is_unspecified or str(ip).startswith("255."):
        errs.append(f"{ip} cannot be used as a device address.")
    if net.prefixlen < 31 and ip in (net.network_address, net.broadcast_address):
        errs.append(f"{ip} is the network or broadcast address of {net}.")
    for key, label in (("gateway", "Gateway"), ("dns", "DNS server")):
        try:
            a = ipaddress.IPv4Address(v[key] or "0.0.0.0")
            if key == "gateway" and str(a) != "0.0.0.0" and a not in net:
                errs.append(f"Gateway {a} is outside the subnet {net}.")
        except ValueError:
            errs.append(f"{label} '{v[key]}' is not valid (use 0.0.0.0 for none).")
    return errs


# ---------------------------------------------------------------- curses UI
FIELDS = [("hostname", "Hostname"), ("comment", "Comment"), ("mode", "IP mode"), ("ip", "IP address"),
          ("mask", "Subnet mask"), ("gateway", "Gateway"), ("dns", "DNS server")]
NET_KEYS = ("mode", "ip", "mask", "gateway", "dns")
HELP = "↑↓ move  Enter edit  ←→ IP mode  s save  u undo  r reload  R restart  c connect  d discover  q quit"


class App:
    def __init__(self, scr, target):
        self.scr, self.target, self.ch = scr, target, Chassis()
        self.cur = self.orig = None
        self.sel, self.log_lines = 0, []
        curses.curs_set(0)
        curses.use_default_colors()
        for i, c in enumerate((curses.COLOR_CYAN, curses.COLOR_GREEN, curses.COLOR_YELLOW, curses.COLOR_RED), 1):
            curses.init_pair(i, c, -1)
        self.C_HEAD, self.C_OK, self.C_WARN, self.C_ERR = (curses.color_pair(i) for i in range(1, 5))

    def log(self, msg, attr=0):
        self.log_lines.append((time.strftime("%H:%M:%S ") + msg, attr))
        self.log_lines = self.log_lines[-200:]
        self.draw()

    def busy(self, msg):
        self.log(msg + " …")
        self.scr.refresh()

    # ---- chassis actions
    def load(self):
        self.busy(f"Connecting to {self.target}")
        try:
            self.ch.connect(self.target)
            self.orig = self.ch.read()
            self.cur = dict(self.orig)
            self.scr.clear()  # layout changes: repaint everything
            self.log(f"Connected: {self.orig['product']} {self.orig['serial']} ({self.orig['hostname']})", self.C_OK)
        except NIError as e:
            self.orig = self.cur = None
            self.log(str(e), self.C_ERR)
            nets = local_nets()
            if not any(ipaddress.ip_address(self.target.split("://")[-1].split(":")[0]) in n.network
                       for _, n in nets if re.fullmatch(r"[\d.]+", self.target)):
                self.log("This PC has no address in that subnet. Press d to discover the chassis.", self.C_WARN)

    def changes(self):
        return [k for k, _ in FIELDS if self.cur[k] != self.orig[k]
                and (self.cur["mode"] == 1 or k not in ("ip", "mask", "gateway", "dns"))]

    def save(self):
        if not self.cur:
            return
        ch = self.changes()
        if not ch:
            return self.log("Nothing changed.")
        errs = validate(self.cur)
        if errs:
            for e in errs:
                self.log(e, self.C_ERR)
            return
        lines = [("Save these changes to the chassis?", curses.A_BOLD), ("", 0)]
        for k in ch:
            o, n = self.orig[k], self.cur[k]
            if k == "mode":
                o, n = MODE_NAME.get(o, o), MODE_NAME.get(n, n)
            lines.append((f"  {dict(FIELDS)[k]:<12} {o or '(empty)'}  →  {n or '(empty)'}", 0))
        lines.append(("", 0))
        if any(k in NET_KEYS for k in ch):
            lines += [(t, self.C_WARN) for t in self.net_warnings()]
        lines.append(("Press y to save, any other key to cancel.", curses.A_BOLD))
        if self.popup(lines) not in (ord("y"), ord("Y")):
            return self.log("Cancelled.")
        self.busy("Saving")
        try:
            if "hostname" in ch:
                self.ch.set(P_HOSTNAME, self.cur["hostname"])
            if "comment" in ch:
                self.ch.set(P_COMMENT, self.cur["comment"])
            if any(k in NET_KEYS for k in ch):
                self.ch.set(P_MODE, self.cur["mode"])
                if self.cur["mode"] == 1:
                    for k, p in (("ip", P_IP), ("mask", P_MASK), ("gateway", P_GW), ("dns", P_DNS)):
                        self.ch.set(p, self.cur[k] or "0.0.0.0")
            need_restart = self.ch.save()
        except NIError as e:
            return self.log(str(e), self.C_ERR)
        self.log("Saved.", self.C_OK)
        net = any(k in NET_KEYS for k in ch)
        new_ip = self.cur["ip"] if self.cur["mode"] == 1 else None
        self.orig = dict(self.cur)
        if need_restart or net:
            msg = "The chassis must restart to use the new settings." if need_restart else \
                  "Network settings usually take effect after a restart."
            if self.popup([(msg, curses.A_BOLD), ("", 0), ("Press y to restart now, any other key to restart later.", 0)]) \
                    in (ord("y"), ord("Y")):
                self.restart(new_ip)
            else:
                self.log("Not restarted. Press R when ready.", self.C_WARN)
        else:
            self.load()

    def net_warnings(self):
        w, c = [], self.cur
        if c["mode"] == 1:
            ip = ipaddress.IPv4Address(c["ip"])
            net = ipaddress.IPv4Network(f"{ip}/{c['mask']}", strict=False)
            # reachable both ways: the chassis is in the PC port's subnet and the PC is in the chassis' subnet
            mine = [f"{i.ip} ({dev})" for dev, i in local_nets() if ip in i.network and i.ip in net]
            if mine:
                w.append(f"After the restart the chassis is at {ip}. This PC can reach it from {', '.join(mine)}.")
            else:
                w.append(f"After the restart the chassis is at {ip}, but this PC has no address in {net}. "
                         f"Give the PC one first, e.g.: nmcli con mod cdaq ipv4.addresses <free ip>/{net.prefixlen}")
        else:
            w.append("With DHCP the chassis gets its address from a DHCP server (a router on a normal network).")
            w.append("On a direct cable to this PC there is no DHCP server. 'DHCP or link-local' then falls back "
                     "to a 169.254.x.x address (this PC needs a 169.254.0.0/16 address to reach it); 'DHCP only' "
                     "keeps waiting and the chassis stays unreachable. Press d to find the chassis afterwards.")
        if self.orig["ip"] != c["ip"] or c["mode"] != 1:
            w.append("DAQmx and this repo's services (cdaq-svcproxy, cdaq-reserve) are set up for the old address. "
                     "Afterwards rerun: sudo CHASSIS_IP=<new ip> ./setup.sh. That needs a fixed address, so with "
                     "DHCP reserve one for the chassis in the DHCP server.")
        w.append("If the chassis becomes unreachable, its RESET button can restore the default network settings "
                 "(see the cDAQ-9188 user manual for how long to hold it).")
        return [x for t in w for x in (t, "")]

    def restart(self, expect_ip=None):
        if not self.ch.session:
            return self.log("Not connected.", self.C_ERR)
        mac = (self.orig or {}).get("mac", "").upper()
        self.busy("Restarting chassis")
        try:
            self.ch.restart()
        except NIError as e:
            return self.log(str(e), self.C_ERR)
        self.ch.close()
        self.cur = self.orig = None
        self.log("Restart sent. Waiting for the chassis to come back (up to 2 min) …")
        t0, gone = time.time(), False
        while time.time() - t0 < 120:
            found = discover(2.0)
            hit = [ip for ip, i in found.items() if i.get("MAC", "").upper() == mac]
            el = int(time.time() - t0)
            if not hit:
                gone = True
                self.log(f"  {el:3d} s: not answering yet")
            elif gone or el > 40:
                self.log(f"Chassis is back at {hit[0]}.", self.C_OK)
                if hit[0].startswith("169.254."):
                    self.log("That is a link-local address; this PC needs a 169.254.0.0/16 address to reach it.",
                             self.C_WARN)
                self.target = hit[0]
                time.sleep(3)
                return self.load()
            else:
                self.log(f"  {el:3d} s: still up at {hit[0]}, shutting down")
        self.log("Chassis not found on the network after 2 min. Press d to search again.", self.C_ERR)
        if expect_ip:
            self.target = expect_ip

    def discover_dialog(self):
        self.busy("Searching for NI devices (mDNS)")
        found = sorted(discover(3.0).items())
        if not found:
            return self.log("No NI devices answered.", self.C_WARN)
        lines = [("NI devices found — press a number to connect, any other key to cancel:", curses.A_BOLD), ("", 0)]
        for n, (ip, i) in enumerate(found[:9], 1):
            lines.append((f" {n}  {ip:<16} {i.get('ProdName', '?'):<14} {i.get('host', ''):<20} "
                          f"SN {i.get('SerialNo', '?')}  MAC {i.get('MAC', '?')}", 0))
        k = self.popup(lines)
        if ord("1") <= k < ord("1") + len(found[:9]):
            self.target = found[k - ord("1")][0]
            self.load()

    # ---- drawing
    def popup(self, lines):
        h, w = self.scr.getmaxyx()
        wrapped = []
        for t, a in lines:  # wrap to the screen, keeping a line's indentation
            ind = len(t) - len(t.lstrip())
            wrapped += [(l, a) for l in textwrap.wrap(t, max(20, w - 6), subsequent_indent=" " * (ind + 2))] or [("", a)]
        lines = wrapped
        bw = min(w - 2, max(len(t) for t, _ in lines) + 4)
        bh = min(h - 2, len(lines) + 2)
        win = curses.newwin(bh, bw, max(0, (h - bh) // 2), max(0, (w - bw) // 2))
        win.keypad(True)
        win.box()
        for i, (t, a) in enumerate(lines[:bh - 2]):
            win.addnstr(1 + i, 2, t, bw - 4, a)
        win.refresh()
        k = win.getch()
        del win
        self.draw()
        return k

    def put(self, y, x, text, attr=0):
        h, w = self.scr.getmaxyx()
        if 0 <= y < h and x < w:
            self.scr.addnstr(y, x, text, max(0, w - x - 1), attr)

    def draw(self):
        s = self.scr
        s.erase()
        h, w = s.getmaxyx()
        self.put(0, 0, " cDAQ chassis configuration".ljust(w), self.C_HEAD | curses.A_REVERSE)
        state = "connected" if self.cur else "not connected"
        self.put(0, max(30, w - 40), f"{self.target}  [{state}]", self.C_HEAD | curses.A_REVERSE)
        y = 2
        if self.orig:
            o = self.orig
            self.put(y, 1, "Device", curses.A_BOLD)
            info = [("Product", o["product"]), ("Serial", o["serial"]), ("MAC", o["mac"]),
                    ("Firmware", o["firmware"]), ("Link", o["link"])]
            for i, (k, v) in enumerate(info):
                self.put(y + 1 + i, 2, f"{k:<9} {v}")
            self.put(y + 1 + len(info), 2, "Modules", curses.A_BOLD)
            for i, (slot, prod, sn) in enumerate(o["modules"]):
                self.put(y + 2 + len(info) + i, 2, f"  {slot}  {prod:<9} {sn}")
            x = 42 if w >= 100 else 2
            y2 = y if w >= 100 else y + 3 + len(info) + len(o["modules"])
            self.put(y2, x, "Settings" + ("  (* = changed, not saved)" if self.changes() else ""), curses.A_BOLD)
            for i, (k, label) in enumerate(FIELDS):
                val = self.cur[k]
                ro = k in ("ip", "mask", "gateway", "dns") and self.cur["mode"] != 1
                if k == "mode":
                    val = f"◀ {MODE_NAME.get(val, val)} ▶"
                elif ro:
                    val = f"{val}   " + ("(DHCP assigns after restart)" if self.orig["mode"] == 1
                                         else "(assigned by DHCP / link-local)")
                mark = "*" if self.cur[k] != self.orig[k] and not ro else " "
                attr = curses.A_REVERSE if i == self.sel else (curses.A_DIM if ro else 0)
                self.put(y2 + 1 + i, x, f"{mark}{label:<12}", self.C_WARN if mark == "*" else 0)
                self.put(y2 + 1 + i, x + 14, f" {val or ''} ".ljust(24), attr)
            ylog = max(y + 3 + len(info) + len(o["modules"]), y2 + 2 + len(FIELDS)) + 1
        else:
            self.put(y, 1, "Not connected. Press c to enter an address or d to discover the chassis.")
            ylog = y + 2
        self.put(ylog, 0, "─" * (w - 1), curses.A_DIM)
        room = h - ylog - 2
        for i, (t, a) in enumerate(self.log_lines[-room:] if room > 0 else []):
            self.put(ylog + 1 + i, 1, t, a)
        self.put(h - 1, 0, HELP.ljust(w - 1), curses.A_REVERSE)
        s.refresh()

    def edit(self, y, x, width, text):
        curses.curs_set(1)
        buf, pos = list(text), len(text)
        while True:
            self.put(y, x, " " + "".join(buf).ljust(width - 1), curses.A_UNDERLINE)
            self.scr.move(y, x + 1 + pos)
            k = self.scr.get_wch()
            if k in ("\n", "\r", curses.KEY_ENTER):
                break
            if k == "\x1b":
                buf = list(text)
                break
            if k in (curses.KEY_BACKSPACE, "\x7f", "\b") and pos:
                pos -= 1
                del buf[pos]
            elif k == curses.KEY_DC and pos < len(buf):
                del buf[pos]
            elif k == curses.KEY_LEFT:
                pos = max(0, pos - 1)
            elif k == curses.KEY_RIGHT:
                pos = min(len(buf), pos + 1)
            elif k == curses.KEY_HOME:
                pos = 0
            elif k == curses.KEY_END:
                pos = len(buf)
            elif isinstance(k, str) and k.isprintable():
                buf.insert(pos, k)
                pos += 1
        curses.curs_set(0)
        return "".join(buf).strip()

    def field_pos(self):
        h, w = self.scr.getmaxyx()
        o = self.orig
        if w >= 100:
            return 2 + 1 + self.sel, 42 + 14
        return 2 + 3 + 5 + len(o["modules"]) + 1 + self.sel, 2 + 14

    def run(self):
        self.load()
        while True:
            self.draw()
            k = self.scr.getch()
            if k == ord("q"):
                if self.cur and self.changes() and self.popup(
                        [("Unsaved changes. Quit anyway? (y/N)", curses.A_BOLD)]) not in (ord("y"), ord("Y")):
                    continue
                break
            elif k == ord("c"):
                h, w = self.scr.getmaxyx()
                self.put(h - 1, 0, " Chassis address:".ljust(w - 1), curses.A_REVERSE)
                t = self.edit(h - 1, 18, 30, self.target)
                if t:
                    self.target = t
                    self.load()
            elif k == ord("d"):
                self.discover_dialog()
            elif k == ord("r"):
                self.load()
            elif not self.cur:
                continue
            elif k in (curses.KEY_UP, ord("k")):
                self.sel = (self.sel - 1) % len(FIELDS)
            elif k in (curses.KEY_DOWN, ord("j"), 9):
                self.sel = (self.sel + 1) % len(FIELDS)
            elif FIELDS[self.sel][0] == "mode" and k in (curses.KEY_LEFT, curses.KEY_RIGHT, 10, 13, ord(" ")):
                codes = [m for m, _ in MODES]
                i = codes.index(self.cur["mode"]) if self.cur["mode"] in codes else 0
                self.cur["mode"] = codes[(i + (-1 if k == curses.KEY_LEFT else 1)) % len(codes)]
            elif k in (10, 13, curses.KEY_ENTER):
                key = FIELDS[self.sel][0]
                if key in ("ip", "mask", "gateway", "dns") and self.cur["mode"] != 1:
                    self.log("Set IP mode to Static to edit addresses.", self.C_WARN)
                    continue
                y, x = self.field_pos()
                self.cur[key] = self.edit(y, x, 26, self.cur[key])
            elif k == ord("u"):
                self.cur = dict(self.orig)
                self.log("Edits undone.")
            elif k == ord("s"):
                self.save()
            elif k == ord("R"):
                if self.popup([("Restart the chassis now? (y/N)", curses.A_BOLD)]) in (ord("y"), ord("Y")):
                    self.restart()
        self.ch.close()


def show(target):
    ch = Chassis()
    ch.connect(target)
    d = ch.read()
    for k in ("product", "serial", "mac", "firmware", "link", "hostname", "comment"):
        print(f"{k:<10} {d[k]}")
    print(f"{'mode':<10} {MODE_NAME.get(d['mode'], d['mode'])}")
    for k in ("ip", "mask", "gateway", "dns"):
        print(f"{k:<10} {d[k]}")
    for slot, prod, sn in d["modules"]:
        print(f"slot {slot:<5} {prod} {sn}")
    ch.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--target", default="192.168.21.2", help="chassis IP address or hostname")
    ap.add_argument("--show", action="store_true", help="print the settings and exit (no TUI)")
    a = ap.parse_args()
    if a.show:
        try:
            show(a.target)
        except NIError as e:
            sys.exit(str(e))
        return
    curses.wrapper(lambda scr: App(scr, a.target).run())


if __name__ == "__main__":
    main()
