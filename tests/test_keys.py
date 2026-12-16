#!/usr/bin/env python3
"""Run the real client, carrier and side worker against a fake audio sink and monitor.

Needs NumPy and a built client: cargo build --release --manifest-path linux/client/Cargo.toml
"""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'common'))
import numpy as np
import fast_wire

# Plays at the real sample rate, like the sound card, and records what it played.
PW_CAT = """#!/usr/bin/env python3
import os, sys, time
out = open(os.environ['PLAYED'], 'ab', buffering=0)
start, done = time.monotonic(), 0
while True:
    block = os.read(0, 960)
    if not block:
        break
    out.write(block)
    done += len(block)
    time.sleep(max(0, start + done / 192000 - time.monotonic()))
"""
# Replace only the hardware lookups.
CARRIER = "panel_is_on = lambda: True\ntarget = lambda: (1, 'FL,FR', 0.01, True)\n"
SIDE = """
def set_side_brightness(monitor, value):
    import time
    with (STATE / 'side-log').open('a') as log:
        log.write('%d\\n' % value)
    time.sleep(0.25)
    return dict(current=value, maximum=100)
"""


def patched(source, target, extra):
    code, anchor = source.read_text(), source.read_text().rindex('if __name__')
    target.write_text(code[:anchor] + extra + code[anchor:])
    target.chmod(0o700)


def wait(check, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return
        time.sleep(0.005)
    raise AssertionError('timeout at line %d' % sys._getframe(1).f_lineno)


def main(tmp):
    lib, home, state = tmp / 'lib', tmp / 'home', tmp / 'state/imac27-control'
    for path in (lib, home / '.config/imac27', state):
        path.mkdir(parents=True)
    client = lib / 'imac-display'
    shutil.copy(ROOT / 'linux/client/target/release/imac-display', client)
    os.link(client, lib / 'dp-send')
    patched(ROOT / 'linux/dp-carrier', lib / 'dp-carrier', CARRIER)
    patched(ROOT / 'linux/imac-display.py', lib / 'imac-display.py', SIDE)
    for path in (*ROOT.glob('common/*.py'), ROOT / 'linux/panel.py', ROOT / 'linux/imac_sink.py'):
        shutil.copy(path, lib)
    (lib / 'pw-cat').write_text(PW_CAT)
    (lib / 'notify-send').write_text('#!/bin/sh\necho "$6" >> "$PLAYED.notes"\n')
    for name in ('pw-cat', 'notify-send'):
        (lib / name).chmod(0o700)
    key = os.urandom(32)
    (lib / 'pair.key').write_bytes(key)
    (home / '.config/imac27/side-monitors.json').write_text(json.dumps(dict(enabled=True, monitors=[
        dict(enabled=True, name='Side', maximum=100, original=85)])))
    played = tmp / 'played'
    env = dict(os.environ, HOME=str(home), XDG_STATE_HOME=str(tmp / 'state'), PLAYED=str(played),
               IMAC27_RUNTIME=str(tmp / 'run'), PATH=f"{lib}:{os.environ['PATH']}", PYTHONDONTWRITEBYTECODE='1')

    def start(*args):
        return subprocess.Popen(args, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def run(*args):
        process = start(*args)
        out, err = process.communicate(timeout=10)
        return process.returncode, out.strip(), err.strip()

    def commands():
        """What a receiver decodes, with repeated copies removed."""
        audio = np.frombuffer(played.read_bytes()[:played.stat().st_size // 4 * 4], '<i2')[::2] / 32768
        packets = fast_wire.FastDecoder(key).feed(audio.astype(np.float32))
        return [p for n, p in enumerate(packets) if p not in packets[:n]]

    def sent():
        return json.loads((state / 'dp-sent.json').read_text())['percent']

    press = [str(client), '--notify', '--queue']
    code, _, error = run(*press, 'up')
    assert code == 1 and error, 'no carrier must be an error'
    carrier = start(str(lib / 'dp-carrier'))
    try:
        wait(lambda: played.exists() and played.stat().st_size > 20000)
        code, _, error = run(*press, 'up')
        assert code == 1 and 'Set a level first' in error
        assert run(str(lib / 'dp-send'), '20') == (0, 'sent 20', '')
        assert run(str(lib / 'dp-send'), '101')[0] == 1
        assert run(*press, 'up')[0] == 0 and sent() == 27

        # A held key: 30 repeats, faster than one frame each.
        first, begun = len(commands()), time.monotonic()
        held = []
        for _ in range(30):
            held.append(start(*press, 'down' if len(held) >= 15 else 'up'))
            time.sleep(0.025)
        assert all(process.wait(10) == 0 for process in held)
        elapsed = time.monotonic() - begun
        time.sleep(0.25)
        steps = [percent for percent, _ in commands()[first:]]
        # Up from 4 stops at 15 (100 %), then 15 steps down reach level 0 (1 %).
        assert sent() == steps[-1] == 1, steps
        assert len(steps) >= 8 and 100 in steps, steps
        print(f'30 key repeats in {elapsed:.2f} s: {len(steps)} intact packets, final level correct.')
        wait(lambda: not json.loads((state / 'side-target.json').read_text())['pending'])
        side = [int(v) for v in (state / 'side-log').read_text().split()]
        assert side[-1] == 0 and len(side) < len(steps), side

        # An absolute command replaces a frame on the wire and any waiting step.
        before = len(commands())
        racing = [start(*press, 'up'), start(*press, 'up')]
        time.sleep(0.02)
        assert run(str(lib / 'dp-send'), '55')[0] == 0
        assert all(process.wait(10) == 0 for process in racing)
        time.sleep(0.25)
        assert commands()[-1][0] == sent() == 55 and len(commands()) > before

        # Back-to-back completed commands must all reach the receiver.
        before = len(commands())
        for percent in (10, 20, 30, 40, 50):
            assert run(str(lib / 'dp-send'), str(percent))[0] == 0
        time.sleep(0.25)
        assert [p for p, _ in commands()[before:]] == [10, 20, 30, 40, 50], commands()[before:]
        assert run(str(client), 'dp-status')[0] == 0, 'other actions go to imac-display.py'

        # Blank, then wake with the ticket that wake-on-input would send.
        def wake():
            stat = (state / 'dp-screen-sent.json').stat()
            with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as link:
                link.settimeout(3)
                link.connect(str(tmp / 'run/control.sock'))
                link.sendall(b'wake:%d:%d' % (stat.st_ino, stat.st_mtime_ns))
                return link.recv(128)
        assert run(str(lib / 'dp-send'), 'off') == (0, 'sent 101', '')
        assert wake() == b'sent 102' and wake() == b'superseded'
        assert run(str(lib / 'dp-send'), 'off')[0] == 0
        assert run(*press, 'up')[0] == 0 and sent() == 60, 'a key continues from the last lit level'
        assert wake() == b'superseded', 'old activity must not override a newer key'
        time.sleep(0.25)
        assert [p for p, _ in commands()[-4:]] == [101, 102, 101, 60]
        print('Absolute commands take priority; back-to-back commands all arrive.')
    finally:
        carrier.terminate()
        print(carrier.communicate(timeout=5)[1], end='', file=sys.stderr)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory:
        main(Path(directory))
