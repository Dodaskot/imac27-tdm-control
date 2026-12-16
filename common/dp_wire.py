"""Framing for the two-channel iMac DisplayPort brightness transport."""
from __future__ import division
import binascii
import hashlib
import hmac
import math
import os
import struct
import sys
from array import array

RATE = 48000
WINDOW = 256
FIRST_BIN = 92
SYNC = [15, 0, 9, 6]
FRAME_LEN = len(SYNC) + 4 + 8
TONE_SAMPLES = 640
GAP_SAMPLES = 448

def key_bytes():
    with open(os.path.join(os.path.dirname(os.path.realpath(__file__)), 'pair.key'), 'rb') as f:
        key = f.read()
    if len(key) != 32:
        raise ValueError('invalid pairing key')
    return key

def symbols(percent, nonce, key):
    payload = struct.pack('BB', percent, nonce)
    tag = hmac.new(key, b'imac27-dp-v1' + payload, hashlib.sha256).digest()[:4]
    digits = binascii.hexlify(payload + tag).decode('ascii')
    return SYNC + [int(c, 16) for c in digits]

def decode(frame, key):
    if len(frame) != FRAME_LEN or list(frame[:len(SYNC)]) != SYNC:
        return None
    pct = frame[4] * 16 + frame[5]
    nonce = frame[6] * 16 + frame[7]
    if not 1 <= pct <= 100 or list(frame) != symbols(pct, nonce, key):
        return None
    return (pct, nonce)

def pcm(frame, level, lead_s=0.48, repeats=2):
    tones = []
    for nibble in range(16):
        t = array('h')
        step = 2 * math.pi * (FIRST_BIN + nibble) / WINDOW
        for i in range(TONE_SAMPLES):
            envelope = min(1., i / 48., (TONE_SAMPLES - 1 - i) / 48.)
            sample = int(32767 * level * envelope * math.sin(i * step))
            t.extend((sample, sample))
        if sys.byteorder != 'little':
            t.byteswap()
        tones.append((t.tobytes() if hasattr(t, 'tobytes') else t.tostring()) + b'\0'*(GAP_SAMPLES*4))
    return b'\0'*(int(lead_s*RATE)*4) + (b''.join(tones[s] for s in frame) + b'\0'*(RATE//20*4)) * repeats
