#!/usr/bin/env python3
"""Fake NI Service Locator in front of an old cDAQ-9188.
The Linux NI-DAQmx driver asks the chassis' Service Locator (TCP 3580) for
'National Instruments/Web Servers/NI System Web Server/http'. Old 9188 firmware returns 404.
We answer with the port of the chassis' built-in web server (80), which hosts the old
NISysAPI endpoint /nisysapi/server, and proxy every other request unchanged.
Run as root (normally via cdaq-svcproxy.service). An iptables DNAT rule sends <chassis>:3580 to
this proxy; our own upstream socket is marked 0x77 so it bypasses that rule.
Usage: svcloc_proxy.py <chassis_ip> [listen_port=3581]"""
import socket, threading, sys, urllib.parse, datetime
CHASSIS = sys.argv[1] if len(sys.argv) > 1 else "192.168.21.2"
LISTEN = int(sys.argv[2]) if len(sys.argv) > 2 else 3581
OVERRIDES = {"National Instruments/Web Servers/NI System Web Server/http": 80}

def log(*a): print(datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3], *a, flush=True)

def handle(c, addr):
    try:
        req = b""
        while b"\r\n\r\n" not in req:
            d = c.recv(4096)
            if not d: break
            req += d
        line = req.split(b"\r\n", 1)[0].decode(errors="replace")
        path = urllib.parse.unquote(line.split(" ")[1]) if " " in line else ""
        if path.lstrip("/") in OVERRIDES:
            body = f"Mapping={OVERRIDES[path.lstrip('/')]}\r\n".encode()
            c.sendall(b"HTTP/1.0 200 OK\r\nServer: Service Locator\r\nPragma: no-cache\r\nConnection: Close\r\n"
                      b"Content-Length: %d\r\nContent-Type: text/html\r\n\r\n" % len(body) + body)
            log("FAKE ", line, "->", body.strip()); return
        u = socket.socket(); u.setsockopt(socket.SOL_SOCKET, 36, 0x77)  # SO_MARK
        u.connect((CHASSIS, 3580)); u.sendall(req)
        resp = b""
        while True:
            d = u.recv(65536)
            if not d: break
            resp += d
        c.sendall(resp)
        log("PROXY", line, "->", resp.split(b"\r\n", 1)[0].decode(errors="replace"), resp.split(b"\r\n\r\n",1)[-1][:80])
    except Exception as e: log("err", e)
    finally: c.close()

s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("0.0.0.0", LISTEN)); s.listen(16); log("listening", LISTEN, "->", CHASSIS)
while True:
    c, a = s.accept(); threading.Thread(target=handle, args=(c, a), daemon=True).start()
