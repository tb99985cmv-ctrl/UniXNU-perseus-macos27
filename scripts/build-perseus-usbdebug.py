#!/usr/bin/env python3
"""Build QcomXnuUsbDebug (Lux12138 nabu-usb-cdc source) for Perseus SDM845 via upstream scripts/build.py."""
import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / 'kits/perseus/qcom_usb'
OBJ = ROOT / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837'
records = sorted(p for p in OBJ.rglob('pe_kprintf.o.json') if 'DEVELOPMENT' in p.parts and 'MOCK' not in str(p).upper())
if not records:
    raise SystemExit('pe_kprintf.o.json compile record not found under ' + str(OBJ))
record_path = records[0]
record = json.loads(record_path.read_text().strip().rstrip(','))
clang = record['arguments'][0]
bindir = Path(clang).parent


def find_tool(names):
    for name in names:
        cands = [bindir / name]
        if shutil.which(name):
            cands.append(Path(shutil.which(name)))
        for c in cands:
            if c and c.is_file():
                return str(c)
        try:
            out = subprocess.check_output(['xcrun', '-f', name], text=True, stderr=subprocess.DEVNULL).strip()
            if out and Path(out).is_file():
                return out
        except Exception:
            pass
    raise SystemExit('tool not found among: ' + ', '.join(names) + ' in ' + str(bindir))


ar = find_tool(['llvm-ar', 'ar'])
nm = find_tool(['llvm-nm', 'nm'])
out = ROOT / '.cache' / f'qcom-usb-build-{uuid.uuid4().hex[:12]}'
cmd = [
    sys.executable, str(MODULE / 'scripts/build.py'),
    '--compile-record', str(record_path),
    '--soc', 'soc/Sdm845.h',
    '--output', str(out),
    '--ar', ar,
    '--nm', nm,
]
print('usbdebug compile record:', record_path)
print('usbdebug ar/nm:', ar, nm)
print('usbdebug command:', cmd, flush=True)
env = dict(os.environ)
env['PATH'] = str(bindir) + os.pathsep + env.get('PATH', '')
res = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True)
print(res.stdout)
if res.returncode != 0:
    print('=== build.py stdout ===\n' + res.stdout[-30000:], flush=True)
    print('=== build.py stderr ===\n' + res.stderr[-30000:], flush=True)
    for lp in sorted(out.glob('*.log')):
        txt = lp.read_text(errors='ignore')
        if txt.strip():
            print(f'=== unit log {lp.name} ({len(txt)}B) ===\n' + txt[-30000:], flush=True)
    sys.exit(res.returncode)

built = out / 'libQcomXnuUsbDebug.a'
if not built.is_file():
    raise SystemExit('build.py did not produce ' + str(built))
target_dir = ROOT / 'build/qcom-usb-debug'
target_dir.mkdir(parents=True, exist_ok=True)
target = target_dir / 'libQcomXnuUsbDebug.a'
shutil.copy2(built, target)
report = json.loads((out / 'build-report.json').read_text())
print('usbdebug archive ready:', target, 'identity_lease=', report.get('identity_lease'),
      'exports=', len(report.get('public_exports', [])), 'imports=', len(report.get('external_imports', [])))
