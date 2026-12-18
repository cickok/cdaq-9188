#!/usr/bin/env python3
"""Find NI devices (e.g. a cDAQ-9188) with mDNS: sends DNS-SD queries on every interface and prints
every answer heard. No root, no extra packages.  Usage: find_chassis.py [service names...]"""
import socket, struct, time, sys

def qname(n):
    return b''.join(bytes([len(p)]) + p.encode() for p in n.strip('.').split('.')) + b'\0'

def build(names, qtype=12):
    hdr = struct.pack('>HHHHHH', 0, 0, len(names), 0, 0, 0)
    return hdr + b''.join(qname(n) + struct.pack('>HH', qtype, 0x8001) for n in names)  # QU bit

def rdname(buf, off):
    labels, jumped, end = [], False, None
    while True:
        l = buf[off]
        if l == 0: off += 1; break
        if l & 0xC0 == 0xC0:
            if not jumped: end = off + 2
            off = ((l & 0x3F) << 8) | buf[off+1]; jumped = True; continue
        labels.append(buf[off+1:off+1+l].decode(errors='replace')); off += 1 + l
    return '.'.join(labels), (end if jumped else off)

def parse(buf):
    _, flags, qd, an, ns, ar = struct.unpack('>HHHHHH', buf[:12]); off = 12
    for _ in range(qd):
        _, off = rdname(buf, off); off += 4
    out = []
    for _ in range(an + ns + ar):
        name, off = rdname(buf, off)
        t, c, ttl, rl = struct.unpack('>HHIH', buf[off:off+10]); off += 10
        rd = buf[off:off+rl]
        if t == 12: val = rdname(buf, off)[0]
        elif t == 1: val = socket.inet_ntoa(rd)
        elif t == 33: val = '%s:%d' % (rdname(buf, off+6)[0], struct.unpack('>H', rd[4:6])[0])
        elif t == 16:
            i, parts = 0, []
            while i < len(rd): l = rd[i]; parts.append(rd[i+1:i+1+l].decode(errors='replace')); i += 1 + l
            val = parts
        else: val = rd.hex()
        out.append((name, {1:'A',12:'PTR',16:'TXT',33:'SRV',28:'AAAA'}.get(t, t), val)); off += rl
    return out

names = sys.argv[1:] or ['_services._dns-sd._udp.local', '_ni._tcp.local', '_ni-rt._tcp.local',
                         '_ni-sysapi._tcp.local', '_ni-daqmx._tcp.local', '_http._tcp.local']
# one query socket per local IPv4 address, so the query also goes out on the (non-default) chassis port
import subprocess
addrs = [l.split()[3].split('/')[0] for l in subprocess.run(['ip', '-4', '-o', 'addr'], capture_output=True,
         text=True).stdout.splitlines() if not l.split()[3].startswith('127.')]
socks = []
for a in addrs:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(a))
    s.bind((a, 0)); s.setblocking(False); socks.append(s)
for _ in range(3):
    for s in socks: s.sendto(build(names), ('224.0.0.251', 5353))
    time.sleep(0.2)
seen = set(); t0 = time.time()
import select
while time.time() - t0 < 4:
    for s in select.select(socks, [], [], 0.5)[0]:
        buf, src = s.recvfrom(9000)
        try:
            for rr in parse(buf):
                k = (src[0],) + tuple(map(str, rr))
                if k not in seen: seen.add(k); print(src[0], *rr)
        except Exception as e: print(src[0], 'parse error', e)
