import json, os, re, subprocess, tempfile
from pathlib import Path

def fields(f):
    return dict(line.split(None,1) for line in f.read_text().splitlines() if len(line.split(None,1)) == 2)

def target():
    matches = []
    for eld in Path('/proc/asound').glob('card[0-9]*/eld#*'):
        e = fields(eld)
        expected = {'monitor_present':'1','eld_valid':'1','connection_type':'DisplayPort',
                    'monitor_name':'Color LCD','manufacture_id':'0x1006','product_id':'0x9cd7'}
        if all(e.get(k) == v for k,v in expected.items()):
            card = eld.parent.name[4:]
            idx = int(eld.name.split('.')[-1])
            matches.append((card, idx))
    if len(matches) != 1:
        raise ValueError('expected exactly one connected Apple Color LCD (9cd7) DP audio endpoint')
    card, idx = matches[0]
    sinks = json.loads(subprocess.check_output(['pactl','-f','json','list','sinks'],timeout=1.2))
    candidates = []
    for s in sinks:
        p = s['properties']
        if p.get('alsa.card',p.get('api.alsa.pcm.card')) != card:
            continue
        # Pro Audio exports one node per PCM. Its alsa.name can change from
        # "HDMI N" to the ELD monitor name ("Color LCD") after discovery.
        # Match the card and kernel PCM id below, never that display label.
        # The HDMI profile additionally has to expose the expected active port.
        if p.get('device.profile.pro') != 'true' and s.get('active_port') != 'hdmi-output-'+str(idx):
            continue
        pcm_dev = p.get('alsa.device')
        if not pcm_dev or not re.fullmatch(r'\d+',str(pcm_dev)):
            continue
        pcm_info = fields(Path('/proc/asound/card'+card+'/pcm'+str(pcm_dev)+'p/info'))
        if pcm_info.get('id:') != 'HDMI '+str(idx):
            continue
        candidates.append(s)
    if len(candidates) != 1:
        raise ValueError('no unique PipeWire node for the confirmed iMac PCM')
    s = candidates[0]
    channels = list(s['volume'])
    if 'aux0' in channels and 'aux1' in channels:
        chs, pos = ('aux0','aux1'), 'AUX0,AUX1'
    elif 'front-left' in channels and 'front-right' in channels:
        chs, pos = ('front-left','front-right'), 'FL,FR'
    else:
        raise ValueError('unsupported iMac channel map')
    volume = max((s['volume'][c]['value']/65536.)**3 for c in chs)
    if s['mute'] or volume <= 0.0001:
        raise ValueError('iMac DP audio endpoint is muted or below the control carrier range')
    # Aim at -67 dBFS at the sink. Set a hard stream limit in case the volume rises mid-packet.
    level = min(0.10, 10**(-67/20)/volume)
    return s['properties']['object.serial'],pos,level,s['state'] == 'RUNNING'

def atomic(path, obj):
    with tempfile.NamedTemporaryFile(mode='w',dir=path.parent,delete=False) as f:
        json.dump(obj,f,separators=(',',':'))
        f.write('\n')
        tmp = f.name
    os.replace(tmp,path)

