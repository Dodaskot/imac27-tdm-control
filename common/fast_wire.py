"""Low-latency authenticated DisplayPort brightness frames, shared by Arch and macOS."""
from __future__ import division
import hashlib
import hmac
import math
import struct
import sys
from array import array
from collections import OrderedDict

RATE = 48000
SYMBOL = 96
BINS = (34,36,38,40)
SYNC = (3,0,2,1,1,3,2,0)
FRAME_SIZE = 32

def packed_value(seq):
    value = 0
    for i in seq:
        value = value*4 + i
    return value

def tag(payload, key):
    return hmac.new(key, b'imac27-dp-fast-v2'+payload, hashlib.sha256).digest()[:4]

def symbols(pct, seq, key):
    payload = struct.pack('BB', pct, seq)
    body = bytearray(payload + tag(payload, key))
    return SYNC + tuple((b>>shift)&3 for b in body for shift in (6,4,2,0))

def make_tones(level):
    tones=[]
    for freq in BINS:
        samples=array('h')
        for i in range(SYMBOL):
            env=min(1.0,i/4.0,(SYMBOL-1-i)/4.0)
            v=int(round(level*32767*env*math.sin(2*math.pi*freq*i/SYMBOL)))
            samples.extend((v,v))
        if sys.byteorder!='little':
            samples.byteswap()
        tones.append(samples.tobytes() if hasattr(samples,'tobytes') else samples.tostring())
    return tones

def frame(pct, seq, key, tones):
    return b''.join(tones[s] for s in symbols(pct,seq,key))

class FastDecoder(object):
    """Four candidate symbol alignments cover arbitrary buffer and stream boundaries."""
    def __init__(self, key):
        import numpy as np
        self.np=np
        self.key=key
        self.prefix=packed_value(SYNC)
        self.clear()
    def clear(self):
        self.carry=self.np.empty(0,dtype=self.np.float32)
        self.lane=0
        self.bits=[0]*4
        self.good=[0]*4
    def feed(self, block):
        np=self.np
        hop=SYMBOL//4
        data=np.concatenate((self.carry,block))
        n=max(0,1+(len(data)-SYMBOL)//hop)
        self.carry=data[n*hop:].copy()
        if not n: return []
        wins=np.lib.stride_tricks.as_strided(data,(n,SYMBOL),(data.itemsize*hop,data.itemsize))
        freq=np.abs(np.fft.rfft(wins,axis=1))[:,list(BINS)]
        best=freq.argmax(axis=1)
        top=freq[np.arange(n),best].copy()
        freq[np.arange(n),best]=0
        tokens=np.where((top>0.000006)&(top>1.55*freq.max(axis=1)),best,-1).tolist()
        out=[]
        for code in tokens:
            lane=self.lane
            self.lane=(lane+1)%4
            if code<0:
                self.good[lane]=0
                continue
            self.good[lane]+=1
            val=((self.bits[lane]<<2)|code)&0xffffffffffffffff
            self.bits[lane]=val
            if self.good[lane]<FRAME_SIZE or val>>48!=self.prefix:
                continue
            packet=struct.pack('>Q',val)[2:]
            pct,seq=struct.unpack('BB',packet[:2])
            if 1<=pct<=102 and packet[2:]==tag(packet[:2],self.key):
                cmd=(pct,seq)
                if cmd not in out: out.append(cmd)
        return out


class RecentPackets(object):
    """Filter repeated frames across a subsequent request and physical reconnect."""
    def __init__(self):
        self.seen=OrderedDict()
    def clear(self):
        self.seen.clear()
    def forget(self,pct,seq):
        self.seen.pop((pct,seq),None)
    def accept(self,packet):
        pct,seq,stamp=packet
        key=(pct,seq)
        previous=self.seen.pop(key,None)
        self.seen[key]=stamp
        if len(self.seen)>32:
            self.seen.popitem(last=False)
        return previous is None or stamp-previous>2.0
