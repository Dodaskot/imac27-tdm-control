#!/bin/bash
# Run on the iMac through sudo. Installs two root-owned helpers and a sudo rule for them only.
set -eu
umask 077
export PATH=/usr/bin:/bin:/usr/sbin:/sbin LC_ALL=C

src=$(cd "$(dirname "$0")" && pwd -P)
bundle=/Library/PrivilegedHelperTools/imac27-control
state=/private/var/db/imac27-control
rule=/private/etc/sudoers.d/imac27-control
smc_sha=a87e79dc834adaf1882954cf151d8d0d3714dd3bad5c6bf9b591562bf6f2832e
user=${SUDO_USER:-}

test "$(id -u)" = 0 || { echo 'Run this installer with sudo.' >&2; exit 1; }
[[ "$user" =~ ^[A-Za-z0-9_][A-Za-z0-9._-]*$ ]] && test "$user" != root || {
    echo 'Run with sudo from the account that will use the display.' >&2; exit 1; }
test "$(sysctl -n hw.model)" = iMac11,3 || { echo 'Only iMac11,3 is supported.' >&2; exit 1; }
test "$(sw_vers -productVersion)" = 10.13.6 || { echo 'Only macOS 10.13.6 is supported.' >&2; exit 1; }
for path in "$bundle" "$state" "$rule"; do
    test ! -e "$path" && test ! -L "$path" || {
        echo "$path already exists; remove the old installation first." >&2; exit 1; }
done

install -d -o root -g wheel -m 755 /Library/PrivilegedHelperTools "$bundle"
install -d -o root -g wheel -m 700 "$state"
install -o root -g wheel -m 755 "$src/smc" "$bundle/smc"
# Check the root-owned copy, not the user-writable source.
test "$(shasum -a 256 "$bundle/smc" | cut -d' ' -f1)" = "$smc_sha" || {
    rm -rf "$bundle" "$state"; echo 'Unexpected smc binary.' >&2; exit 1; }
install -o root -g wheel -m 755 "$src/control-macos.py" "$bundle/control"
install -o root -g wheel -m 755 "$src/tdm_backlight.py" "$bundle/tdm-backlight"
"$bundle/control" capture > "$state/initial-status.json"

cp -p /private/etc/sudoers "$state/sudoers.before"
printf '%s ALL=(root) NOPASSWD: %s/control, %s/tdm-backlight\n' "$user" "$bundle" "$bundle" > "$state/sudoers.rule"
visudo -c -f "$state/sudoers.rule"
install -d -o root -g wheel -m 755 /private/etc/sudoers.d
install -o root -g wheel -m 440 "$state/sudoers.rule" "$rule"
if ! grep -Eq '^[[:space:]]*[#@]includedir[[:space:]]+(/private)?/etc/sudoers[.]d/?[[:space:]]*$' /private/etc/sudoers; then
    cp -p /private/etc/sudoers "$state/sudoers.with-include"
    printf '\n# iMac27 display control\n#include %s\n' "$rule" >> "$state/sudoers.with-include"
    visudo -c -f "$state/sudoers.with-include"
    install -o root -g wheel -m 440 "$state/sudoers.with-include" /private/etc/sudoers
fi
if ! visudo -c || ! sudo -u "$user" sudo -n "$bundle/tdm-backlight" capabilities; then
    install -o root -g wheel -m 440 "$state/sudoers.before" /private/etc/sudoers
    rm -f "$rule"
    echo 'The sudoers change was rolled back.' >&2
    exit 1
fi
echo 'Installed. No SMC values have been changed.'
