#!/usr/bin/env bash
# Puts back the software that install.sh replaced. Run it on the comma, parked:
#   bash /data/openpilot/tools/lanpilot/restore.sh
set -euo pipefail

TARGET=/data/openpilot
BACKUP=/data/openpilot_before_lanpilot
OLD=/data/lanpilot_old
PARAMS=/data/params/d
KEPT=/data/lanpilot/settings_before_restore

fail() { echo "Stopped, nothing was changed: $*" >&2; exit 1; }

# With no manager running nothing can drive the car, and IsOffroad may be missing
parked() { [ "$(cat "$PARAMS/IsOffroad" 2>/dev/null)" = 1 ] || ! pgrep -f 'manager\.py' >/dev/null; }

main() {
  [ -d "$BACKUP/.git" ] || fail "there is no earlier software in $BACKUP."
  parked || fail "turn the car off first."

  # The earlier software deletes settings it doesn't know. install.sh puts these back.
  mkdir -p "$(dirname "$KEPT")"
  rm -rf "$KEPT"
  cp -rL "$PARAMS" "$KEPT"

  sudo rm -f /data/safe_staging/finalized/.overlay_consistent
  rm -rf "$OLD"
  if [ -e "$TARGET" ]; then mv "$TARGET" "$OLD"; fi
  mv "$BACKUP" "$TARGET"
  # Its old marker would let the next start swap in an update meant for LanPilot
  rm -f "$TARGET/.overlay_init"
  if [ -f /data/branch_before_lanpilot ]; then
    mv /data/branch_before_lanpilot "$PARAMS/UpdaterTargetBranch"
  else
    rm -f "$PARAMS/UpdaterTargetBranch"
  fi
  sync
  rm -rf "$OLD"

  echo "Done. Restarting with the earlier software."
  if [ "$(cat "$PARAMS/FamilyMode" 2>/dev/null)" = 1 ]; then
    echo "It has no Family Mode. Check alpha longitudinal in Settings > Developer before driving with family."
  fi
  sudo reboot
}

main
