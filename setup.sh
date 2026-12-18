#!/bin/bash
# =====================================================================
#  NI cDAQ-9188 on Ubuntu 24.04 LTS - one-shot setup
#
#  Usage:   sudo ./setup.sh
#           sudo IFACE=enp3s0 CHASSIS_IP=192.168.21.2 ./setup.sh
#
#  Options (environment variables):
#    IFACE       Ethernet interface wired to the chassis (default: first wired NIC)
#    HOST_IP     IP for this PC on the chassis link     (default 192.168.21.1)
#    CHASSIS_IP  IP of the cDAQ-9188                    (default 192.168.21.2)
#    NI_RELEASE  NI repo release path                   (default 2026/Q4 - tested)
#    SKIP_NET=1  don't touch NetworkManager (configure the IP yourself)
#
#  Safe to re-run.
# =====================================================================
set -euo pipefail
HOST_IP=${HOST_IP:-192.168.21.1}
CHASSIS_IP=${CHASSIS_IP:-192.168.21.2}
NI_RELEASE=${NI_RELEASE:-2026/Q4}
REPO="$(cd "$(dirname "$0")" && pwd)"
F="$REPO/files"
log(){ echo -e "\n\033[1;32m==> $*\033[0m"; }
warn(){ echo -e "\033[1;33m!!  $*\033[0m"; }
apt_install(){   # apt-get install with retries (mirrors sometimes drop connections)
  for try in 1 2 3 4 5; do
    apt-get install -y "$@" && return 0
    warn "apt-get install failed (try $try/5) - refreshing indexes and retrying in 20 s"
    sleep 20; apt-get update || true
  done
  echo "apt-get install $* kept failing - check the internet connection and re-run (safe to re-run)"; exit 1
}

[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
. /etc/os-release
if [ "$ID" != "ubuntu" ] || [ "$VERSION_ID" != "24.04" ]; then
  echo "This is $PRETTY_NAME. Only Ubuntu 24.04 LTS is supported."; exit 1
fi

# ---------- 1. network ----------
if [ "${SKIP_NET:-0}" != 1 ]; then
  DEVS=$(nmcli -t -f DEVICE,TYPE device || true)          # (no early-exit pipes: script runs with pipefail)
  IFACE=${IFACE:-$(awk -F: '$2=="ethernet"{print $1}' <<<"$DEVS" | head -n1)}
  [ -n "$IFACE" ] || { echo "no Ethernet interface found, set IFACE=..."; exit 1; }
  log "1. Static IP $HOST_IP/24 on $IFACE (NetworkManager profile 'cdaq', no gateway)"
  CONS=$(nmcli -t -f NAME con show || true)
  grep -qx cdaq <<<"$CONS" && nmcli con del cdaq >/dev/null
  nmcli con add type ethernet ifname "$IFACE" con-name cdaq ipv4.method manual \
        ipv4.addresses "$HOST_IP/24" ipv4.never-default yes ipv6.method link-local \
        connection.autoconnect yes connection.autoconnect-priority 100 >/dev/null
  nmcli con up cdaq >/dev/null || warn "could not activate 'cdaq' - is the cable plugged in?"
  sleep 2
  ping -c2 -W1 "$CHASSIS_IP" >/dev/null && echo "chassis $CHASSIS_IP answers ping" \
      || warn "chassis $CHASSIS_IP does not answer ping (power/cable/IP?) - continuing"
else
  log "1. Network: skipped (SKIP_NET=1)"
fi

# ---------- 2. secure boot check ----------
log "2. Secure Boot check"
SB=0
if command -v mokutil >/dev/null; then
  SBSTATE=$(mokutil --sb-state 2>/dev/null || true)
  [[ "$SBSTATE" == *"SecureBoot enabled"* ]] && SB=1
fi
if [ "$SB" = 1 ]; then
  warn "Secure Boot is ENABLED - the NI kernel modules will be signed with the DKMS key;"
  warn "the script will enroll that key at the end (you'll set a one-time password)."
else
  echo "Secure Boot off - fine"
fi

# ---------- 3. NI apt repo + NI-DAQmx ----------
log "3. NI apt repository ($NI_RELEASE, signed) and NI-DAQmx"
install -m 644 "$F/ni-archive-keyring.gpg" /usr/share/keyrings/ni-archive-keyring.gpg
echo "deb [signed-by=/usr/share/keyrings/ni-archive-keyring.gpg] https://download.ni.com/ni-linux-desktop/$NI_RELEASE/deb/ni/noble noble ni" \
     > /etc/apt/sources.list.d/ni-daqmx.list
cat > /etc/apt/apt.conf.d/99ni-net <<'EOF'
Acquire::ForceIPv4 "true";
Acquire::Retries "10";
DPkg::Lock::Timeout "1800";
EOF
# (IPv4: NI's CDN over IPv6 can be unreachable; lock timeout: on a fresh install
#  Ubuntu's automatic updates may hold the apt lock for a while)
export DEBIAN_FRONTEND=noninteractive
HDR="linux-headers-$(uname -r)"
[ -e "/lib/modules/$(uname -r)/build/Makefile" ] && HDR=""   # desktop Ubuntu already has them
NEED="$HDR dkms build-essential python3-venv python3-pip iptables ni-daqmx"
for try in 1 2 3 4 5; do
  apt-get update || true
  MISSING=""
  for p in $NEED; do
    pol=$(apt-cache policy "$p" 2>/dev/null || true)   # no pipe: grep -q + pipefail = false negatives
    [[ "$pol" == *"Candidate: "[0-9]* ]] || MISSING="$MISSING $p"
  done
  [ -z "$MISSING" ] && break
  warn "apt indexes incomplete (missing:$MISSING) - retry $try/5 in 10 s"
  sleep 10
done
[ -z "$MISSING" ] || { echo "Packages still unavailable:$MISSING - check internet / 'apt-get update' output and re-run"; exit 1; }
apt_install $HDR dkms build-essential python3-venv python3-pip iptables
apt_install ni-daqmx
log "   building kernel modules (dkms autoinstall) - takes a few minutes"
dkms autoinstall || warn "dkms autoinstall reported errors - check 'dkms status'"
BAD=$(dkms status | grep -vc ": installed" || true)
[ "$BAD" = 0 ] && echo "all $(dkms status | wc -l) NI kernel modules built" || { warn "some modules not built:"; dkms status | grep -v ": installed"; }

# ---------- 3b. Secure Boot: enroll the DKMS signing key ----------
if [ "$SB" = 1 ]; then
  log "3b. Secure Boot: enrolling the DKMS module-signing key (MOK)"
  KEY=""
  for k in /var/lib/dkms/mok.pub /var/lib/shim-signed/mok/MOK.der; do [ -f "$k" ] && { KEY=$k; break; }; done
  if [ -z "$KEY" ]; then
    warn "no DKMS signing key found - NI modules may not load. Disable Secure Boot in BIOS/UEFI."
  else
    TEST=$(mokutil --test-key "$KEY" 2>&1 || true)
    if [[ "$TEST" == *"already enrolled"* ]]; then
      echo "key $KEY already enrolled - fine"
    else
      warn "Choose a one-time password now (8+ chars). At the NEXT REBOOT a blue 'MOK management' screen"
      warn "appears: Enroll MOK -> Continue -> Yes -> type this password -> Reboot."
      mokutil --import "$KEY" || warn "mokutil --import failed - run it again manually: sudo mokutil --import $KEY"
    fi
  fi
fi

# ---------- 4. re-enable the 'disabled' cDAQ-9188 ----------
log "4. /etc/ni-daqmx/nidaqmx.ini  ([nicsru] OverrideDisabledDevices=1)"
install -d /etc/ni-daqmx
install -m 644 "$F/nidaqmx.ini" /etc/ni-daqmx/nidaqmx.ini

# ---------- 5. helper scripts + python ----------
log "5. /opt/cdaq (Service Locator proxy, reserve script) + Python venv with nidaqmx"
install -d /opt/cdaq
install -m 755 "$F"/svcloc_proxy.py "$F"/cdaq_reserve.py /opt/cdaq/
[ -x /opt/cdaq/venv/bin/python ] || python3 -m venv /opt/cdaq/venv
/opt/cdaq/venv/bin/pip install -q --upgrade pip
/opt/cdaq/venv/bin/pip install -q -r "$REPO/requirements.txt"

# ---------- 6. services ----------
log "6. systemd services cdaq-svcproxy (Service Locator proxy) + cdaq-reserve (reserve at boot)"
for u in cdaq-svcproxy cdaq-reserve; do
  sed -e "s/@HOST_IP@/$HOST_IP/g" -e "s/@CHASSIS_IP@/$CHASSIS_IP/g" "$F/$u.service" > /etc/systemd/system/$u.service
done
systemctl daemon-reload
systemctl enable -q cdaq-svcproxy cdaq-reserve

log "DONE. Now REBOOT (loads the NI kernel modules), then check:"
cat <<EOF
   systemctl status cdaq-svcproxy cdaq-reserve --no-pager
   nilsdev --verbose                                          # chassis + modules, Reserved: 1
   /opt/cdaq/venv/bin/python $REPO/examples/list_devices.py
EOF
