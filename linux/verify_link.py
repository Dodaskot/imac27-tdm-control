#!/usr/bin/env python3
"""Read the iMac DP connector state and vblank counters around a local test."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import ctypes as C
import hashlib
import json
import os
import socket
import time

from panel import ports

U32 = C.c_uint32
U64 = C.c_uint64


class Connector(C.Structure):
    _fields_ = [('id', U32), ('encoder', U32), ('kind', U32), ('index', U32), ('connection', C.c_int)]


class Encoder(C.Structure):
    _fields_ = [('id', U32), ('kind', U32), ('crtc', U32)]


def find_port():
    matches = ports()
    if len(matches) != 1:
        raise RuntimeError('Expected exactly one connected 27-inch iMac panel.')
    return matches[0]


def drm_api():
    lib = C.CDLL('libdrm.so.2', use_errno=True)
    lib.drmModeGetConnectorCurrent.argtypes = [C.c_int, U32]
    lib.drmModeGetConnectorCurrent.restype = C.POINTER(Connector)
    lib.drmModeFreeConnector.argtypes = [C.POINTER(Connector)]
    lib.drmModeFreeConnector.restype = None
    lib.drmModeGetEncoder.argtypes = [C.c_int, U32]
    lib.drmModeGetEncoder.restype = C.POINTER(Encoder)
    lib.drmModeFreeEncoder.argtypes = [C.POINTER(Encoder)]
    lib.drmModeFreeEncoder.restype = None
    lib.drmCrtcGetSequence.argtypes = [C.c_int, U32, C.POINTER(U64), C.POINTER(U64)]
    lib.drmCrtcGetSequence.restype = C.c_int
    return lib


def scanout(lib, fd, connector_id):
    connector = lib.drmModeGetConnectorCurrent(fd, connector_id)
    if not connector:
        raise RuntimeError('DRM did not return the iMac connector.')
    try:
        value = connector.contents
        if value.id != connector_id or value.connection != 1 or not value.encoder:
            raise RuntimeError('The iMac connector is no longer active.')
        encoder_id = value.encoder
    finally:
        lib.drmModeFreeConnector(connector)
    encoder = lib.drmModeGetEncoder(fd, encoder_id)
    if not encoder:
        raise RuntimeError('Could not identify the active DRM encoder.')
    try:
        crtc = encoder.contents.crtc
    finally:
        lib.drmModeFreeEncoder(encoder)
    seq, ns = U64(), U64()
    if not crtc or lib.drmCrtcGetSequence(fd, crtc, C.byref(seq), C.byref(ns)) != 0 or not ns.value:
        raise RuntimeError('The vblank counter is unavailable.')
    return encoder_id, crtc, seq.value, ns.value


def check_events(events, cardpath, portname, connector_id):
    while True:
        try:
            data, addr = events.recvfrom(65536)
        except BlockingIOError:
            return
        if addr[0] != 0:
            continue
        fields = dict(s.split(b'=', 1) for s in data.split(b'\0') if b'=' in s)
        if fields.get(b'SUBSYSTEM') != b'drm':
            continue
        path = os.fsdecode(fields.get(b'DEVPATH', b''))
        # Some drivers identify the connector, others report a card-wide
        # hotplug. A card-wide change cannot certify this link uninterrupted.
        on_port = path == cardpath + '/' + portname
        on_card = path == cardpath and fields.get(b'CONNECTOR', str(connector_id).encode()) == str(connector_id).encode()
        if on_port or on_card:
            raise RuntimeError('The kernel reported a DRM change on the iMac connector during the test.')


def observe(action):
    port, edid = find_port()
    card = port.name.split('-')[0]
    cardpath = str(port.resolve().parent.relative_to('/sys'))
    cardpath = '/' + cardpath
    connector_id = int((port / 'connector_id').read_text())
    lib = drm_api()
    with ExitStack() as stack:
        fd = os.open('/dev/dri/' + card, os.O_RDONLY | os.O_CLOEXEC)
        stack.callback(os.close, fd)
        events = stack.enter_context(socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, 15))
        events.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
        events.bind((0, 1))
        events.setblocking(False)
        start = time.monotonic()
        readings = []
        def sample():
            check_events(events, cardpath, port.name, connector_id)
            state = tuple((port / n).read_text().strip() for n in ('status', 'enabled', 'dpms'))
            if state != ('connected', 'enabled', 'On') or hashlib.sha256((port / 'edid').read_bytes()).hexdigest() != edid:
                raise RuntimeError('The connector state, EDID or power changed during the test.')
            encoder, crtc, sequence, timestamp = scanout(lib, fd, connector_id)
            now = time.monotonic()
            if readings:
                old, e, c, s, t = readings[-1]
                if (e,c) != (encoder,crtc) or now-old > .25:
                    raise RuntimeError('The display route changed or a sampling interval was missed.')
                if now-old >= .03 and (sequence <= s or timestamp <= t):
                    raise RuntimeError('The vblank counter stopped.')
                if sequence > s:
                    hz = (sequence - s) * 1e9 / (timestamp - t) if timestamp > t else 0
                    if not 55 < hz < 65:
                        raise RuntimeError('The vblank cadence was interrupted.')
            readings.append((now, encoder, crtc, sequence, timestamp))
        def interval(seconds):
            until = time.monotonic() + seconds
            while time.monotonic() < until:
                time.sleep(.04)
                sample()
        sample()
        interval(.36)
        with ThreadPoolExecutor(max_workers=1) as runner:
            operation = runner.submit(action)
            while not operation.done():
                interval(.04)
            result = operation.result()
        interval(.40)
        check_events(events, cardpath, port.name, connector_id)
        first, last = readings[0], readings[-1]
        return result, dict(connector=port.name, connector_id=connector_id, encoder=last[1], crtc=last[2],
                            samples=len(readings), duration_s=round(time.monotonic()-start,3),
                            vblank_start=first[3], vblank_end=last[3],
                            rate_hz=round((last[3]-first[3])*1e9/(last[4]-first[4]),3),
                            max_sample_gap_s=round(max(b[0]-a[0] for a,b in zip(readings,readings[1:])),4),
                            hotplug_events=0, status='connected', enabled='enabled', dpms='On')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--seconds', type=float, default=1.0)
    args = p.parse_args()
    if not 0 < args.seconds <= 120:
        p.error('expected 0..120 seconds')
    print(json.dumps(observe(lambda: time.sleep(args.seconds))[1], sort_keys=True))
