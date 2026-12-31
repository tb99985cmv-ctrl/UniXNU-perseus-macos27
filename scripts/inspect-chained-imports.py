#!/usr/bin/env python3
"""List LC_DYLD_CHAINED_FIXUPS imports (imports_count and symbol names) from an arm64 Mach-O."""
import struct, sys
from pathlib import Path

data = Path(sys.argv[1]).read_bytes()
magic = struct.unpack_from('<I', data, 0)[0]
if magic == 0xCAFEBABE:
    n = struct.unpack_from('>I', data, 4)[0]
    off = 0
    for i in range(n):
        cput, cpus, o, sz, al = struct.unpack_from('>IIIII', data, 8 + 20 * i)
        if cput == 0x0100000C:
            off = o
            break
    base = off
else:
    base = 0

ncmds = struct.unpack_from('<I', data, base + 16)[0]
pos = base + 32
out = []
for _ in range(ncmds):
    cmd, cmdsize = struct.unpack_from('<II', data, pos)
    if cmd & 0x7FFFFFFF == 0x34:  # LC_DYLD_CHAINED_FIXUPS
        doff, dsize = struct.unpack_from('<II', data, pos + 8)
        hdr = struct.unpack_from('<7I', data, base + doff)
        ver, starts_off, imp_off, sym_off, imp_count, imp_fmt, sym_fmt = hdr
        out.append(f'LC_DYLD_CHAINED_FIXUPS dataoff={doff} imports_count={imp_count} imports_format={imp_fmt} symbols_format={sym_fmt}')
        for i in range(min(imp_count, 4096)):
            if imp_fmt == 1:  # 32-bit
                ent = struct.unpack_from('<I', data, base + doff + imp_off + i * 4)[0]
                name_off = (ent >> 9) & 0x7FFFFF
            elif imp_fmt == 2:  # 64-bit
                ent = struct.unpack_from('<Q', data, base + doff + imp_off + i * 8)[0]
                name_off = (ent >> 32) & 0xFFFFFFFF
            else:
                name_off = 0
            ns = base + doff + sym_off + name_off
            end = data.find(b'\x00', ns)
            out.append(data[ns:end].decode('utf-8', 'replace'))
    pos += cmdsize
print('\n'.join(out) if out else 'NO LC_DYLD_CHAINED_FIXUPS found')
