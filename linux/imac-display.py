#!/usr/bin/env python3
"""Use DisplayPort audio for brightness and the existing Mac helper for source selection."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
CONFIG = Path.home() / '.config/imac27/ssh_config'
REMOTE = '/Library/PrivilegedHelperTools/imac27-control/control'
STATE = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'imac27-control'
SIDE_CONFIG = Path.home() / '.config/imac27/side-monitors.json'


def side_monitors():
    if not SIDE_CONFIG.exists():
        return []
    config = json.loads(SIDE_CONFIG.read_text())
    if not config.get('enabled'):
        return []
    return [monitor for monitor in config['monitors'] if monitor.get('enabled')]


def edid_identity(data):
    if len(data) < 128 or sum(data[:128]) % 256:
        raise ValueError('Invalid EDID')
    vendor = int.from_bytes(data[8:10], 'big')
    manufacturer = ''.join(chr(64 + ((vendor >> shift) & 31)) for shift in (10, 5, 0))
    serial = ''
    for start in (54, 72, 90, 108):
        descriptor = data[start:start + 18]
        if descriptor[:4] == b'\0\0\0\xff':
            serial = descriptor[5:18].decode('ascii', 'replace').strip(' \n\0')
    return manufacturer, int.from_bytes(data[10:12], 'little'), serial


def side_bus(monitor):
    expected = monitor['manufacturer'], monitor['product'], monitor['serial']
    matches = []
    for edid in Path('/sys/class/drm').glob('card*-*/edid'):
        try:
            if edid_identity(edid.read_bytes()) == expected:
                matches.append(edid.parent)
        except (OSError, ValueError):
            continue
    if len(matches) != 1:
        raise RuntimeError('Cannot uniquely identify ' + monitor['name'])
    connector = matches[0]
    auxiliaries = list(connector.glob('i2c-*'))
    bus_path = auxiliaries[0] if len(auxiliaries) == 1 else (connector / 'ddc').resolve(strict=True)
    match = re.fullmatch(r'i2c-(\d+)', bus_path.name)
    if match is None:
        raise RuntimeError('Cannot identify the DDC bus for ' + monitor['name'])
    return match.group(1)


def set_side_brightness(monitor, value):
    maximum = monitor['maximum']
    if not isinstance(value, int) or not 0 <= value <= maximum:
        raise RuntimeError('Invalid physical brightness target')
    bus = side_bus(monitor)
    # The monitor is already identified by EDID and every write is read back, so
    # skip ddcutil's own probing; it adds almost two seconds per call.
    prefix = ['/usr/bin/ddcutil', '--bus', bus, '--mccs', monitor['mccs'], '--skip-ddc-checks']
    write = subprocess.run(prefix + ['--noverify', 'setvcp', '10', str(value)],
                           text=True, capture_output=True, timeout=12)
    if write.returncode:
        raise RuntimeError(write.stderr.strip() or write.stdout.strip() or 'DDC write failed')
    read = subprocess.run(prefix + ['--brief', 'getvcp', '10'],
                          text=True, capture_output=True, timeout=12)
    match = re.search(r'^VCP 10 C (\d+) (\d+)$', read.stdout.strip(), re.M)
    if read.returncode or match is None:
        raise RuntimeError(read.stderr.strip() or read.stdout.strip() or 'DDC readback failed')
    current, observed_maximum = map(int, match.groups())
    if current != value or observed_maximum != maximum:
        raise RuntimeError('DDC readback differs for ' + monitor['name'])
    return dict(current=current, maximum=maximum, bus=int(bus), serial=monitor['serial'])


DP_SENDER = HERE / 'dp-send'
DP_STATE = STATE / 'dp-sent.json'


def last_sent():
    if DP_STATE.exists():
        data = json.loads(DP_STATE.read_text())
        value = data.get('percent')
        if data.get('transport') == 'displayport-audio' and type(value) is int and 1 <= value <= 100:
            return value
    return None


def relative_base():
    # Convert the last absolute command from any local client to the legacy 16-key scale.
    percent = last_sent()
    if percent is None:
        raise RuntimeError('Set a level first: imac-display brightness 1..15.')
    return round(percent * 15 / 100)


class Superseded(RuntimeError):
    """Another local brightness client replaced this target before transmission."""


def send_primary(action, level):
    percent = 100 if action == 'restore' else max(1, round(level * 100 / 15))
    sent = subprocess.run([str(DP_SENDER), str(percent)], capture_output=True,
                          text=True, timeout=15)
    if sent.returncode == 75:
        raise Superseded("Another command has already changed the target brightness.")
    if sent.returncode:
        raise RuntimeError(sent.stderr.strip() or sent.stdout.strip() or 'DisplayPort audio send failed')
    return dict(action=action, transport='displayport-audio', commanded_percent=percent,
                receiver_acknowledged=False)


@contextmanager
def locked(name):
    with (STATE / name).open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def write_side_group(monitors, action, level):
    outcomes = {}
    if monitors:
        with ThreadPoolExecutor(max_workers=len(monitors)) as executor:
            futures = {}
            for monitor in monitors:
                target = round(level * monitor['maximum'] / 15) if action == 'brightness' else monitor['original']
                futures[monitor['name']] = executor.submit(set_side_brightness, monitor, target)
            for name, future in futures.items():
                try:
                    outcomes[name] = future.result()
                except Exception as error:
                    outcomes[name] = dict(error=str(error))
    save_state('side-last-result.json', outcomes)
    return outcomes


def manual_side_group(monitors, action, level):
    with locked('side-io.lock'):
        # Synchronous commands hold the global operation lock. Any waiting key
        # target predates this command and must not overwrite its side result.
        with locked('side-request.lock'):
            request = read_state('side-target.json')
            if request and request.get('pending'):
                request.update(pending=False, superseded=True)
                save_state('side-target.json', request)
        return write_side_group(monitors, action, level)


def apply_group(action, level=None):
    monitors = side_monitors()
    if not monitors:
        return send_primary(action, level)
    with ThreadPoolExecutor(max_workers=1) as executor:
        side = executor.submit(manual_side_group, monitors, action, level)
        result = send_primary(action, level)
        result['side_monitors'] = side.result()
    return result


def brightness_notification(result):
    if 'commanded_percent' in result:
        message = 'Sent to the iMac over DP: %d %%' % result['commanded_percent']
    else:
        message = 'Backlight: %d / 15' % observed_level(result)
    errors = [name for name, value in result.get('side_monitors', {}).items() if value.get('error')]
    if errors:
        message += '; could not change: ' + ', '.join(errors)
    return message


def remote(*args):
    control_command = shlex.join(['sudo', '-n', REMOTE, *args])
    if args[0] in ('on', 'brightness', 'restore'):
        control_command = (
            '/usr/bin/touch "$HOME/imac27-control/monitor-enabled" && '
            '(/bin/launchctl kickstart gui/$(id -u)/local.imac27.keep-awake >/dev/null 2>&1 || true) && '
            + control_command)
    elif args[0] == 'off':
        control_command = (
            '/bin/rm -f "$HOME/imac27-control/monitor-enabled"; '
            '/bin/launchctl kill SIGTERM gui/$(id -u)/local.imac27.keep-awake >/dev/null 2>&1 || true; '
            + control_command)
    result = subprocess.run(
        ['/usr/bin/ssh', '-F', str(CONFIG), 'imac27',
         control_command],
        text=True, capture_output=True, timeout=25)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or 'SSH command failed')
    try:
        return json.loads(result.stdout)
    except ValueError as error:
        raise RuntimeError('Unexpected reply from iMac: ' + result.stdout.strip()) from error


def save_state(name, value):
    with tempfile.NamedTemporaryFile('w', dir=STATE, delete=False) as stream:
        temporary = stream.name
        json.dump(value, stream, sort_keys=True)
        stream.write('\n')
    os.replace(temporary, STATE / name)


def read_state(name):
    path = STATE / name
    return json.loads(path.read_text()) if path.exists() else None


def observed_level(result):
    registers = result.get('after', result.get('registers', {}))
    return int(registers['MVBO'], 16) >> 12


def side_worker(worker):
    while True:
        # Check the current request *after* acquiring the DDC lock, so a
        # synchronous restore can invalidate an old waiting request safely.
        with locked('side-io.lock'):
            with locked('side-request.lock'):
                request = read_state('side-target.json')
                if not request or not request.get('pending'):
                    worker.close()
                    return 0
                desired = request['desired']
            try:
                outcomes = write_side_group(side_monitors(), 'brightness', desired)
            except Exception as error:
                outcomes = {'DDC': dict(error=str(error))}
                save_state('side-last-result.json', outcomes)
            with locked('side-request.lock'):
                latest = read_state('side-target.json')
                if latest['desired'] == desired:
                    latest.update(pending=False, results=outcomes)
                    save_state('side-target.json', latest)
                    worker.close()
                    break
    errors = [name for name, value in outcomes.items() if value.get('error')]
    if errors and latest.get('notify'):
        notify('Could not change brightness: ' + ', '.join(errors))
    return 0


def run_worker(fd):
    # The key client passes the worker lock, already held, as this descriptor.
    with os.fdopen(int(fd), 'a') as worker:
        return side_worker(worker)


def notify(message):
    try:
        subprocess.run(['/usr/bin/notify-send', '-a', 'iMac', '-t', '3500',
                        'iMac', message], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        pass


def set_sway_power(enabled):
    environment = os.environ.copy()
    if not environment.get('SWAYSOCK'):
        runtime = Path('/run/user') / str(os.getuid())
        sockets = [p for p in runtime.glob('sway-ipc.*.sock') if p.is_socket()]
        if len(sockets) != 1:
            return False
        environment['SWAYSOCK'] = str(sockets[0])
    try:
        result = subprocess.run(
            ['/usr/bin/swaymsg', '-r',
             'output "Apple Computer Inc Color LCD Unknown" power ' + ('on' if enabled else 'off')],
            env=environment, text=True, capture_output=True, timeout=3)
        replies = json.loads(result.stdout)
        return result.returncode == 0 and bool(replies) and all(r.get('success') for r in replies)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def main():
    if len(sys.argv) == 3 and sys.argv[1] == '--side-worker':
        return run_worker(sys.argv[2])
    parser = argparse.ArgumentParser(prog='imac-display', description=__doc__)
    parser.add_argument('--notify', action='store_true', help='show a desktop notification')
    parser.add_argument('--queue', action='store_true', help='fast up/down for key bindings (handled by the imac-display client)')
    parser.add_argument('action', choices=('status', 'dp-status', 'on', 'off', 'brightness', 'up', 'down', 'restore'))
    parser.add_argument('level', nargs='?', type=int)
    args = parser.parse_args()
    if args.action == 'brightness':
        if args.level is None or not 0 <= args.level <= 15:
            parser.error('brightness requires a level from 0 to 15')
    elif args.level is not None:
        parser.error('only brightness accepts a level')
    if args.queue:
        parser.error('--queue accepts only up or down, optionally with --notify')
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        if args.action == 'dp-status':
            print(json.dumps(dict(transport='displayport-audio', commanded_percent=last_sent(),
                                  receiver_acknowledged=False)))
            return 0
        with (STATE / 'lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError('The previous backlight change is still running.') from error
            action, level = args.action, args.level
            if action in ('up', 'down'):
                current = relative_base()
                level = max(0, min(15, current + (1 if action == 'up' else -1)))
                action = 'brightness'
            if action == 'off' and not set_sway_power(False):
                raise RuntimeError('Could not turn the DP output off in Sway.')
            if action == 'on':
                set_sway_power(True)
            try:
                result = apply_group(action, level) if action in ('brightness', 'restore') else remote(action)
            except Exception:
                if action == 'off':
                    set_sway_power(True)
                raise
            save_state('last-result.json', result)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            if action == 'on':
                set_sway_power(True)
            if args.notify:
                if action == 'off':
                    notify('Showing macOS on the iMac')
                else:
                    notify(brightness_notification(result))
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        print('imac-display: ' + str(error), file=sys.stderr)
        if args.notify:
            notify(str(error))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
