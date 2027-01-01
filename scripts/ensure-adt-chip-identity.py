#!/usr/bin/env python3
"""Ensure /chosen/chip-id (u32 LE) and /chosen/unique-chip-id (u64 LE) exist in kernel.macho.adt.

Upstream devicetree.py only emits these when --unique-chip-id is passed to full payload build.
Kernel-only packaging omits them, which triggers AMFI panic:
  initUDIDEnforcement: missing ChipID or UniqueChipID: 0 | 0 @AMFIProfiles.cpp:66
"""
import argparse
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import importlib.util

_spec = importlib.util.spec_from_file_location('ensure_ph', Path(__file__).resolve().parent / 'ensure-adt-aapl-phandle.py')
_ph = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_ph)


def set_prop(props, name, val):
    return [(n, v) for n, v in props if n != name] + [(name, val)]


def ensure_chip_identity(adt_path: Path, chip_id: int, unique_chip_id: int) -> None:
    props, kids, _ = _ph._parse_tree(adt_path.read_bytes(), 0)
    new_kids = []
    found = False
    for kp, kk in kids:
        nm = next((v.rstrip(b'\0').decode(errors='ignore') for n, v in kp if n == 'name'), '')
        if nm == 'chosen':
            kp = set_prop(kp, 'chip-id', struct.pack('<I', chip_id))
            kp = set_prop(kp, 'unique-chip-id', struct.pack('<Q', unique_chip_id))
            found = True
        new_kids.append((kp, kk))
    if not found:
        chosen_props = [('name', b'chosen\0'), ('chip-id', struct.pack('<I', chip_id)), ('unique-chip-id', struct.pack('<Q', unique_chip_id))]
        new_kids.append((chosen_props, []))
    adt_path.write_bytes(_ph._serialize_tree(props, new_kids))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('adt', type=Path)
    ap.add_argument('--chip-id', default='6050', help='hex chip id (default Mac17,11 T6050 = 0x6050)')
    ap.add_argument('--unique-chip-id', default='1', help='hex 64-bit platform seed (default 1)')
    a = ap.parse_args()
    ensure_chip_identity(a.adt, int(a.chip_id, 16), int(a.unique_chip_id, 16))
    print(f'Set chip-id/unique-chip-id in {a.adt}')
