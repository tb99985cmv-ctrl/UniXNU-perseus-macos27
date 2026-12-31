#!/usr/bin/env python3
"""Compile Software PAC runtime (PipaSwPac + PipaSwPacPatcher) for Perseus.

Reuses the UniXNU kernel C++ compile recipe (IOPlatformExpert.cpo.json) and packs
only the SW-PAC objects plus the early-init glue into libPerseusSwPac.a, avoiding
pipa-specific display, touch, Wi-Fi, and camera sources.
"""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / 'kits/perseus'
OUT = ROOT / 'build/perseus-swpac'
OUT.mkdir(parents=True, exist_ok=True)

recipe = ROOT / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json'
record = json.loads(recipe.read_text().strip().rstrip(','))


def compile_cpp(source: Path, obj: Path):
    args = record['arguments']
    cmd = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == record['file']:
            cmd.append(str(source))
        elif a in ('-o', '-MF', '-MT', '-MJ'):
            if a == '-o':
                cmd.extend(['-o', str(obj)])
            i += 1
        elif a == '-Xclang' and i + 1 < len(args) and args[i + 1].startswith('-W'):
            i += 1
        elif not a.startswith('-W') and a not in ('-MD', '-MP'):
            cmd.append(a)
        i += 1
    cmd += [
        '-I', str(PKG),
        '-I', str(ROOT / 'kits/VerifiedRoot'),
        '-I', str(ROOT / '.cache/xnu-work/osfmk'),
        '-Wno-everything',
    ]
    (OUT / f'{obj.stem}.compile.json').write_text(json.dumps(cmd, indent=2) + '\n')
    res = subprocess.run(cmd, cwd=record['directory'], capture_output=True, text=True)
    (OUT / f'{obj.stem}.log').write_text(res.stdout + res.stderr)
    if res.returncode != 0:
        raise SystemExit(res.stderr[-4000:] or res.stdout[-4000:])


objs = []
for name in ('PipaSwPacPatcher', 'PipaSwPac'):
    src = PKG / f'{name}.cpp'
    obj = OUT / f'{name}.o'
    compile_cpp(src, obj)
    objs.append(obj)

glue_src = OUT / 'PerseusSwPacGlue.cpp'
glue_src.write_text(
    'extern "C" {\n'
    'void pipa_swpac_probe(void);\n'
    'void pipa_swpac_patcher_init(void);\n'
    'void pipa_source_storage_probe(void) __attribute__((weak_import));\n'
    'void perseus_swpac_boot_init(void) {\n'
    '    pipa_swpac_patcher_init();\n'
    '    pipa_swpac_probe();\n'
    '}\n'
    'void perseus_storage_boot_init(void) {\n'
    '    if (&pipa_source_storage_probe != nullptr) pipa_source_storage_probe();\n'
    '}\n'
    '}\n'
)
glue_obj = OUT / 'PerseusSwPacGlue.o'
compile_cpp(glue_src, glue_obj)
objs.append(glue_obj)

archive = OUT / 'libPerseusSwPac.a'
archive.unlink(missing_ok=True)
subprocess.run(['xcrun', 'ar', 'rcs', str(archive), *map(str, objs)], check=True)
print(f'Built {archive} ({len(objs)} objects)')
