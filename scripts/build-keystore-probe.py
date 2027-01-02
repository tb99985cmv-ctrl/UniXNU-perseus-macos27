#!/usr/bin/env python3
"""dizi: the AppleKeyStore stand-in, as build/keystore-probe/libKeyStoreProbe.a (linked through CONFIG_XNU_EXTRA_LD_ARCHIVES).

The ruan port's recipe (scripts/build-ram-root-probe.py, from UniXNU-gts7xlwifi): UniXNU's AppleKeyStoreState object with its
module initialiser removed and globalised, so the class registers only when package/KeyStoreProbe.cpp asks (between
preModLoad and postModLoad), plus that probe. patches/xnu/dizi-keystore-probe.patch calls native_keystore_probe() before
launchd; it does nothing without aks=1 and offline-key-events=1. Run as a [kernel] archives step (cwd = the UniXNU tree).
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path('.').resolve()
OUT = ROOT / 'build/keystore-probe'
OUT.mkdir(parents=True, exist_ok=True)
import os
PROBE = next(iter(sorted(ROOT.glob('kits/*/KeyStoreProbe.cpp'))), None)
if PROBE is None and os.environ.get('UNIXNU_DEVICE'):
    cand = Path(os.environ['UNIXNU_DEVICE']) / 'package/KeyStoreProbe.cpp'
    if cand.is_file(): PROBE = cand
if PROBE is None:
    raise SystemExit('Expected KeyStoreProbe.cpp under kits/ or device package/')

record = json.loads((ROOT / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json')
                    .read_text().strip().rstrip(','))


def aks_weak_import_defaults(source):
    """Official weak_defaults pattern from UniXNU scripts/build-sheng-source-storage.py:
    hidden-visibility weak defaults keep weak_import refs off the kernel's chained-import table."""
    out_lines = ['#include <stdint.h>', 'extern "C" {']
    count = 0
    for line in source.read_text().splitlines():
        line = line.strip()
        if not (line.startswith('extern ') and line.endswith('__attribute__((weak_import));')):
            continue
        decl = line[len('extern '):-len('__attribute__((weak_import));')].replace('__attribute__((weak_import))', '').strip()
        call = re.match(r'^(.*?[\s*])([A-Za-z_]\w*)\s*\((.*)\)$', decl)
        if not call or '(*' in decl.split(call.group(2))[0]:
            raise SystemExit(f'Unhandled weak_import declaration: {decl}')
        ret = call.group(1).strip()
        if ret.startswith('"C" '):
            ret = ret[4:].strip()
        body = ('' if ret == 'void' else ' return -1;' if ret == 'int' else
                ' return "";' if ret.replace(' ', '') in ('constchar*', 'char*') else ' return 0;')
        clean_decl = decl.replace('"C" ', '', 1)
        out_lines.append(f'__attribute__((weak, visibility("hidden"))) {clean_decl} {{{body} }}')
        count += 1
    out_lines.append('}')
    if count == 0:
        raise SystemExit('No weak_import declarations found in AppleKeyStoreState source')
    return '\n'.join(out_lines) + '\n'


def compile_cxx(source, obj):
    """The kernel's IOKit C++ recipe; the record's -Wno- switches stay, since XNU's own headers need them under -Wextra."""
    command, suppressions, arguments, i = [], [], record['arguments'], 0
    while i < len(arguments):
        value = arguments[i]
        if value == record['file']:
            command.append(str(source))
        elif value in ('-o', '-MF', '-MT', '-MJ'):
            if value == '-o':
                command += ['-o', str(obj)]
            i += 1
        elif value == '-Xclang' and arguments[i + 1].startswith('-W'):
            i += 1
        elif value.startswith('-Wno-'):
            suppressions.append(value)
        elif not value.startswith('-W') and value not in ('-MD', '-MP'):
            command.append(value)
        i += 1
    command += ['-mgeneral-regs-only', '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter',
                '-Wno-unnecessary-virtual-specifier', '-Wno-c99-designator', '-Wno-reorder-init-list',
                '-Wno-deprecated-enum-enum-conversion', '-Wno-missing-designated-field-initializers',
                '-I', str(record['directory']), '-I', str(ROOT / '.cache/xnu-work/osfmk'), '-I', str(OUT), *suppressions, '-Wno-everything']
    result = subprocess.run(command, cwd=record['directory'], capture_output=True, text=True)
    (OUT / (obj.stem + '.log')).write_text(result.stdout + result.stderr)
    if result.returncode:
        raise SystemExit(result.stdout + result.stderr)
    return obj


subprocess.run(['python3', ROOT / 'scripts/build-arm-driver.py', 'AppleKeyStoreState'], check=True)
events = ROOT / 'build/apple-key-store-state/NativeKeyStoreEvents.o'
late = OUT / 'NativeKeyStoreEvents.late.o'
objcopy = shutil.which('llvm-objcopy') or (str(Path(os.environ['MM_PREFIX'])/'bin/llvm-objcopy') if os.environ.get('MM_PREFIX') and (Path(os.environ['MM_PREFIX'])/'bin/llvm-objcopy').is_file() else None)
assert objcopy, 'llvm-objcopy not found on PATH or MM_PREFIX/bin'
subprocess.run([objcopy, '--remove-section=__DATA,__mod_init_func',
                '--globalize-symbol=__GLOBAL__sub_I_NativeKeyStoreEvents.cpp', events, late], check=True)
shutil.copyfile(Path(PROBE).parent / 'BoardClasses.h', OUT / 'BoardClasses.h')
probe = compile_cxx(PROBE, OUT / 'KeyStoreProbe.o')
aks_source = ROOT / 'drivers/AppleKeyStoreState/NativeKeyStoreEvents.cpp'
if not aks_source.is_file():
    raise SystemExit(f'AppleKeyStoreState source not found: {aks_source}')
weak_src = OUT / 'WeakImportDefaults.cpp'
weak_src.write_text(aks_weak_import_defaults(aks_source))
weak_obj = compile_cxx(weak_src, OUT / 'WeakImportDefaults.o')
archive = OUT / 'libKeyStoreProbe.a'
archive.unlink(missing_ok=True)
subprocess.run(['xcrun', 'ar', 'rcs', archive, late, probe, weak_obj], check=True)
print(archive)
