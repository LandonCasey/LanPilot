#!/usr/bin/env bash
# For an update that won't start: puts back the version from before it, without a download.
# Run it over ssh, parked:
#   bash /data/openpilot/tools/lanpilot/go_back.sh
# The comma keeps that version only until an update has started once. After that, pick the
# "previous" branch in Settings > Software, or run: install.sh previous
set -euo pipefail

TARGET=/data/openpilot
STAGING=/data/safe_staging
BEFORE="$STAGING/old_openpilot"
BAD="$STAGING/bad_openpilot"
PARAMS=/data/params/d

fail() { echo "Stopped, nothing was changed: $*" >&2; exit 1; }

# With no manager running nothing can drive the car, and IsOffroad may be missing
parked() { [ "$(cat "$PARAMS/IsOffroad" 2>/dev/null)" = 1 ] || ! pgrep -f 'manager\.py' >/dev/null; }

main() {
  [ -d "$BEFORE/.git" ] || fail "the version from before the update is gone. Try: bash $TARGET/tools/lanpilot/install.sh previous"
  parked || fail "turn the car off first."

  sudo rm -f "$STAGING/finalized/.overlay_consistent"
  sudo rm -rf "$BAD"
  if [ -e "$TARGET" ]; then mv "$TARGET" "$BAD"; fi
  mv "$BEFORE" "$TARGET"
  # or the updater would fetch the same bad update again, and the next start would install it
  printf 1 > "$PARAMS/DisableUpdates"
  sync
  sudo rm -rf "$BAD"

  echo "Done. Restarting with the version from before the update."
  echo "Updates are now off. When a fix is out: Settings > Software > Disable Updates (needs Show Advanced Controls)."
  sudo reboot
}

main
