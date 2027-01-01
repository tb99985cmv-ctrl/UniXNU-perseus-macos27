#!/usr/bin/env python3
"""Build SoftwareAES ABI fixture for perseus from a prelinked MH_FILESET kernel.macho.

Collection and aes_fixture are copied VERBATIM from UniXNU-sheng scripts/gen-board-abi.py
(the official generator of software-aes-26C5035r.json). Symbol and vtable resolution is done by
the pinned official UniXNU XnuPrelink kit (kc_image.py). No oracle kernel is needed for AES.
"""
import argparse
import hashlib
import json
import os
import struct
from pathlib import Path
import sys

UNIXNU = Path(os.environ.get('UNIXNU_ROOT', '.')).resolve()

NATIVE_LINK_ADDRESS = 0xfffffff007004000

class Collection:
    """A decompressed kernel collection: its fixups, symbols by entry, code."""

    def __init__(self, path):
        sys.path.insert(0, str(UNIXNU / 'kits/XnuPrelink'))
        from kc_image import Image
        self.Image = Image
        self.raw = path.read_bytes()
        self.sha256 = hashlib.sha256(self.raw).hexdigest()
        self.cache = Image(self.raw)
        self.fixups = self.cache.fixups()
        self.names, self.by_entry = {}, {}
        for entry, (_, at) in self.cache.entries.items():
            table = {}
            for address, names in Image(self.raw, at).symbols().items():
                self.names.setdefault(address, []).extend(names)
                for name in names:
                    table[name] = address
            self.by_entry[entry] = table
        self.symbol_sites = set(self.names)

    def symbol(self, entry, name):
        return self.by_entry[entry][name]

    def kernel_text(self):
        image = self.Image(self.raw, self.cache.entries['com.apple.kernel'][1])
        segment = next(s for s in image.segments if s['name'] == '__TEXT_EXEC')
        return segment['va'], segment['va'] + segment['size']

    def code(self, address, length):
        for _, (_, at) in self.cache.entries.items():
            try:
                return self.Image(self.raw, at).read(address, length)
            except ValueError:
                pass
        raise ValueError(hex(address))

    def vtable(self, entry, cls):
        """First entry address and [(target, diversity)] of the class's vtable."""
        start = self.symbol(entry, f'__ZTV{len(cls)}{cls}') + 16
        slots = []
        while True:
            site = start + 8 * len(slots)
            pointer = self.fixups.get(site)
            if not pointer or not pointer[1] or (slots and site in self.symbol_sites):
                break
            slots.append((pointer[0], pointer[3]))
        return start, slots

    def instance_size(self, entry, cls):
        """The size the class's OSMetaClass constructor passes (movz w3, #imm before OSMetaClass::OSMetaClass)."""
        start = self.symbol(entry, f'__ZN{len(cls)}{cls}9MetaClassC2Ev')
        code = self.code(start, 128)
        for i in range(0, len(code), 4):
            word = struct.unpack_from('<I', code, i)[0]
            if word & 0xffe0001f == 0x52800003:
                return (word >> 5) & 0xffff
        raise SystemExit(f'{cls}: no instance size')

    def bindings(self, entry, cls):
        n = f'{len(cls)}{cls}'
        return {name: hex(self.symbol(entry, name)) for name in
                (f'__ZN{n}C2EPK11OSMetaClass', f'__ZN{n}D2Ev', f'__ZN{n}10gMetaClassE', f'__ZTV{n}')}

    def pure(self):
        return self.symbol('com.apple.kernel', '___cxa_pure_virtual')

    def service_slots(self):
        return len(self.vtable('com.apple.kernel', 'IOService')[1])

def aes_fixture(kc):
    """macOS: IOCryptoAcceleratorFamily's IOAESAccelerator, for the software AES-CBC provider (UniXNU drivers/SoftwareAES, NativeAES.cpp
    with OriginalAESABI.h). AppleImage4's start waits for an IOAESAccelerator service without a limit (kmod_expert_finalize,
    waitForMatchingService); this board has no AES engine node. The vtable is checked slot by slot at build time; the bindings are the
    exported symbols of the family's two classes."""
    entry, cls = 'com.apple.iokit.IOCryptoAcceleratorFamily', 'IOAESAccelerator'
    start, slots = kc.vtable(entry, cls)
    prefixes = tuple(f'__ZN{len(c)}{c}' for c in ('IOCryptoAccelerator', 'IOAESAccelerator'))
    prefixes += tuple('__ZNK' + p[4:] for p in prefixes)
    bindings = dict(kc.bindings(entry, cls))
    for name, address in sorted(kc.by_entry[entry].items()):
        if name.startswith(prefixes) and '_os_log' not in name and 'kalloc_type_view' not in name and '.cold' not in name:
            bindings.setdefault(name, hex(address))
    return {'kernelcache_sha256': kc.sha256, 'collection_slide': hex(NATIVE_LINK_ADDRESS - kc.cache.base),
            'vtable': hex(start), 'instance_size': hex(kc.instance_size(entry, cls)),
            'slots': [[hex(t), hex(d)] for t, d in slots], 'base_slots': kc.service_slots(), 'pure_target': hex(kc.pure()),
            'bindings': bindings}

def main():
    global UNIXNU
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--kernel-macho', required=True, type=Path)
    ap.add_argument('--out', required=True, type=Path)
    ap.add_argument('--unixnu', default=str(UNIXNU))
    args = ap.parse_args()
    UNIXNU = Path(args.unixnu).resolve()
    kc = Collection(args.kernel_macho)
    fixture = aes_fixture(kc)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(fixture, indent=2) + '\n')
    print(f"SoftwareAES fixture: {len(fixture['slots'])} slots, {len(fixture['bindings'])} bindings, "
          f"slide={fixture['collection_slide']} -> {args.out}")


if __name__ == '__main__':
    main()
