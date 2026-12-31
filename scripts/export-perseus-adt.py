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
out = Path(a.output).resolve()
out.parent.mkdir(parents=True, exist_ok=True)
out.write_bytes(blob)
print(f'wrote {out} ({len(blob)} bytes), sha256 follows')
import hashlib
print(hashlib.sha256(blob).hexdigest())
