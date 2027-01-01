#!/usr/bin/env python3
"""Build libPerseusSoftwareAES.a for perseus macOS 27.3 (26C5035r).

Uses upstream UniXNU drivers/SoftwareAES (NativeAES.cpp) plus sheng's official
SoftwareAesProbe.cpp and FairPlayIdentity.cpp. Compile flags, vtable PAC diversity / slot
verification, .original BTI/B trampolines, llvm-objcopy static-init handling and 5-object
link set follow UniXNU-sheng scripts/build-gop-legacy-display-27.py (MACOS AES section) 1:1.

The archive is linked into XNU via CONFIG_XNU_EXTRA_LD_ARCHIVES (-Wl,-force_load,...) and
probed from bsd_autoconf() right after IOKitBSDInit() (patch 28-software-aes-probe.patch).
XnuPrelink relocate_original_stubs rebinds every <sym>.original branch in the final fileset
layout and hard-checks that every target lies inside retained original kext __TEXT_EXEC.
"""
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys

ROOT = Path.cwd().resolve()
DEVICE_DIR = Path(os.environ.get('UNIXNU_DEVICE') or Path(__file__).resolve().parents[1]).resolve()
OUT = ROOT / 'build' / 'perseus-software-aes'
OUT.mkdir(parents=True, exist_ok=True)
AES_SOURCE = ROOT / 'drivers/SoftwareAES/NativeAES.cpp'
PROBE_SOURCE = DEVICE_DIR / 'package/software-aes/SoftwareAesProbe.cpp'
FP_SOURCE = DEVICE_DIR / 'package/software-aes/FairPlayIdentity.cpp'
for required in (ROOT / 'components.toml', AES_SOURCE, PROBE_SOURCE, FP_SOURCE):
    if not required.is_file():
        raise SystemExit(f'missing required input: {required} (run from UniXNU tree root with drivers fetched)')

# Exact same target/sysroot as the kernel's IOPlatformExpert compile record (env independent).
r = json.loads((ROOT / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json')
               .read_text().strip().rstrip(','))
compile_cwd = r.get('directory') if r.get('directory') and Path(r['directory']).is_dir() else str(ROOT)


def run(cmd, **kw):
    result = subprocess.run([str(c) for c in cmd], check=True, **kw)
    return result


def require(v, why):
    if not v:
        raise SystemExit(why)


def macho(data):
    """Load commands, segments and sections of an arm64e relocatable object."""
    magic, cpu, _, _, count = struct.unpack_from('<5I', data)
    require(magic == 0xfeedfacf and cpu == 0x100000c, 'arm64 Mach-O object')
    commands, segments, offset = [], [], 32
    for _ in range(count):
        command, size = struct.unpack_from('<2I', data, offset)
        commands.append((command, offset, size))
        if command == 0x19:
            nsects = struct.unpack_from('<I', data, offset + 64)[0]
            sections = []
            for i in range(nsects):
                at = offset + 72 + 80 * i
                va, length, fileoff = struct.unpack_from('<QQI', data, at + 32)
                sections.append({'name': data[at:at + 16].rstrip(b'\0').decode(), 'va': va, 'size': length,
                                 'fileoff': fileoff, 'command_offset': at})
            segments.append({'sections': sections})
        offset += size
    return {'commands': commands, 'segments': segments}


def object_symbols(data):
    commands = macho(data)['commands']
    st = next(p for c, p, _ in commands if c == 2)
    sy, count, strings, _ = struct.unpack_from('<4I', data, st + 8)
    found = []
    for i in range(count):
        ix, kind, _, _, va = struct.unpack_from('<IBBHQ', data, sy + i * 16)
        found.append((data[strings + ix:data.index(b'\0', strings + ix)].decode(), va, kind))
    return found


def object_vtable(data, found, name, count):
    """[(symbol, signed word)] of the first count entries of vtable name (authenticated pointer relocations)."""
    va = next(v for n, v, _ in found if n == name)
    entries = {}
    for segment in macho(data)['segments']:
        for sec in segment['sections']:
            if sec['va'] <= va < sec['va'] + sec['size']:
                ro, rc = struct.unpack_from('<2I', data, sec['command_offset'] + 56)
                for i in range(rc):
                    offset, bits = struct.unpack_from('<2I', data, ro + i * 8)
                    if bits >> 27 & 1 and bits >> 25 & 3 == 3 and bits >> 28 == 11:
                        entries[sec['va'] + offset] = (found[bits & 0xffffff][0],
                                                       struct.unpack_from('<Q', data, sec['fileoff'] + offset)[0])
    return [entries.get(va + 16 + i * 8) for i in range(count)]


def compile_cpp(src, dst, extra=()):
    cmd, args, i = [], r['arguments'], 0
    while i < len(args):
        value = args[i]
        if value == r['file']:
            cmd.append(str(src))
        elif value == '-o':
            cmd += ['-o', str(dst)]
            i += 1
        elif value in ('-MF', '-MT', '-MJ'):
            i += 1
        elif value == '-Xclang' and args[i + 1].startswith('-W'):
            i += 1
        elif not value.startswith('-W'):
            cmd.append(value)
        i += 1
    cmd += ['-Os', '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter', '-Wno-unnecessary-virtual-specifier',
            '-Wno-c99-designator', '-Wno-reorder-init-list', '-Wno-deprecated-enum-enum-conversion',
            '-I', str(ROOT / '.cache/xnu-work/osfmk'), *extra]
    result = subprocess.run(cmd, cwd=compile_cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, timeout=300)
    dst.with_suffix(dst.suffix + '.compile.log').write_text(result.stdout)
    require(not result.returncode, f'{src} compile failed:\n' + result.stdout[-6000:])
    raw = dst.read_bytes()
    magic, cpu, subtype, kind = struct.unpack_from('<4I', raw)
    require((magic, cpu, subtype & 0xff, kind) == (0xfeedfacf, 0x100000c, 2, 1),
            f'{src}: not an arm64e MH_OBJECT ({raw[:16].hex()})')


# Fixture: pass-2 exact fixture written by workflow from pass-1 kernel.macho, else provisional v32-based fixture.
ACTIVE_FIXTURE = OUT / 'active-fixture.json'
FIXTURE_PATH = ACTIVE_FIXTURE if ACTIVE_FIXTURE.is_file() else (DEVICE_DIR / 'package/software-aes/provisional-bindings.json')
aes_abi = json.loads(FIXTURE_PATH.read_text())
is_provisional = bool(aes_abi.get('provisional', False))
BASE = aes_abi.get('base_slots', 168)
slide = int(aes_abi['collection_slide'], 16)
require(int(aes_abi['instance_size'], 16) == 0x120, 'IOAESAccelerator instance size of OriginalAESABI.h')

compile_cpp(AES_SOURCE, OUT / 'NativeAES.o', ('-DNATIVE_AES_DARWIN26=1',))
aes_raw = (OUT / 'NativeAES.o').read_bytes()
aes_found = object_symbols(aes_raw)
aes_slots = [(int(t, 16), int(d, 16)) for t, d in aes_abi['slots']]
aes_pure = int(aes_abi['pure_target'], 16)
aes_bindings = {n: int(v, 16) + slide for n, v in aes_abi['bindings'].items()}
aes_vt = '__ZTV9NativeAES'
aes_family = ('19IOCryptoAccelerator', '16IOAESAccelerator')
aes_entries = object_vtable(aes_raw, aes_found, aes_vt, len(aes_slots) + 1)
require(all(aes_entries[:len(aes_slots)]) and not aes_entries[len(aes_slots)], f'{aes_vt}: exactly the {len(aes_slots)} IOAESAccelerator entries')
aes_own = ('__ZN9NativeAES', '__ZNK9NativeAES')
for i, (name, word) in enumerate(aes_entries[:len(aes_slots)]):
    require(word is not None and word >> 63 and word >> 48 & 1 and word >> 49 & 3 == 0 and (word >> 32) & 0xffff == aes_slots[i][1],
            f'{aes_vt} slot {i} ({name if name else None}) signed with the original diversity {aes_slots[i][1]:#x}')
    if name.startswith(aes_own):
        continue
    if any(c in name for c in aes_family):
        require(aes_slots[i][0] != aes_pure, f'{aes_vt} slot {i}: the abstract original slot is implemented')
        require(aes_bindings.setdefault(name, aes_slots[i][0] + slide) == aes_slots[i][0] + slide,
                f'{aes_vt} slot {i} ({name}) is the original entry')
    else:
        require(i < BASE, f'{aes_vt} slot {i} ({name}) is a kernel method within the IOService slots')
aes_used = {n for n, _, k in aes_found if k == 1 and any(c in n for c in aes_family)}
require(not (aes_used - set(aes_bindings)), f'AES imports bound to the collection: {sorted(aes_used - set(aes_bindings))}')
aes_used |= {e[0] for e in aes_entries[:len(aes_slots)] if not e[0].startswith(aes_own) and any(c in e[0] for c in aes_family)}

# Provisional pass-1 mode points .original branches at one safe interior kext __TEXT_EXEC address so
# pass-1 prelink relocate_original_stubs passes before final SoftwareAES object sizes exist in layout.
prov_safe = int(aes_abi.get('provisional_safe_target', '0'), 16) if is_provisional else 0
if is_provisional:
    require(prov_safe and prov_safe % 4 == 0, 'provisional fixture needs a 4-byte aligned provisional_safe_target')

aes_text, aes_addresses = '.text\n.p2align 2\n', ''
branch_symbols = []
for name in sorted(aes_used):
    va = aes_bindings[name]
    if name.endswith('10gMetaClassE') or name.startswith('__ZTV'):
        aes_addresses += f'.globl {name}\n.set {name}, {va:#x}\n'
    else:
        emit_va = prov_safe if is_provisional else va
        aes_addresses += f'.globl {name}.original\n.set {name}.original, {emit_va:#x}\n'
        aes_text += f'.globl {name}\n{name}:\n bti c\n b {name}.original\n'
        branch_symbols.append(name)
(OUT / 'aes-bindings.S').write_text(aes_text)
(OUT / 'aes-addresses.S').write_text(aes_addresses)

arg_list = r['arguments']
sdk = None
target = None
for i, a in enumerate(arg_list):
    if a == '-isysroot' and i + 1 < len(arg_list):
        sdk = arg_list[i + 1]
    elif a == '-target' and i + 1 < len(arg_list):
        target = arg_list[i + 1]
if not sdk or not Path(sdk).is_dir():
    sdk = subprocess.check_output(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'], text=True).strip()
if not target:
    target = 'arm64e-apple-ios27.0'

for stem in ('aes-bindings', 'aes-addresses'):
    run(['xcrun', 'clang', '-target', target, '-isysroot', sdk, '-c', OUT / (stem + '.S'), '-o', OUT / (stem + '.o')])

mm_prefix = os.environ.get('MM_PREFIX')
objcopy = (Path(mm_prefix) / 'bin/llvm-objcopy') if mm_prefix else None
if not objcopy or not objcopy.is_file():
    found_objcopy = shutil.which('llvm-objcopy')
    require(found_objcopy is not None, 'llvm-objcopy not found in PATH or MM_PREFIX/bin')
    objcopy = Path(found_objcopy)

aes_late = OUT / 'NativeAES.late.o'
run([objcopy, '--remove-section=__DATA,__mod_init_func', '--globalize-symbol=__GLOBAL__sub_I_NativeAES.cpp',
     OUT / 'NativeAES.o', aes_late])
compile_cpp(PROBE_SOURCE, OUT / 'SoftwareAesProbe.o', ())
compile_cpp(FP_SOURCE, OUT / 'FairPlayIdentity.o', ())

import hashlib
objects = [aes_late, OUT / 'aes-bindings.o', OUT / 'aes-addresses.o', OUT / 'SoftwareAesProbe.o', OUT / 'FairPlayIdentity.o']
archive = OUT / 'libPerseusSoftwareAES.a'
archive.unlink(missing_ok=True)
run(['xcrun', 'ar', 'rcs', archive, *objects])
require(archive.is_file() and archive.stat().st_size > 0, 'empty SoftwareAES archive')

audit = {
    'provisional': is_provisional,
    'fixture_path': str(FIXTURE_PATH),
    'bindings_count': len(aes_bindings),
    'branch_symbols': branch_symbols,
    'slots_count': len(aes_slots),
    'object_sha256': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in objects},
    'archive_sha256': hashlib.sha256(archive.read_bytes()).hexdigest(),
    'archive_bytes': archive.stat().st_size,
}
(OUT / 'audit.json').write_text(json.dumps(audit, indent=2) + '\n')
print(f"SoftwareAES archive built: {archive} ({archive.stat().st_size} B), "
      f"{len(branch_symbols)} branch bindings, {len(aes_slots)} vtable diversities, provisional={is_provisional}")
