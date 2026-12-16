#!/usr/bin/env python3
"""Encode commands as audio and decode them again. Needs NumPy, no iMac."""
from pathlib import Path
import os
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'common'))
import numpy as np
import fast_wire

key, other = os.urandom(32), os.urandom(32)
tones = fast_wire.make_tones(0.01)


def receive(pcm, receiver_key, offset):
    audio = np.frombuffer(pcm, dtype='<i2')[::2].astype(np.float32) / 32768
    audio = np.concatenate((np.zeros(offset, np.float32), audio, np.zeros(512, np.float32)))
    decoder, found = fast_wire.FastDecoder(receiver_key), []
    for start in range(0, len(audio), 512):
        found += decoder.feed(audio[start:start + 512])
    return found


for percent in range(1, 103):
    sequence = percent * 7 % 256
    pcm = fast_wire.frame(percent, sequence, key, tones)
    # Offsets cover every phase of the receiver's 24-sample hop.
    assert set(receive(pcm, key, percent % 97)) == {(percent, sequence)}, percent
    assert receive(pcm, other, percent % 97) == []
print('All 102 commands decode; frames signed with another key are rejected.')
