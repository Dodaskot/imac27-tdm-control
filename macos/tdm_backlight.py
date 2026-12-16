#!/usr/bin/python -EsS
"""Brightness-only adapter for a Mid 2010 iMac displaying its Mini DisplayPort input."""
from __future__ import print_function

import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
import tempfile
import plistlib

SMC = '/Library/PrivilegedHelperTools/imac27-control/smc'
LOCK = '/private/var/db/imac27-control/lock'
# This setup previously used levels 0fff through ffff. Keep the lowest nonblack
# setting in ordinary operation while allowing exact restoration during a test.
LOW = 0x0fff
HIGH = 0xffff
STATE = '/private/var/db/imac27-control'
LIT = STATE + '/dp-last-lit'
QUALIFIED = STATE + '/dp-blank-v2-qualified'
ENV = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'LC_ALL': 'C'}


def command(args):
    process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV)
    output = process.communicate()[0].decode('ascii', 'replace').strip()
    # The SMC client can print a permission/driver error and still return zero.
    if process.returncode or re.search(r'error|failed|not found', output, re.I):
        raise RuntimeError('%s: %s' % (args[0], output))
    return output


def read_key(key, size):
    output = command([SMC, '-k', key, '-r'])
    pattern = r'^\s*' + key + r'\s+\[[^]]+\].*\(bytes\s+([a-fA-F0-9 ]+)\)\s*$'
    match = re.match(pattern, output)
    if not match:
        raise RuntimeError('Unexpected SMC reply for ' + key)
    raw = match.group(1).split()
    if len(raw) != size or any(not re.match(r'^[0-9a-fA-F]{2}$', b) for b in raw):
        raise RuntimeError('Unexpected SMC value for ' + key)
    return int(''.join(raw), 16)


def status():
    raw = read_key('MVBO', 2)
    percent = max(1, min(100, 1 + ((raw - LOW) * 99 + (HIGH - LOW) // 2) // (HIGH - LOW)))
    return {'MVBO': '%04x' % raw, 'percent': percent if raw else 0,
            'MVHR': '%02x' % read_key('MVHR', 1), 'MVDS': '%02x' % read_key('MVDS', 1)}


def active(state):
    if (state['MVHR'], state['MVDS']) != ('01', '2a'):
        raise RuntimeError('iMac is not in the qualified active Target Display Mode state')


def write_brightness(raw):
    if not 0 <= raw <= HIGH:
        raise ValueError('Invalid raw brightness')
    command([SMC, '-k', 'MVBO', '-w', '%04x' % raw])
    if read_key('MVBO', 2) != raw:
        raise RuntimeError('SMC did not retain the requested MVBO value')


def save_raw(path, raw):
    fd, temp = tempfile.mkstemp(dir=STATE, prefix='.dp-screen-')
    try:
        with os.fdopen(fd, 'w') as f:
            f.write('%04x\n' % raw)
            f.flush()
            os.fsync(f.fileno())
        os.rename(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def last_lit():
    if not os.path.isfile(LIT):
        return LOW
    with open(LIT) as f:
        value = f.read().strip()
    if not re.match(r'^[0-9a-f]{4}\Z', value) or not LOW <= int(value,16) <= HIGH:
        raise RuntimeError('Saved visible brightness is invalid')
    return int(value,16)


def change(action, pct):
    before = status()
    active(before)
    original = int(before['MVBO'], 16)
    test = action in ('qualify', 'qualify-blank')
    if action in ('blank','wake') and not os.path.isfile(QUALIFIED):
        raise RuntimeError('Run enable-screen once to qualify this display')
    if test and not LOW <= original <= HIGH:
        raise RuntimeError('Qualification requires a visible starting level')
    if action == 'set':
        target = LOW + ((pct - 1) * (HIGH - LOW) + 49) // 99
    elif action in ('blank','qualify-blank'):
        if original and original < LOW:
            raise RuntimeError('Unexpected backlight level before blank')
        target = 0
        if original:
            save_raw(LIT, original)
    elif action == 'wake':
        target = original or last_lit()
    else:
        target = original + 1024 if original < LOW + 1024 else original - 1024
    changed = original != target
    success = False
    try:
        if changed:
            write_brightness(target)
        if action == 'qualify-blank':
            time.sleep(1.5)
        after = status()
        active(after)
        if int(after['MVBO'],16) != target:
            raise RuntimeError('Backlight readback differs from the requested level')
        success = True
    finally:
        if changed and (test or not success):
            # Undo only our own write under the same lock. An HPD/mode read
            # failure must not keep a qualification probe at zero brightness.
            write_brightness(original)
    result = {'before': before, 'after': after, 'steps': int(changed)}
    if test:
        restored = status()
        if restored != before:
            raise RuntimeError('Original brightness was not restored')
        result['restored'] = restored
    if action == 'qualify-blank':
        save_raw(QUALIFIED, original)
    return result


def serve():
    # Only the three existing panel operations are accepted on this private pipe.
    # No user-selected paths, SMC keys, or raw values enter the privileged helper.
    with open(LOCK, 'a') as lock:
        while True:
            line = sys.stdin.readline(12)
            if not line:
                return
            if not line.endswith(chr(10)):
                raise ValueError('invalid command line')
            value = line[:-1]
            try:
                if value in ('blank','wake'):
                    action, pct = value, None
                elif re.match(r'^(?:[1-9][0-9]?|100)$',value):
                    action, pct = 'set', int(value)
                else:
                    raise ValueError('unsupported panel command')
                fcntl.flock(lock, fcntl.LOCK_EX)
                try:
                    result = change(action, pct)
                finally:
                    fcntl.flock(lock, fcntl.LOCK_UN)
                row = {'result': result}
            except (ValueError, RuntimeError, OSError, IOError) as error:
                row = {'error': str(error)}
            sys.stdout.write(json.dumps(row,sort_keys=True) + chr(10))
            sys.stdout.flush()


def main(args):
    if len(args)==1 and args[0] in ('get','capabilities','serve','qualify','qualify-blank','blank','wake'):
        action = args[0]
    elif len(args)==2 and args[0]=='set' and re.match(r'^(?:[1-9][0-9]?|100)\Z', args[1]):
        action = 'set'
    else:
        raise ValueError('Expected get, capabilities, qualify, qualify-blank, blank, wake or set 1..100')
    if command(['/usr/sbin/sysctl', '-n', 'hw.model']) != 'iMac11,3':
        raise RuntimeError('Unsupported iMac model')
    if plistlib.readPlist('/System/Library/CoreServices/SystemVersion.plist').get('ProductVersion') != '10.13.6':
        raise RuntimeError('Unsupported macOS version')
    if action == 'capabilities':
        return {'version': 2, 'qualified_blank': os.path.isfile(QUALIFIED)}
    if action == 'get':
        return status()
    if os.geteuid():
        raise RuntimeError('Install the scoped TDM backlight helper with administrator authorization')
    if action == 'serve':
        return serve()
    with open(LOCK, 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return change(action, int(args[1]) if action == 'set' else None)


if __name__ == '__main__':
    try:
        def interrupted(signum, frame):
            raise KeyboardInterrupt()
        for sig in (signal.SIGHUP, signal.SIGTERM):
            signal.signal(sig, interrupted)
        result = main(sys.argv[1:])
        if result is not None:
            print(json.dumps(result, sort_keys=True))
    except (Exception, KeyboardInterrupt) as exc:
        print('tdm-backlight: ' + (str(exc) or 'interrupted'), file=sys.stderr)
        sys.exit(1)
