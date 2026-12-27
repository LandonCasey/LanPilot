#!/usr/bin/env bash
# Sets up the USB GPS receiver's service on the Jetson, or updates it. Run it on the Jetson:
#   curl -fsSL https://raw.githubusercontent.com/LandonCasey/LanPilot/develop/tools/lanpilot/jetson_gps/install.sh | bash
# It leaves Jetlink alone. To remove it, run the same command with "bash -s remove" in place of "bash".
set -euo pipefail

SOURCE="${LANPILOT_GPS_SOURCE:-https://raw.githubusercontent.com/LandonCasey/LanPilot/develop/tools/lanpilot/jetson_gps}"
PROGRAM=/usr/local/lib/lanpilot-gps/lanpilot_gps.py
KEY=/etc/lanpilot-gps/key
OPTIONS=/etc/lanpilot-gps/options
UNIT=/etc/systemd/system/lanpilot-gps.service
RULE=/etc/udev/rules.d/99-lanpilot-gps.rules

fail() { echo "Stopped: $*" >&2; exit 1; }

remove() {
  sudo systemctl disable --now lanpilot-gps 2>/dev/null || true
  sudo rm -rf "$UNIT" "$RULE" "$(dirname "$PROGRAM")" "$(dirname "$KEY")"
  sudo systemctl daemon-reload
  sudo udevadm control --reload-rules
  echo "Removed."
}

# In a function, so bash has read all of it before any of it runs
main() {
  [ "$(uname -s)" = Linux ] && [ -d /run/systemd/system ] || fail "this needs to run on the Jetson."
  [ ! -f /AGNOS ] || fail "this is the comma. Run it on the Jetson."
  if [ "${1:-}" = remove ]; then remove; return; fi
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' || fail "it needs Python 3.8 or newer."
  modinfo cdc_acm >/dev/null 2>&1 || grep -q cdc_acm "/lib/modules/$(uname -r)/modules.builtin" \
    || fail "this system has no driver for the receiver (cdc_acm)."

  local new
  new=$(mktemp)
  trap 'rm -f "$new"' RETURN
  curl -fsSL "$SOURCE/lanpilot_gps.py" -o "$new" || fail "the download failed."
  python3 -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' "$new" || fail "the download is damaged."
  sudo install -D -m 644 "$new" "$PROGRAM"

  sudo install -d -m 700 "$(dirname "$KEY")"
  if ! sudo test -s "$KEY"; then
    python3 -c 'import base64, secrets; print(base64.b32encode(secrets.token_bytes(16)).decode().rstrip("=").lower())' \
      | sudo sh -c "umask 077; cat > $KEY"
  fi
  # Extra options, such as LANPILOT_GPS_OPTIONS=--comma 172.20.10.4
  sudo test -e "$OPTIONS" || echo "LANPILOT_GPS_OPTIONS=" | sudo tee "$OPTIONS" >/dev/null

  # ModemManager would take the receiver for a modem and talk to it
  echo 'SUBSYSTEMS=="usb", ATTRS{idVendor}=="1546", ENV{ID_MM_DEVICE_IGNORE}="1"' | sudo tee "$RULE" >/dev/null
  sudo udevadm control --reload-rules
  sudo udevadm trigger --subsystem-match=tty

  # Lowest priority and a small share of the machine, so it can't hold up Jetlink's driving model
  sudo tee "$UNIT" >/dev/null <<UNIT_END
[Unit]
Description=Sends the USB GPS receiver's positions to the comma
StartLimitIntervalSec=0

[Service]
ExecStart=/usr/bin/python3 -u $PROGRAM --key-file \${CREDENTIALS_DIRECTORY}/key --cable-file /run/jetlink-extra/state.json \$LANPILOT_GPS_OPTIONS
EnvironmentFile=$OPTIONS
LoadCredential=key:$KEY
Restart=always
RestartSec=2
DynamicUser=yes
RuntimeDirectory=jetlink-extra
SupplementaryGroups=dialout
Nice=19
CPUWeight=1
CPUQuota=10%
IOSchedulingClass=idle
MemoryMax=64M
ProtectHome=yes
NoNewPrivileges=yes

[Install]
WantedBy=multi-user.target
UNIT_END
  sudo systemctl daemon-reload
  sudo systemctl enable --quiet lanpilot-gps
  sudo systemctl restart lanpilot-gps
  sleep 5
  sudo systemctl is-active --quiet lanpilot-gps || fail "it didn't start. See: journalctl -u lanpilot-gps -n 20"

  echo
  sudo journalctl -u lanpilot-gps -n 5 --no-pager -o cat
  echo
  echo "Installed. Now on the comma, with the car off, run:"
  echo "  cd /data/openpilot && python -m openpilot.sunnypilot.lanpilot.usb_gps pair $(sudo cat "$KEY")"
}

main "$@"
