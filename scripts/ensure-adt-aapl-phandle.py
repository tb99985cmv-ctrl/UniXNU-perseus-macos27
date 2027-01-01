#!/usr/bin/env python3
"""Add AAPL,phandle alias to interrupt-controller nodes in UniXNU binary ADT.

XNU's IOKit DeviceTree support (IODeviceTreeSupport.cpp) registers and resolves
interrupt controller phandles exclusively via the "AAPL,phandle" property
(gIODTPHandleKey = "AAPL,phandle", AddPHandle requires #interrupt-cells and phandle).
UniXNU's devicetree.py emits the Linux FDT spelling "phandle" instead.

Following the verified UniXNU device-record fix (e.g. enchilada-dragon120820),
export a same-value little-endian AAPL,phandle alias on nodes that carry both
#interrupt-cells and phandle, retaining phandle and every original property.
Conflicting or zero/duplicate phandles are rejected.
"""
import argparse
from pathlib import Path
import struct

PROP_FMT = '<32sI'


def _parse_tree(raw: bytes, off: int):
    nprops, nchild = struct.unpack_from('<II', raw, off)
    off += 8
    props = []
    for _ in range(nprops):
        name_b, ln = struct.unpack_from(PROP_FMT, raw, off)
        name = name_b.split(b'\0')[0].decode('utf-8')
        val = raw[off + 36:off + 36 + ln]
        if len(val) != ln:
            raise ValueError('truncated ADT property value')
        props.append((name, val))
        off += 36 + ((ln + 3) & ~3)
    kids = []
    for _ in range(nchild):
        kp, kk, off = _parse_tree(raw, off)
        kids.append((kp, kk))
    return props, kids, off


def _serialize_tree(props, kids) -> bytes:
    out = bytearray(struct.pack('<II', len(props), len(kids)))
    for name, val in props:
        nb = name.encode('utf-8')
        if len(nb) > 31:
            raise ValueError(f'ADT property name too long: {name}')
        out += struct.pack(PROP_FMT, nb.ljust(32, b'\0'), len(val))
        out += val + b'\0' * ((-len(val)) % 4)
    for kp, kk in kids:
        out += _serialize_tree(kp, kk)
    return bytes(out)


def add_aapl_phandle_aliases(blob: bytes) -> bytes:
    root_p, root_k, end = _parse_tree(blob, 0)
    if end != len(blob):
        raise ValueError(f'trailing bytes after ADT root: consumed {end} of {len(blob)}')

    changed = []
    seen_handles = {}

    def walk(props, kids, path):
        pd = dict(props)
        nm = pd.get('name', b'').split(b'\0')[0].decode('utf-8', errors='replace')
        full = (path.rstrip('/') + '/' + nm) if path else nm
        if 'phandle' in pd:
            pb = pd['phandle']
            if len(pb) != 4:
                raise ValueError(f'{full}: phandle length != 4')
            hv = struct.unpack('<I', pb)[0]
            if hv == 0 or hv in seen_handles:
                raise ValueError(f'{full}: invalid or duplicate phandle {hv}')
            seen_handles[hv] = full
            # Exact AddPHandle condition: #interrupt-cells and phandle present
            if '#interrupt-cells' in pd:
                if 'AAPL,phandle' in pd and pd['AAPL,phandle'] != pb:
                    raise ValueError(f'{full}: conflicting AAPL,phandle')
                if 'AAPL,phandle' not in pd:
                    props.append(('AAPL,phandle', pb))
                    changed.append(f'{full}: AAPL,phandle={hv}')
        for i, (kp, kk) in enumerate(kids):
            walk(kp, kk, full)

    walk(root_p, root_k, '')
    return _serialize_tree(root_p, root_k) if changed else blob, changed


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('input', type=Path)
    ap.add_argument('-o', '--output', type=Path, required=True)
    a = ap.parse_args()
    out, changes = add_aapl_phandle_aliases(a.input.read_bytes())
    a.output.parent.mkdir(parents=True, exist_ok=True)
    a.output.write_bytes(out)
    print(f'AAPL,phandle aliases added: {len(changes)}')
    for c in changes:
        print('  ' + c)


if __name__ == '__main__':
    main()
