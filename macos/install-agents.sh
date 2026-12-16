#!/bin/bash
# Run on the iMac as the logged-in user. Installs the three LaunchAgents.
set -eu
umask 077
base=$(cd "$(dirname "$0")" && pwd -P)
agents=$HOME/Library/LaunchAgents
domain=gui/$(id -u)
test "$(id -u)" != 0 || { echo 'Run as the normal user, not with sudo.' >&2; exit 1; }
test "$base" = "$HOME/imac27-control" || { echo 'Expected ~/imac27-control.' >&2; exit 1; }
case "$HOME" in *[\&\<\>\|\\]*) echo 'Unsupported home path.' >&2; exit 1 ;; esac
mkdir -p "$agents"
for name in dp-brightness wake keep-awake; do
    label=local.imac27.$name
    sed "s|@HOME@|$HOME|g" "$base/$label.plist.in" > "$agents/$label.plist"
    plutil -lint "$agents/$label.plist"
    launchctl bootout "$domain/$label" 2>/dev/null || true
    launchctl bootstrap "$domain" "$agents/$label.plist"
done
