#!/bin/sh
# Copy the receiver and this pair's key to the iMac and install its helpers.
set -eu
umask 077
src=$(cd "$(dirname "$0")" && pwd -P)
key=$HOME/.local/lib/imac27-control/pair.key
config=$HOME/.config/imac27/ssh_config
zip_url=https://github.com/hholtmann/smcFanControl/releases/download/2.6/smcfancontrol_2_6.zip
zip_sha=7662058e618537eb466307e3b12e540b857e61392646a5b09df51bec9ad6da38
smc_sha=a87e79dc834adaf1882954cf151d8d0d3714dd3bad5c6bf9b591562bf6f2832e
[ -f "$key" ] || { echo 'Run ./install-linux.sh first.' >&2; exit 1; }
! grep -Eq 'IMAC_ADDRESS|MAC_USER' "$config" || { echo "Edit $config first." >&2; exit 1; }

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/stage"
# smc is a separate GPL-2.0 program, so fetch the official build instead of shipping it.
curl -fsSL -o "$work/smc.zip" "$zip_url"
echo "$zip_sha  $work/smc.zip" | sha256sum -c --quiet
unzip -p "$work/smc.zip" smcFanControl.app/Contents/Resources/smc > "$work/stage/smc"
echo "$smc_sha  $work/stage/smc" | sha256sum -c --quiet
cp "$src"/macos/* "$src"/common/*.py "$key" "$work/stage/"
chmod 700 "$work"/stage/*
chmod 600 "$work/stage/pair.key"

tar -C "$work/stage" -cf - . | ssh -F "$config" imac27 \
    'umask 077; mkdir -p "$HOME/imac27-control" && tar -C "$HOME/imac27-control" -xf -'
echo 'sudo on the iMac will ask for the Mac administrator password.'
ssh -t -F "$config" imac27 'sudo /bin/bash "$HOME/imac27-control/install-root.sh"'
ssh -F "$config" imac27 '/bin/bash "$HOME/imac27-control/install-agents.sh"'
echo 'Done. Check with ~/.local/lib/imac27-control/verify-brightness'
