#!/usr/bin/env python3
"""Export kernel.macho.adt from the assembled UniXNU tree using official devicetree helpers.

Reuses UniXNU's own Context, compile_hardware and generate so the ADT matches the exact
os profile (macos-27.3-26C5035r), dts/perseus.dts (including the ufshc node) and board.toml
ADT properties, without needing to build the full FAT payload volume.
"""
import argparse
import os
import sys
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument('--unixnu', required=True, help='UniXNU main checkout root')
p.add_argument('--device', required=True, help='device repository root')
p.add_argument('--out', required=True, help='UniXNU --out directory')
p.add_argument('--output', required=True, help='output kernel.macho.adt path')
a = p.parse_args()

uni = Path(a.unixnu).resolve()
os.chdir(uni)
sys.path.insert(0, str(uni / 'scripts'))

from unixnu import cli, config, devicetree  # noqa: E402

argv = ['build', 'kernel', '-D', str(Path(a.device).resolve()), '--out', str(Path(a.out).resolve()), '--os', 'macos-27']
args = cli.parser().parse_args(argv)
ctx = config.Context(args)

dtb = devicetree.compile_hardware(ctx)
data = Path(ctx.work).resolve() / 'adt-inputs'
data.mkdir(parents=True, exist_ok=True)

# Match payload.py's schema_version==2 generation call, using real local Data/trust presence flags.
# v349 boots kernel.macho with serial diagnostics; no packed Data ramdisk or GPU addon is attached.
blob = devicetree.generate(dtb, ctx.board, unique_chip_id=None, data=False, trust=False, addon=False, root_policies=False)

# --- AAPL,phandle compatibility alias (XNU IOKit requires AAPL,phandle) ---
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




blob, adt_changes = add_aapl_phandle_aliases(blob)
for _c in adt_changes:
    print(f"ADT alias: {_c}")
out = Path(a.output).resolve()
out.parent.mkdir(parents=True, exist_ok=True)
out.write_bytes(blob)
print(f'wrote {out} ({len(blob)} bytes), sha256 follows')
import hashlib
print(hashlib.sha256(blob).hexdigest())
