#!/usr/bin/python -Es
from __future__ import print_function
import datetime
import json
import os
import re
import subprocess
import threading
import time

import AppKit
import Foundation

BASE = os.path.dirname(os.path.realpath(__file__))
CONTROL = '/Library/PrivilegedHelperTools/imac27-control/control'
SMC = '/Library/PrivilegedHelperTools/imac27-control/smc'
LOG = BASE + '/wake-events.jsonl'
event_lock = threading.Lock()
pending = [None]
recovery_lock = threading.Lock()


def log(kind, **values):
    values.update(kind=kind, utc=datetime.datetime.utcnow().isoformat() + 'Z')
    with open(LOG, 'a') as stream:
        stream.write(json.dumps(values, sort_keys=True) + '\n')
        stream.flush()


def external_input_needed(raw):
    return bool(raw & 0x08) and not bool(raw & 0x20)


def read_raw(key):
    output = subprocess.check_output([SMC, '-k', key, '-r'])
    match = re.search(r'\(bytes\s+([0-9a-fA-F ]+)\)', output)
    if match is None:
        raise RuntimeError('Cannot read ' + key + ': ' + output)
    return match.group(1).replace(' ', '').lower()


def recovery_needed(registers, saved):
    raw = int(registers['MVDS'], 16)
    if not raw & 0x08:
        return False
    return external_input_needed(raw) or (saved is not None and registers['MVBO'] != saved['raw'])


def recover(reason):
    if not os.path.exists(BASE + '/monitor-enabled'):
        log('skip', reason=reason, detail='monitor mode disabled')
        return
    if not recovery_lock.acquire(False):
        return
    try:
        output = subprocess.check_output(['/usr/bin/sudo', '-n', CONTROL, 'status'],
                                         stderr=subprocess.STDOUT)
        status = json.loads(output)
        if not recovery_needed(status['registers'], status.get('saved')):
            log('skip', reason=reason, registers=status['registers'])
            return
        process = subprocess.Popen(['/usr/bin/sudo', '-n', CONTROL, 'on'],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        output = process.communicate()[0]
        log('recover', reason=reason, before=status['registers'],
            exit_code=process.returncode, result=output.strip())
    except Exception as error:
        log('error', reason=reason, error=str(error))
    finally:
        recovery_lock.release()


def schedule(reason):
    with event_lock:
        if pending[0] is not None:
            pending[0].cancel()
        pending[0] = threading.Timer(2.0, recover, args=(reason,))
        pending[0].daemon = True
        pending[0].start()


def refresh_dp_receiver():
    label = 'local.imac27.dp-brightness'
    if not os.path.isfile(os.path.expanduser('~/Library/LaunchAgents/' + label + '.plist')):
        return
    target = 'gui/%d/%s' % (os.getuid(), label)
    try:
        subprocess.check_output(['/bin/launchctl', 'kickstart', '-k', target],
                                stderr=subprocess.STDOUT)
    except subprocess.CalledProcessError as error:
        log('receiver_refresh_error', exit_code=error.returncode, detail=error.output.strip())
    except OSError as error:
        log('receiver_refresh_error', detail=str(error))
    else:
        log('receiver_refreshed')


class Observer(Foundation.NSObject):
    def wake_(self, notification):
        reason = str(notification.name())
        log('notification', name=reason)
        schedule(reason)
        if reason == AppKit.NSWorkspaceDidWakeNotification:
            refresh_dp_receiver()


def watch_display_state():
    previous = None
    previous_error = None
    while True:
        try:
            enabled = os.path.exists(BASE + '/monitor-enabled')
            signature = (enabled, read_raw('MVDS'), read_raw('MVBO')) if enabled else (False,)
            if previous is not None and signature != previous and enabled:
                schedule('display-state-change')
            previous = signature
            previous_error = None
        except Exception as error:
            if str(error) != previous_error:
                log('watch_error', error=str(error))
                previous_error = str(error)
        time.sleep(5)


if __name__ == '__main__':
    observer = Observer.alloc().init()
    center = AppKit.NSWorkspace.sharedWorkspace().notificationCenter()
    names = [AppKit.NSWorkspaceDidWakeNotification,
             AppKit.NSWorkspaceScreensDidWakeNotification]
    if hasattr(AppKit, 'NSWorkspaceSessionDidBecomeActiveNotification'):
        names.append(AppKit.NSWorkspaceSessionDidBecomeActiveNotification)
    for name in names:
        center.addObserver_selector_name_object_(observer, 'wake:', name, None)
    watcher = threading.Thread(target=watch_display_state)
    watcher.daemon = True
    watcher.start()
    log('started', rear_button_interception=False, restore_saved_brightness=True)
    schedule('agent-start')
    Foundation.NSRunLoop.currentRunLoop().run()
