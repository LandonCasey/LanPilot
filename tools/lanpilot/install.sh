#!/usr/bin/env bash
# Puts LanPilot on a comma that already runs openpilot or a fork of it. Run it on the comma, parked:
#   curl -fsSL https://raw.githubusercontent.com/LandonCasey/LanPilot/develop/tools/lanpilot/install.sh | bash
# The software that was there is kept in /data/openpilot_before_lanpilot, and restore.sh puts it back.
set -euo pipefail

REPO="https://github.com/LandonCasey/LanPilot.git"
BRANCH="${1:-develop}"
TARGET=/data/openpilot
BACKUP=/data/openpilot_before_lanpilot
NEW=/data/lanpilot_new
PARAMS=/data/params/d
MIN_FREE_GB=8

fail() { echo "Stopped, nothing was changed: $*" >&2; exit 1; }

# In a function, so bash has read all of it before any of it runs
main() {
  [ -f /AGNOS ] || fail "this isn't a comma."
  [ -d "$TARGET/.git" ] || fail "$TARGET has no openpilot in it."
  [ "$(cat "$PARAMS/IsOffroad" 2>/dev/null)" = 1 ] || fail "turn the car off first."

  rm -rf "$NEW"
  local free_gb
  free_gb=$(( $(df --output=avail -k /data | tail -1) / 1024 / 1024 ))
  [ "$free_gb" -ge "$MIN_FREE_GB" ] || fail "it needs $MIN_FREE_GB GB free, and there are $free_gb."

  echo "Downloading LanPilot ($BRANCH). This can take a while on slow Wi-Fi."
  export GIT_LFS_SKIP_SMUDGE=1
  git clone --depth 1 --branch "$BRANCH" --recurse-submodules --shallow-submodules "$REPO" "$NEW" || fail "the download failed."
  # The on-device updater follows every branch, not only the one that was cloned
  git -C "$NEW" config --replace-all remote.origin.fetch "+refs/heads/*:refs/remotes/origin/*"
  (cd "$NEW" && ./tools/lfs.sh pull) || fail "downloading the models and images failed."

  [ "$(cat "$PARAMS/IsOffroad" 2>/dev/null)" = 1 ] || fail "the car was turned on during the download."

  # A finished update of the old software must not replace LanPilot at the next boot
  sudo rm -f /data/safe_staging/finalized/.overlay_consistent
  if [ -e "$BACKUP" ]; then
    # Installed before: the backup is the software from before LanPilot, so keep that one
    rm -rf "$TARGET"
  else
    cp "$PARAMS/UpdaterTargetBranch" /data/branch_before_lanpilot 2>/dev/null || true
    mv "$TARGET" "$BACKUP"
  fi
  mv "$NEW" "$TARGET"
  printf '%s' "$BRANCH" > "$PARAMS/UpdaterTargetBranch"
  sync

  echo "Done. Restarting. The first start updates the comma's system and builds LanPilot, so leave it plugged in."
  sudo reboot
}

main
