#!/bin/sh
# Install the Linux side for the current user. Does not need root and starts nothing.
set -eu
umask 077
src=$(cd "$(dirname "$0")" && pwd -P)
lib=$HOME/.local/lib/imac27-control
bin=$HOME/.local/bin
units=$HOME/.config/systemd/user
[ "$(id -u)" != 0 ] || { echo 'Run as your normal user.' >&2; exit 1; }

# Refuse to replace anything that this installer did not create.
for name in imac-display imac-screen; do
    if [ -e "$bin/$name" ] || [ -L "$bin/$name" ]; then
        [ "$(readlink "$bin/$name" || :)" = "$lib/$name" ] || {
            echo "$bin/$name already exists; move it away first." >&2; exit 1; }
    fi
done
for unit in imac-dp-carrier.service imac-wake-on-input.service; do
    if [ -e "$units/$unit" ] && ! cmp -s "$units/$unit" "$src/systemd/$unit"; then
        echo "$units/$unit differs; move it away first." >&2; exit 1
    fi
done

mkdir -p "$lib" "$bin" "$units" "$HOME/.config/imac27"
cargo build --release --locked --manifest-path "$src/linux/client/Cargo.toml"
# One client under two names; it finds its neighbours through /proc/self/exe.
install -m 700 "$src/linux/client/target/release/imac-display" "$lib/imac-display"
ln -f "$lib/imac-display" "$lib/dp-send"
for name in dp-carrier enable-screen imac-display.py imac-screen verify-brightness \
            verify-dp wake-on-input build-wake-activity; do
    install -m 700 "$src/linux/$name" "$lib/$name"
done
for name in linux/imac_sink.py linux/panel.py linux/verify_link.py linux/wake-activity.c \
            common/dp_wire.py common/fast_wire.py; do
    install -m 600 "$src/$name" "$lib/"
done
"$lib/build-wake-activity"
if [ ! -e "$lib/pair.key" ]; then
    head -c 32 /dev/urandom > "$lib/pair.key.new"
    mv "$lib/pair.key.new" "$lib/pair.key"
fi
[ "$(wc -c < "$lib/pair.key")" -eq 32 ] || { echo 'Invalid pair.key.' >&2; exit 1; }
for name in imac-display imac-screen; do ln -sfn "$lib/$name" "$bin/$name"; done
for unit in imac-dp-carrier.service imac-wake-on-input.service; do
    install -m 644 "$src/systemd/$unit" "$units/$unit"
done
for name in ssh_config side-monitors.json; do
    [ -e "$HOME/.config/imac27/$name" ] || install -m 600 "$src/examples/$name" "$HOME/.config/imac27/$name"
done
cat <<'M'
Installed. Next:
  1. Edit ~/.config/imac27/ssh_config, then run ./deploy-macos.sh
  2. systemctl --user daemon-reload
     systemctl --user enable --now imac-dp-carrier.service imac-wake-on-input.service
M
