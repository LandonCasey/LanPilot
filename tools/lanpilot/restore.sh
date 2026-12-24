#!/usr/bin/env bash
# Puts back the software that install.sh replaced. Run it on the comma, parked:
#   bash /data/openpilot/tools/lanpilot/restore.sh
set -euo pipefail

TARGET=/data/openpilot
BACKUP=/data/openpilot_before_lanpilot
OLD=/data/lanpilot_old
PARAMS=/data/params/d

fail() { echo "Stopped, nothing was changed: $*" >&2; exit 1; }

main() {
  [ -d "$BACKUP/.git" ] || fail "there is no earlier software in $BACKUP."
  [ "$(cat "$PARAMS/IsOffroad" 2>/dev/null)" = 1 ] || fail "turn the car off first."

  sudo rm -f /data/safe_staging/finalized/.overlay_consistent
  rm -rf "$OLD"
  if [ -e "$TARGET" ]; then mv "$TARGET" "$OLD"; fi
  mv "$BACKUP" "$TARGET"
  if [ -f /data/branch_before_lanpilot ]; then
    mv /data/branch_before_lanpilot "$PARAMS/UpdaterTargetBranch"
  else
    rm -f "$PARAMS/UpdaterTargetBranch"
  fi
  sync
  rm -rf "$OLD"

  echo "Done. Restarting with the earlier software."
  sudo reboot
}

main
