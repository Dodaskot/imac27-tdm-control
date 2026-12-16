"""Find the connected 27-inch iMac panel by EDID model, not by one unit's serial."""
import hashlib
from pathlib import Path

# EDID bytes 8..11: manufacturer APP, product 0x9cd7 (iMac11,3 "Color LCD").
MODEL = bytes.fromhex('0610d79c')


def ports():
    """Return (DRM connector path, EDID SHA-256) for every attached iMac panel."""
    found = []
    for port in sorted(Path('/sys/class/drm').glob('card*-DP-*')):
        try:
            edid = (port / 'edid').read_bytes()
        except OSError:
            continue
        if len(edid) >= 128 and edid[8:12] == MODEL:
            found.append((port, hashlib.sha256(edid).hexdigest()))
    return found


def current_digest():
    found = ports()
    return found[0][1] if len(found) == 1 else None
