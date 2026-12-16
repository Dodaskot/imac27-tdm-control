#!/usr/bin/python -Es
from __future__ import print_function
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time

BUNDLE = '/Library/PrivilegedHelperTools/imac27-control'
STATE = '/private/var/db/imac27-control'
SMC = BUNDLE + '/smc'
os.environ.clear()
os.environ.update(PATH='/usr/bin:/bin:/usr/sbin:/sbin', LC_ALL='C')


def command(args):
    process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    output = process.communicate()[0].decode('utf-8', 'replace')
    if process.returncode or re.search(r'Error:|failed|not found', output, re.I):
        raise RuntimeError('%s: %s' % (args[0], output.strip()))
    return output


def read_key(key):
    output = command([SMC, '-k', key, '-r'])
    match = re.search(r'\(bytes\s+([0-9a-fA-F ]+)\)', output)
    if not match or not re.search(r'^\s*' + key + r'\s', output):
        raise RuntimeError('Cannot parse SMC read: ' + output.strip())
    raw = match.group(1).replace(' ', '').lower()
    expected = 4 if key == 'MVBO' else 2
    if len(raw) != expected or not re.match(r'^[0-9a-f]+$', raw):
        raise RuntimeError('Unexpected size for ' + key)
    return raw


def write_key(key, raw):
    allowed = ((key == 'MVHR' and raw in ('00', '01')) or
               (key == 'MVMR' and raw == '02') or
               (key == 'MVBO' and re.match(r'^[0-9a-f]{4}$', raw)))
    if not allowed:
        raise RuntimeError('Rejected SMC write')
    command([SMC, '-k', key, '-w', raw])


def registers():
    return dict((key, read_key(key)) for key in ('MVHR', 'MVBO', 'MVMR', 'MVDS'))


def load_json(name):
    path = STATE + '/' + name
    if not os.path.exists(path):
        return None
    with open(path) as stream:
        return json.load(stream)


def save_json(name, value):
    descriptor, temporary = tempfile.mkstemp(prefix='state-', dir=STATE)
    try:
        with os.fdopen(descriptor, 'w') as stream:
            json.dump(value, stream, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.rename(temporary, STATE + '/' + name)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def log(value):
    value['time_utc'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    with open(STATE + '/operations.jsonl', 'a') as stream:
        stream.write(json.dumps(value, sort_keys=True) + '\n')


def activate(raw):
    write_key('MVHR', '01')
    write_key('MVBO', raw)
    time.sleep(1)
    write_key('MVMR', '02')
    time.sleep(0.5)


def deactivate():
    write_key('MVHR', '00')
    time.sleep(1)
    write_key('MVMR', '02')
    time.sleep(0.5)


def main():
    args = sys.argv[1:]
    if len(args) == 1 and args[0] in ('status', 'capture', 'on', 'off', 'restore'):
        action = args[0]
        level = None
    elif len(args) == 2 and args[0] == 'brightness' and re.match(r'^(?:[0-9]|1[0-5])$', args[1]):
        action, level = 'brightness', int(args[1])
    else:
        raise RuntimeError('Usage: control status|on|off|restore|brightness 0..15')
    if os.geteuid() != 0:
        raise RuntimeError('Run through the scoped sudo rule')
    if command(['/usr/sbin/sysctl', '-n', 'hw.model']).strip() != 'iMac11,3':
        raise RuntimeError('This helper is qualified only for iMac11,3')
    if command(['/usr/bin/sw_vers', '-productVersion']).strip() != '10.13.6':
        raise RuntimeError('This helper is qualified only for macOS 10.13.6')
    with open(STATE + '/lock', 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except IOError:
            raise RuntimeError('Another iMac control operation is running')
        before = registers()
        original = load_json('original.json')
        if action == 'capture':
            if original is None:
                save_json('original.json', before)
                original = before
        if action in ('status', 'capture'):
            print(json.dumps(dict(registers=before, original=original,
                                  saved=load_json('brightness.json')), sort_keys=True))
            return
        if original is None:
            raise RuntimeError('Original SMC state has not been captured')
        saved = load_json('brightness.json')
        raw = saved['raw'] if saved else original['MVBO']
        try:
            if action == 'on':
                activate(raw)
            elif action == 'off':
                deactivate()
            elif action == 'restore':
                raw = original['MVBO']
                if original['MVHR'] == '01':
                    deactivate()
                    activate(raw)
                else:
                    write_key('MVBO', raw)
                    deactivate()
            elif action == 'brightness':
                raw = '%x' % level + 'fff'
                deactivate()
                activate(raw)
            after = registers()
            if action != 'off' and after['MVBO'] != raw:
                raise RuntimeError('MVBO readback differs: requested %s, got %s' %
                                   (raw, after['MVBO']))
            if action in ('brightness', 'restore'):
                save_json('brightness.json', dict(raw=raw, level=level))
            result = dict(action=action, before=before, after=after)
            log(result)
            print(json.dumps(result, sort_keys=True))
        except Exception as error:
            recovery_error = None
            try:
                if before['MVHR'] == '01':
                    activate(before['MVBO'])
                else:
                    write_key('MVBO', before['MVBO'])
                    deactivate()
            except Exception as recovery:
                recovery_error = str(recovery)
            log(dict(action=action, before=before, error=str(error),
                     recovery_error=recovery_error))
            raise


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print('imac27-control: ' + str(error), file=sys.stderr)
        sys.exit(1)
