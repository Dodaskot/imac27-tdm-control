# iMac 27" (Mid 2010) backlight control from Linux in Target Display Mode

When an iMac11,3 is used as an external monitor, it does not answer DDC/CI, so
`ddcutil` cannot change its brightness. This project sends brightness commands
**through the DisplayPort cable itself, as very quiet audio**. A small receiver on
the iMac decodes them and sets the real backlight through the SMC.

No network is needed after setup. SSH is used for installation, checks, and
switching the iMac between Linux and its own macOS.

> **AI-assisted development.** The code was written with heavy use of AI coding
> assistants (Codex and Claude). See [Test status](#test-status) for what has and
> has not been tested on hardware.

## How it works

```
key -> imac-display -> dp-carrier == DisplayPort audio ==> dp-receive -> apply-dp -> tdm-backlight -> SMC
       '----------- Linux -------'                         '------------------ iMac ------------------'
```

1. `imac-display` (a small Rust client) sends a key step or a level to `dp-carrier`
   over a local socket.
2. `dp-carrier` is a user service that keeps an audio stream to the iMac open and
   normally plays silence. It encodes a command as four tones between 17 and 20 kHz at
   about -67 dBFS. A packet lasts 64 ms and is repeated at least three times, unless a
   newer command replaces it. It holds the level, a counter and a signature made with
   the pairing key.
3. `dp-receive` on the iMac listens to the digital input, decodes the tones and checks
   the signature.
4. `apply-dp` calls the root-owned `tdm-backlight` helper, which writes the SMC
   backlight register `MVBO` and reads it back. This changes the real backlight, not
   the picture.

Other monitors can follow the same level over DDC/CI through `ddcutil`. After
`imac-screen off`, `wake-on-input` restores the backlight on the next mouse or
keyboard activity.

## Limitations

- **Only the iMac11,3 (27-inch, Mid 2010) with macOS 10.13.6.** Other models and
  macOS versions are refused because their SMC behaviour has not been checked.
- **The macOS installers in this repository have not been run on a Mac yet.** See
  [Test status](#test-status).
- The link is one-way. Linux knows what it sent, not what the iMac applied. If the
  level is changed on the iMac itself, the next key step continues from the old value.
- The iMac must be awake with a user logged in to macOS.
- The iMac's DisplayPort audio output must be available in PipeWire, unmuted and not at
  zero volume. It stays open all the time, so it does not suspend. It does not have to
  be the default output.
- Exactly one such iMac can be connected, and commands are sent only while your
  session is active on the local seat (`seat0`).
- `imac-display on` and `off` need the network, because they use SSH. `off` also needs
  Sway; with other compositors it stops with an error.
- `imac-screen off` needs the one-time `enable-screen` check. Waking on input needs a
  compositor with `ext-idle-notify-v1` version 2.
- Right after the cable is connected, the first command can take several seconds.

## Requirements

| Side | Needed |
| --- | --- |
| iMac | macOS 10.13.6 with its system Python 2.7, Remote Login enabled for setup, an administrator password |
| Linux | PipeWire (`pw-cat`, `pactl`), systemd, Python 3 |
| Build | Rust 1.89 or newer, C compiler, `pkg-config`, `wayland-client`, `wayland-scanner`, `wayland-protocols`, `libsystemd` |
| Setup | `curl`, `unzip`, OpenSSH |
| Optional | `ddcutil` for other monitors, `notify-send` for notifications |

## Install

1. On the iMac, enable *System Preferences > Sharing > Remote Login*. Then, on Linux,
   create a key for it and check the host fingerprint when asked:

   ```sh
   ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519_imac27
   ssh-copy-id -i ~/.ssh/id_ed25519_imac27.pub MAC_USER@IMAC_ADDRESS
   ```

2. Install the Linux side. It needs no root, starts nothing, refuses to replace files
   it did not create, and generates a random pairing key:

   ```sh
   git clone https://github.com/Dodaskot/imac27-tdm-control
   cd imac27-tdm-control
   ./install-linux.sh
   ```

3. Put the iMac address and user into `~/.config/imac27/ssh_config`, then install the
   iMac side:

   ```sh
   ./deploy-macos.sh
   ```

   This copies the receiver and the pairing key to the iMac and asks for the Mac
   administrator password. It downloads `smc` from the official smcFanControl 2.6
   release and checks its SHA-256.

4. Start the services:

   ```sh
   systemctl --user daemon-reload
   systemctl --user enable --now imac-dp-carrier.service imac-wake-on-input.service
   ```

5. Switch the iMac to the Linux picture, set a first level and check the result:

   ```sh
   ~/.local/bin/imac-display on
   ~/.local/bin/imac-display brightness 8
   ~/.local/lib/imac27-control/verify-brightness
   ~/.local/lib/imac27-control/enable-screen      # only for imac-screen off/on
   ```

If something does not work, start with
`journalctl --user -u imac-dp-carrier.service`.

## Use

| Command | Effect |
| --- | --- |
| `imac-display brightness 0..15` | Set the level (also on configured side monitors) |
| `imac-display up` / `down` | Change by one step; add `--queue` for key repeat |
| `imac-display restore` | iMac to 100 %, side monitors to their `original` value |
| `imac-display dp-status` | Last level sent |
| `imac-display on` / `off` | Switch the iMac to Linux / back to macOS (SSH) |
| `imac-screen off` / `on` | Blank / restore the backlight, keeping the video link up |

[examples/sway.conf](examples/sway.conf) has key bindings. For keys use `--notify --queue up` and
`--notify --queue down`: they go straight to the running service. To control other
monitors over DDC/CI, edit `~/.config/imac27/side-monitors.json`.

## Latency

Measured on one machine with the packet decoded again at the DisplayPort audio sink,
so without the iMac's own processing time:

| Action | Median |
| --- | --- |
| Brightness key to complete packet | about 90 ms (64 ms of it is the packet itself) |
| Brightness key to confirmed DDC/CI change on a side monitor | about 190 ms |

`linux/client` is a small Rust program that starts in about a millisecond. It sends
key steps to `dp-carrier`, which merges repeats while a key is held.

## Security

- `pair.key` is a secret. It is created per installation and ignored by Git.
- Commands carry a 32-bit HMAC tag and an 8-bit counter. This prevents accidental
  triggering by normal audio. It is not protection against someone who can record
  and replay the DisplayPort signal.
- The iMac user gets passwordless `sudo` for two root-owned helpers. They accept a
  fixed list of actions and write only the `MVBO`, `MVHR` and `MVMR` SMC keys.
- Writing SMC keys is at your own risk.

## Test status

The original single-machine setup has been used on one iMac11,3 with Arch Linux:
brightness, blanking and waking were confirmed by SMC readback. The faster Linux client
and carrier came later; they were checked at the DisplayPort audio sink, not by SMC readback.

This published version replaces machine-specific paths, users and the panel EDID
hash with generic ones, and has new installers. **The new macOS installers have not
been run on a Mac yet.**

Tests that need no iMac:

```sh
python3 tests/test_wire.py          # needs NumPy
cargo build --release --locked --manifest-path linux/client/Cargo.toml
python3 tests/test_keys.py          # needs NumPy
```

## Uninstall

Linux: disable both user services, then remove `~/.local/lib/imac27-control`, the two
links in `~/.local/bin`, both unit files, `~/.config/imac27` and
`~/.local/state/imac27-control`.

iMac: `launchctl bootout gui/$(id -u)/local.imac27.NAME` for `dp-brightness`, `wake`
and `keep-awake`, and delete their files in `~/Library/LaunchAgents`. Then remove
`~/imac27-control`, `/etc/sudoers.d/imac27-control`,
`/Library/PrivilegedHelperTools/imac27-control` and `/private/var/db/imac27-control`.
If `/etc/sudoers` contains the `# iMac27 display control` include, remove it with
`visudo` **before** deleting the rule file.

## License

GPL-2.0, see [LICENSE](LICENSE). `smc` is part of
[smcFanControl](https://github.com/hholtmann/smcFanControl) and is not included here.
