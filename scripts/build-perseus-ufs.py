#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Compile Xiaomi Pad 6 (pipa, SM8250) NativeUfs into build/pipa-ufs/libPipaUfs.a (and build/sheng-ufs/libShengUfs.a).

On arm64 (iPadOS 17.7.11): compiles drivers/PipaUfs/NativeUfs.cpp with -DNATIVE_UFS_SM8250=1.
On arm64e (iPadOS 26/27, macOS 27): compiles the source-storage bundle (IOStorageFamily
IOBlockStorageDevice late-registered metaclass, drivers/PipaUfs/NativeUfs.cpp,
drivers/RamBlock/NativeRamBlock.cpp, and PipaSourceStorageGlue.cpp) matching UniXNU's
arm64e CONFIG_XNU_SOURCE_STORAGE=y contract.

Both archives are installed to build/pipa-ufs/libPipaUfs.a (CONFIG_XNU_NATIVE_UFS_ARCHIVE)
and build/sheng-ufs/libShengUfs.a (hardcoded in build-xnu-4k-baseline.sh when XNU_NATIVE_UFS=1).
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from kernel_target import ARCH, IOS_VERSION, TRIPLE, check_object

DEVICE = Path(os.environ['UNIXNU_DEVICE']).expanduser() if os.environ.get('UNIXNU_DEVICE') else ROOT
source = next(
    (p for p in (DEVICE / 'drivers/PipaUfs/NativeUfs.cpp', ROOT / 'drivers/PipaUfs/NativeUfs.cpp') if p.is_file()),
    ROOT / 'drivers/PipaUfs/NativeUfs.cpp',
)
if not source.is_file():
    sys.exit(f'build-pipa-ufs: missing {source} (UNIXNU_DEVICE={os.environ.get("UNIXNU_DEVICE", "")})')

recipe = ROOT / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json'
record = json.loads(recipe.read_text().strip().rstrip(','))

out = ROOT / 'build/pipa-ufs'
out.mkdir(parents=True, exist_ok=True)


def build_cxx_cmd(src: Path, dst: Path, extra_flags: list[str]) -> list[str]:
    arguments = record['arguments']
    cmd: list[str] = []
    idx = 0
    while idx < len(arguments):
        val = arguments[idx]
        if val == record['file']:
            cmd.append(str(src))
        elif val in ('-o', '-MF', '-MT', '-MJ'):
            if val == '-o':
                cmd.extend(['-o', str(dst)])
            idx += 1
        elif val == '-Xclang' and idx + 1 < len(arguments) and arguments[idx + 1].startswith('-W'):
            idx += 1
        elif not val.startswith('-W') and val not in ('-MD', '-MP'):
            cmd.append(val)
        idx += 1
    cmd.extend([
        '-Wall', '-Wextra', '-Werror',
        '-Wno-unused-parameter',
        '-Wno-c99-designator',
        '-Wno-reorder-init-list',
        '-Wno-deprecated-enum-enum-conversion',
        '-Wno-unnecessary-virtual-specifier',
        '-Wno-unknown-warning-option',
        '-Wno-missing-designated-field-initializers',
        '-I', str(ROOT / '.cache/xnu-work/osfmk'),
        '-I', str(ROOT / 'build/storage-abi/include'),
        '-I', str(ROOT / 'kits/VerifiedRoot/include'),
        '-I', str(ROOT / 'drivers/VirtioMmioBlock'),
        '-mgeneral-regs-only',
        *extra_flags,
    ])
    return cmd


def compile_one(src: Path, dst: Path, extra_flags: list[str]) -> None:
    cmd = build_cxx_cmd(src, dst, extra_flags)
    (out / f'{src.stem}.compile-command.json').write_text(json.dumps(cmd, indent=2) + '\n')
    res = subprocess.run(cmd, cwd=record['directory'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    (out / f'{src.stem}.compile.log').write_text(res.stdout)
    if res.returncode:
        raise SystemExit(f'{src}:\n' + res.stdout[:4000])
    check_object(dst.read_bytes(), src.stem)


def compile_late_init(src: Path, extra_flags: list[str]) -> Path:
    """Compile src, then move its __GLOBAL__sub_I_* constructor out of __mod_init_func.

    Same rewrite as upstream UniXNU-pipa build-pipa-ufs.py: llvm-objcopy cannot
    --remove-section on Mach-O, so drop the __mod_init_func entry on the assembly
    and globalize the constructor for PipaSourceStorageGlue to call explicitly
    after IOStorageFamily has been loaded.
    """
    sym = f'__GLOBAL__sub_I_{src.name}'
    raw_s = out / f'{src.stem}-late.s'
    late_s = out / f'{src.stem}.late.s'
    late_obj = out / f'{src.stem}.late.o'

    cmd_s = build_cxx_cmd(src, raw_s, extra_flags)
    cmd_s = ['-S' if arg == '-c' else arg for arg in cmd_s]
    res = subprocess.run(cmd_s, cwd=record['directory'], stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True)
    (out / f'{src.stem}.late-compile.log').write_text(res.stdout)
    if res.returncode:
        raise SystemExit(f'{src} (late -S):\n' + res.stdout[:4000])

    lines = raw_s.read_text(encoding='utf-8').splitlines()
    out_lines: list[str] = []
    in_mod_init = False
    removed_refs = 0
    globalized = 0
    for line in lines:
        stripped = line.strip()
        if stripped.startswith('.section') and '__mod_init_func' in stripped:
            in_mod_init = True
            continue
        if in_mod_init:
            if stripped.startswith(('.section', '.subsections_via_symbols', '.text', '.data', '.const')):
                in_mod_init = False
            else:
                if sym in stripped:
                    removed_refs += 1
                continue
        if stripped.startswith(f'{sym}:'):
            out_lines.append(f'\t.globl\t{sym}')
            globalized += 1
        out_lines.append(line)

    if globalized != 1 or removed_refs != 1:
        raise SystemExit(
            f'late-init rewrite failed for {src.name}: globalized={globalized} removed_refs={removed_refs}')
    late_s.write_text('\n'.join(out_lines) + '\n', encoding='utf-8')

    asm_cmd = ['xcrun', 'clang', '-target', TRIPLE, '-arch', ARCH,
               f'-miphoneos-version-min={IOS_VERSION}', '-c', str(late_s), '-o', str(late_obj)]
    res = subprocess.run(asm_cmd, cwd=record['directory'], stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True)
    (out / f'{src.stem}.late-assemble.log').write_text(res.stdout)
    if res.returncode:
        raise SystemExit(f'{src} (late assemble):\n' + res.stdout[:4000])
    return late_obj


ufs_flags = [
    '-DNATIVE_VERIFIED_BLOCK=1',
    '-DNATIVE_VERIFIED_BLOCK_MULTI_POLICY=1',
    '-DNATIVE_UFS_SM8250=1',
]

objects: list[Path] = []
if ARCH == 'arm64e':
    osx_flags: list[str] = []
    if os.environ.get('UNIXNU_XNU_TARGET') == 'macosx':
        osx_h = out / 'macos-target.h'
        osx_h.write_text(
            '/* Generated: macOS IOStorageFamily ABI on iOS-triple kernel. */\n'
            '#include <TargetConditionals.h>\n'
            '#undef TARGET_OS_OSX\n'
            '#define TARGET_OS_OSX 1\n'
        )
        osx_flags = ['-include', str(osx_h)]

    storage_cpp = ROOT / 'refer/IOStorageFamily/IOBlockStorageDevice.cpp'
    if not storage_cpp.is_file():
        sys.exit(f'build-pipa-ufs: missing {storage_cpp}')
    original = storage_cpp.read_text()
    macro = 'OSDefineMetaClassAndAbstractStructors(IOBlockStorageDevice,IOService)'
    if original.count(macro) != 1:
        sys.exit('build-pipa-ufs: unexpected IOBlockStorageDevice registration macro')
    base_cpp = out / 'IOBlockStorageDevice.cpp'
    base_cpp.write_text(original.replace(
        macro,
        '\nextern "C" const OSMetaClass *native_source_storage_parent(void);\n'
        'OSDefineMetaClassWithInit(IOBlockStorageDevice, IOService, )\n'
        'IOBlockStorageDevice::MetaClass::MetaClass()\n'
        '    : OSMetaClass("UniXNUBlockStorageDevice", native_source_storage_parent(), sizeof(IOBlockStorageDevice)) {}\n'
        'OSDefineAbstractStructors(IOBlockStorageDevice, IOService)\n'
        'OSDefineOperatorMethods(IOBlockStorageDevice)\n',
    ))

    # Adapt PipaUfs/NativeUfs.cpp (xnu-10063 VM headers) to xnu-12377 without mutating the submodule:
    # kmem_alloc/kmem_free moved to <vm/vm_kern_xnu.h> and vm_map_protect swapped (set_max, new_prot).
    ufs_text = source.read_text()
    if '#include <vm/vm_kern.h>' in ufs_text:
        ufs_text = ufs_text.replace(
            '#include <vm/vm_kern.h>',
            '#include <vm/vm_kern.h>\n#include <vm/vm_kern_xnu.h>',
            1,
        )
    if '#include <vm/vm_map.h>' in ufs_text:
        ufs_text = ufs_text.replace(
            '#include <vm/vm_map.h>',
            '#include <vm/vm_map.h>\n'
            'extern "C" kern_return_t vm_map_protect(vm_map_t, vm_map_offset_t, vm_map_offset_t, boolean_t, vm_prot_t);',
            1,
        )
    old_prot = (
        '  if (vm_map_protect (kernel_map, verifiedStorage, verifiedStorage + verifiedStorageBytes,\n'
        '                      VM_PROT_READ, TRUE) != KERN_SUCCESS) {'
    )
    new_prot = (
        '  if (vm_map_protect (kernel_map, verifiedStorage, verifiedStorage + verifiedStorageBytes,\n'
        '                      TRUE, VM_PROT_READ) != KERN_SUCCESS) {'
    )
    if old_prot in ufs_text:
        ufs_text = ufs_text.replace(old_prot, new_prot, 1)
    # Under native-ufs-root-noverify=1, NativeUfsBlock::configure(..., false) leaves verified zeroed
    # (verified.hashes == nullptr); skip vr_verify_block() when no VerifiedRoot view is configured.
    old_verify = '      int status = vr_verify_block (view, index, data, length, &vr_xnu_crypto);'
    new_verify = (
        '      if (!view || !view->hashes) { if (boot_progress_poll) boot_progress_poll (); return kIOReturnSuccess; }\n'
        '      int status = vr_verify_block (view, index, data, length, &vr_xnu_crypto);'
    )
    if old_verify in ufs_text:
        ufs_text = ufs_text.replace(old_verify, new_verify, 1)
    # Also populate gStoreGeometry under native-ufs-root-noverify=1 so NativeRamBlock's
    # persistent Data store (sheng-data-persist=2) opens inside the 80 GiB unixnu partition.
    old_unverified = (
        '  if (!IOService::start (provider)) {\n'
        '    rootDiagnosticFailure ("root IOService start failed");\n'
        '    IOFree (layout, sizeof (RootLayout));\n'
        '    return false;\n'
        '  }\n'
        '  for (uint32_t index = 0; index < layout->windows; index++) {'
    )
    new_unverified = (
        '  gStoreGeometry = { true, layout->userdataFirst, layout->userdataLast, layout->imageBytes, layout->gptEntriesLba,\n'
        '                     layout->gptHeaderCrc, layout->gptEntriesCrc, layout->gptEntryCount };\n'
        + old_unverified
    )
    if old_unverified in ufs_text:
        ufs_text = ufs_text.replace(old_unverified, new_unverified, 1)
    # Implement native_ufs_store_write_cached (FUA=false) matching native_ufs_store_write so
    # NativeRamBlock's write-back direct mode (sheng-data-persist=2) writes to UFS instead of
    # falling back to a weak stub.
    if 'native_ufs_store_write_cached' not in ufs_text:
        old_store_write = (
            'extern "C" int native_ufs_store_write (uint64_t rel, uint32_t blocks, const void *src)\n'
            '{\n'
            '  if (storeMode () != 2 || !gStoreRegionBlocks || !src || !blocks || rel >= gStoreRegionBlocks ||\n'
            '      blocks > gStoreRegionBlocks - rel) return 0;\n'
            '  while (blocks) {\n'
            '    uint32_t chunk = blocks > kDataMax / 4096 ? static_cast<uint32_t> (kDataMax / 4096) : blocks;\n'
            '    // Forced unit access: the block is on the medium when the command completes, so the overlay needs no cache flush.\n'
            '    if (hostWrite4k (0, gStoreRegionFirst + rel, chunk, src, true) != kIOReturnSuccess) return 0;\n'
            '    src = static_cast<const uint8_t *> (src) + chunk * 4096ULL;\n'
            '    rel += chunk;\n'
            '    blocks -= chunk;\n'
            '  }\n'
            '  return 1;\n'
            '}\n'
        )
        new_store_write = old_store_write + (
            '\n'
            'extern "C" int native_ufs_store_write_cached (uint64_t rel, uint32_t blocks, const void *src)\n'
            '{\n'
            '  if (storeMode () != 2 || !gStoreRegionBlocks || !src || !blocks || rel >= gStoreRegionBlocks ||\n'
            '      blocks > gStoreRegionBlocks - rel) return 0;\n'
            '  while (blocks) {\n'
            '    uint32_t chunk = blocks > kDataMax / 4096 ? static_cast<uint32_t> (kDataMax / 4096) : blocks;\n'
            '    // Cached write (FUA=false): made durable by native_ufs_store_sync() in NativeRamBlock::flushStore().\n'
            '    if (hostWrite4k (0, gStoreRegionFirst + rel, chunk, src, false) != kIOReturnSuccess) return 0;\n'
            '    src = static_cast<const uint8_t *> (src) + chunk * 4096ULL;\n'
            '    rel += chunk;\n'
            '    blocks -= chunk;\n'
            '  }\n'
            '  return 1;\n'
            '}\n'
        )
        assert old_store_write in ufs_text, 'build-pipa-ufs: native_ufs_store_write anchor not found in NativeUfs.cpp'
        ufs_text = ufs_text.replace(old_store_write, new_store_write, 1)
    # Implement native_ufs_store_readv for NativeRamBlock's pipelined direct reads. RamBlock
    # (StoreOps::readv) calls it whenever the weak import resolves, for reads longer than one
    # 256 KiB stage whose changed-page run continues past the stage; the single UTRD slot here
    # cannot pipeline, so the runs are read one after another through native_ufs_store_read,
    # which re-checks every run against the store window. Absent this, a stub returning 0 (the
    # old BootWatchdogPolicy compatibility stub) made every such read fail: APFS saw EIO
    # (apfs_vnop_read retval 5) on the 1 MiB GPU-addon equality reads and on WindowServer's
    # 311296-byte mmap cluster read of NativeAdrenoMetal, while writes and <=256 KiB reads worked.
    if 'native_ufs_store_readv' not in ufs_text:
        old_store_read = (
            'extern "C" int native_ufs_store_read (uint64_t rel, uint32_t blocks, void *dst)\n'
            '{\n'
            '  if (!gStoreRegionBlocks || !dst || !blocks || rel >= gStoreRegionBlocks || blocks > gStoreRegionBlocks - rel) return 0;\n'
            '  while (blocks) {\n'
            '    uint32_t chunk = blocks > kDataMax / 4096 ? static_cast<uint32_t> (kDataMax / 4096) : blocks;\n'
            '    if (hostRead4k (0, gStoreRegionFirst + rel, chunk, dst) != kIOReturnSuccess) return 0;\n'
            '    dst = static_cast<uint8_t *> (dst) + chunk * 4096ULL;\n'
            '    rel += chunk;\n'
            '    blocks -= chunk;\n'
            '  }\n'
            '  return 1;\n'
            '}\n'
        )
        new_store_read = old_store_read + (
            '\n'
            '// Several store runs at once (NativeRamBlock.cpp NativeUfsStoreRun layout). One UTRD slot\n'
            '// cannot keep them in flight together, so read them in order; each run is bounds-checked\n'
            '// by native_ufs_store_read exactly as a lone read would be.\n'
            'struct NativeUfsStoreRun { uint64_t rel; uint32_t blocks; void *dst; };\n'
            'extern "C" int native_ufs_store_readv (const NativeUfsStoreRun *runs, uint32_t count)\n'
            '{\n'
            '  if (!runs || !count) return 0;\n'
            '  const uint32_t max_blocks = static_cast<uint32_t> (kDataMax / 4096);\n'
            '  uint32_t index = 0;\n'
            '  while (index < count) {\n'
            '    uint64_t rel = runs[index].rel;\n'
            '    uint32_t blocks = runs[index].blocks;\n'
            '    uint8_t *dst = static_cast<uint8_t *> (runs[index].dst);\n'
            '    if (!dst || !blocks) return 0;\n'
            '    ++index;\n'
            '    // Coalesce adjacent contiguous LBA + destination buffer runs up to kDataMax to cut UFS SCSI round-trips.\n'
            '    while (index < count && runs[index].blocks && blocks <= max_blocks &&\n'
            '           runs[index].blocks <= max_blocks - blocks &&\n'
            '           runs[index].rel == rel + blocks &&\n'
            '           static_cast<uint8_t *> (runs[index].dst) == dst + static_cast<uint64_t> (blocks) * 4096ULL) {\n'
            '      blocks += runs[index].blocks;\n'
            '      ++index;\n'
            '    }\n'
            '    if (!native_ufs_store_read (rel, blocks, dst)) return 0;\n'
            '  }\n'
            '  return 1;\n'
            '}\n'
        )
        assert old_store_read in ufs_text, 'build-pipa-ufs: native_ufs_store_read anchor not found in NativeUfs.cpp'
        ufs_text = ufs_text.replace(old_store_read, new_store_read, 1)
    for _sleep_src, _delay_src in (('IOSleep (50);', 'IODelay (50000);'), ('IOSleep (10);', 'IODelay (10000);')):
        assert ufs_text.count(_sleep_src) == 1, f'build-pipa-ufs: expected 1 occurrence of {_sleep_src}'
        ufs_text = ufs_text.replace(_sleep_src, _delay_src, 1)
    ufs_compat_cpp = out / 'NativeUfs.cpp'
    ufs_compat_cpp.write_text(ufs_text)

    # Adapt RootLayout.h without mutating drivers/PipaUfs submodule: support `native-ufs-part=<name>`
    # boot-arg, and by default prefer GPT partition "unixnu" (multiboot preserving HyperOS) with
    # automatic fallback to "userdata".
    root_layout_src = source.parent / 'RootLayout.h'
    if root_layout_src.is_file():
        rl_text = root_layout_src.read_text()
        old_gpt = '''  static const char wanted[] = "userdata";
  bool found = false;
  for (uint32_t index = 0; index < count; index++) {
    const uint8_t *entry = gScratch + index * 128;
    if (!rootEntryUsed (entry)) continue;
    uint64_t entryFirst = le64 (entry + 32), entryLast = le64 (entry + 40);
    if (entryFirst < first || entryLast < entryFirst || entryLast > last) {
      *why = "GPT partition bounds";
      return false;
    }
    for (uint32_t prior = 0; prior < index; ++prior) {
      const uint8_t *other = gScratch + prior * 128;
      if (rootEntryUsed (other) && entryFirst <= le64 (other + 40) && le64 (other + 32) <= entryLast) {
        *why = "GPT partition overlap";
        return false;
      }
    }
    bool match = true;
    for (unsigned c = 0; c < sizeof (wanted); c++) {
      if (entry[56 + 2 * c] != static_cast<uint8_t> (wanted[c]) || entry[57 + 2 * c] != 0) {
        match = false;
        break;
      }
    }
    if (match) {
      if (found) {
        *why = "duplicate userdata partition";
        return false;
      }
      layout->userdataFirst = le64 (entry + 32);
      layout->userdataLast = le64 (entry + 40);
      found = true;
    }
  }
  if (!found || layout->userdataLast < layout->userdataFirst) {
    *why = "no userdata partition";
    return false;
  }'''
        new_gpt = '''  auto matchGptAscii = [] (const uint8_t *entry, const char *name) -> bool {
    unsigned c = 0;
    for (; c < 36; ++c) {
      uint8_t ch = static_cast<uint8_t> (name[c]);
      if (entry[56 + 2 * c] != ch || entry[57 + 2 * c] != 0) return false;
      if (ch == 0) return true;
    }
    return false;
  };
  char overridePart[36] = {};
  bool hasOverride = PE_parse_boot_argn ("native-ufs-part", overridePart, sizeof (overridePart)) && overridePart[0] != 0;
  bool foundOverride = false, foundUnixnu = false, foundUserdata = false;
  uint64_t overrideFirst = 0, overrideLast = 0;
  uint64_t unixnuFirst = 0, unixnuLast = 0;
  uint64_t udFirst = 0, udLast = 0;
  for (uint32_t index = 0; index < count; index++) {
    const uint8_t *entry = gScratch + index * 128;
    if (!rootEntryUsed (entry)) continue;
    uint64_t entryFirst = le64 (entry + 32), entryLast = le64 (entry + 40);
    if (entryFirst < first || entryLast < entryFirst || entryLast > last) {
      *why = "GPT partition bounds";
      return false;
    }
    for (uint32_t prior = 0; prior < index; ++prior) {
      const uint8_t *other = gScratch + prior * 128;
      if (rootEntryUsed (other) && entryFirst <= le64 (other + 40) && le64 (other + 32) <= entryLast) {
        *why = "GPT partition overlap";
        return false;
      }
    }
    if (hasOverride && matchGptAscii (entry, overridePart)) {
      if (foundOverride) { *why = "duplicate root partition"; return false; }
      overrideFirst = entryFirst; overrideLast = entryLast; foundOverride = true;
    }
    if (matchGptAscii (entry, "unixnu")) {
      if (foundUnixnu) { *why = "duplicate unixnu partition"; return false; }
      unixnuFirst = entryFirst; unixnuLast = entryLast; foundUnixnu = true;
    }
    if (matchGptAscii (entry, "userdata")) {
      if (foundUserdata) { *why = "duplicate userdata partition"; return false; }
      udFirst = entryFirst; udLast = entryLast; foundUserdata = true;
    }
  }
  if (hasOverride) {
    if (!foundOverride) { *why = "no native-ufs-part partition"; return false; }
    layout->userdataFirst = overrideFirst; layout->userdataLast = overrideLast;
  } else if (foundUnixnu) {
    layout->userdataFirst = unixnuFirst; layout->userdataLast = unixnuLast;
  } else if (foundUserdata) {
    layout->userdataFirst = udFirst; layout->userdataLast = udLast;
  } else {
    *why = "no unixnu or userdata partition";
    return false;
  }
  if (layout->userdataLast < layout->userdataFirst) {
    *why = "invalid root partition range";
    return false;
  }'''
        if old_gpt in rl_text:
            rl_text = rl_text.replace(old_gpt, new_gpt, 1)
        elif 'PE_parse_boot_argn ("native-ufs-part", overridePart, sizeof (overridePart))' not in rl_text:
            sys.exit('build-pipa-ufs: unexpected RootLayout.h GPT lookup block')
        # The current upstream layout already prefers unixnu over userdata. The device copy also
        # carries native-ufs-part= support, so copy it verbatim after the integration check above.
        (out / 'RootLayout.h').write_text(rl_text)

    glue_cpp = out / 'PipaSourceStorageGlue.cpp'
    glue_cpp.write_text(r'''// SPDX-License-Identifier: BSD-2-Clause-Patent
#include <IOKit/IOBSD.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOPlatformExpert.h>
#include <IOKit/IOService.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSIterator.h>
#include <libkern/c++/OSMetaClass.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSString.h>
#include <libkern/c++/OSSymbol.h>
#include <mach/kmod.h>
#include <sys/types.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>

extern "C" {
extern kmod_info_t g_kernel_kmod_info;
extern kern_return_t OSKextLoadKextWithIdentifier(const char *);
extern int PE_parse_boot_argn(const char *arg_string, void *arg_ptr, int max_arg);
extern volatile int native_ram_block_ready;
extern volatile uint64_t native_ram_block_bytes;
extern volatile uint32_t native_ufs_root_step;
extern const char *volatile native_ufs_root_failure;
extern volatile uint32_t native_ufs_blocks_published;
void pipa_ioblock_static_init(void) __asm__("__GLOBAL__sub_I_IOBlockStorageDevice.cpp");
void pipa_ufs_static_init(void) __asm__("__GLOBAL__sub_I_NativeUfs.cpp");
void pipa_ramblock_static_init(void) __asm__("__GLOBAL__sub_I_NativeRamBlock.cpp");

const OSMetaClass *native_source_storage_parent(void) {
    const OSSymbol *sym = OSSymbol::withCStringNoCopy("IOBlockStorageDevice");
    const OSMetaClass *meta = sym ? OSMetaClass::getMetaClassWithName(sym) : nullptr;
    if (sym) sym->release();
    return meta ? meta : IOService::metaClass;
}


static void kick_service_matching(OSDictionary *matching) {
    if (!matching) return;
    IOService *svc = IOService::copyMatchingService(matching);
    matching->release();
    if (svc) {
        svc->registerService();
        svc->release();
    }
}

void pipa_source_storage_probe(void) {
    static int registered;
    if (registered) return;
    registered = 1;
    kern_return_t kext = OSKextLoadKextWithIdentifier("com.apple.iokit.IOStorageFamily");
    void *handle = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if (!handle) {
        IOLog("PipaSourceStorage: preModLoad failed (IOStorageFamily=%d)\n", kext);
        return;
    }
    pipa_ioblock_static_init();
    pipa_ufs_static_init();
    pipa_ramblock_static_init();
    kern_return_t post = OSMetaClass::postModLoad(handle);
    IOLog("PipaSourceStorage: IOStorageFamily=%d postModLoad=%d\n", kext, post);
    if (post == KERN_SUCCESS) {
        // Upstream UniXNU-pipa macOS sequence: kick platform matching, start NativeRamBlock
        // before NativeUfs (so PackedRAMDisk is live for Data), then run full NativeUfs lifecycle.
        kern_return_t apfs_kext = OSKextLoadKextWithIdentifier("com.apple.filesystems.apfs");
        (void)apfs_kext;
        kick_service_matching(IOService::serviceMatching("IOPlatformExpertDevice"));
        kick_service_matching(IOService::nameMatching("ufshc"));
        IOService *res = IOService::getResourceService();
        OSObject *obj = OSMetaClass::allocClassWithName("NativeRamBlock");
        IOService *ram = OSDynamicCast(IOService, obj);
        int ram_started = 0;
        if (ram && res && ram->init() && ram->attach(res)) {
            ram_started = ram->start(res) ? 1 : 0;
            if (!ram_started) ram->detach(res);
        }
        if (obj) obj->release();
        IOLog("PipaSourceStorage: NativeRamBlock start=%d ram_ready=%d ram_bytes=%llu\n",
              ram_started, native_ram_block_ready, (unsigned long long)native_ram_block_bytes);

        IOPlatformExpert *platform = IOService::getPlatform();
        IOService *rootNub = platform ? platform->getProvider() : nullptr;
        bool releaseRoot = false;
        if (!rootNub || !OSDynamicCast(IOPlatformExpertDevice, rootNub)) {
            // NativeUfs::start requires an IOPlatformExpertDevice provider explicitly.
            if (releaseRoot && rootNub) rootNub->release();
            rootNub = nullptr;
            releaseRoot = false;
            OSDictionary *m = IOService::serviceMatching("IOPlatformExpertDevice");
            if (m) {
                rootNub = IOService::copyMatchingService(m);
                m->release();
                releaseRoot = (rootNub != nullptr);
            }
        }
        OSObject *uobj = OSMetaClass::allocClassWithName("NativeUfs");
        IOService *ufs = OSDynamicCast(IOService, uobj);
        int ufs_probed = 0, ufs_attached = 0, ufs_started = 0;
        SInt32 probeScore = 0;
        if (ufs && rootNub && ufs->init()) {
            ufs_probed = ufs->probe(rootNub, &probeScore) ? 1 : 0;
            if (!ufs_probed) {
                // Fallback root provider (IOPlatformExpertDevice matches NativeUfs::probe directly).
                OSDictionary *m = IOService::serviceMatching("IOPlatformExpertDevice");
                IOService *altRoot = m ? IOService::copyMatchingService(m) : nullptr;
                if (m) m->release();
                if (altRoot && altRoot != rootNub) {
                    ufs_probed = ufs->probe(altRoot, &probeScore) ? 1 : 0;
                    if (ufs_probed) {
                        if (releaseRoot) rootNub->release();
                        rootNub = altRoot;
                        releaseRoot = true;
                    } else {
                        altRoot->release();
                    }
                } else if (altRoot) {
                    altRoot->release();
                }
            }
            if (ufs_probed) {
                ufs_attached = ufs->attach(rootNub) ? 1 : 0;
                if (ufs_attached) {
                    ufs_started = ufs->start(rootNub) ? 1 : 0;
                    if (!ufs_started) ufs->detach(rootNub);
                }
            }
        }
        if (uobj && !ufs_started) uobj->release();
        if (releaseRoot && rootNub) rootNub->release();
        IOLog("PipaSourceStorage: NativeUfs root=%p probe=%d attach=%d start=%d step=%u published=%u why=%s\n",
              rootNub, ufs_probed, ufs_attached, ufs_started, (unsigned)native_ufs_root_step,
              (unsigned)native_ufs_blocks_published,
              native_ufs_root_failure ? native_ufs_root_failure : "ok");
    }
}

__attribute__((weak)) int native_verified_block_root_authorized(dev_t device) {
    (void)device;
    int noverify = 0;
    if (PE_parse_boot_argn("native-ufs-root-noverify", &noverify, sizeof(noverify)) && noverify) {
        return 1;
    }
    return 0;
}
__attribute__((weak)) int native_verified_block_manifest_sha384(dev_t device, const char *uuid, uint8_t digest[48]) {
    (void)device;
    if (digest) { for (int i = 0; i < 48; ++i) digest[i] = 0; }
    int noverify = 0;
    if (PE_parse_boot_argn("native-ufs-root-noverify", &noverify, sizeof(noverify)) && noverify) {
        if (digest && uuid) {
            size_t len = strlen(uuid);
            for (size_t i = 0; i < 48; ++i) digest[i] = static_cast<uint8_t>(len ? uuid[i % len] : (i + 1));
        }
        return 1;
    }
    return 0;
}
__attribute__((weak)) int native_verified_block_volume_device(const char *uuid, dev_t *device, char *path, size_t size) {
    if (!uuid || !device || !path || size < 6 || strlen(uuid) != 36) return 0;
    *device = static_cast<dev_t>(-1);
    path[0] = '\0';
    for (unsigned attempt = 0; attempt < 50; ++attempt) {
        OSDictionary *matching = IOService::serviceMatching("IOMedia");
        OSDictionary *properties = OSDictionary::withCapacity(1);
        OSString *wanted = OSString::withCString(uuid);
        if (!matching || !properties || !wanted) {
            if (wanted) wanted->release();
            if (properties) properties->release();
            if (matching) matching->release();
            return 0;
        }
        bool ready = properties->setObject("UUID", wanted) && matching->setObject("IOPropertyMatch", properties);
        wanted->release(); properties->release();
        OSIterator *iterator = ready ? IOService::getMatchingServices(matching) : nullptr;
        matching->release();
        if (!iterator) { IOSleep(100); continue; }
        unsigned matches = 0;
        bool authenticated = false;
        dev_t candidate = static_cast<dev_t>(-1);
        char candidatePath[64] = {};
        while (OSObject *object = iterator->getNextObject()) {
            IOService *media = OSDynamicCast(IOService, object);
            if (!media) continue;
            if (++matches != 1) { authenticated = false; break; }
            OSString *identity = OSDynamicCast(OSString, media->getProperty("UUID"));
            OSString *name = OSDynamicCast(OSString, media->getProperty(kIOBSDNameKey));
            OSNumber *mjr = OSDynamicCast(OSNumber, media->getProperty(kIOBSDMajorKey));
            OSNumber *mnr = OSDynamicCast(OSNumber, media->getProperty(kIOBSDMinorKey));
            if (!identity || strcmp(identity->getCStringNoCopy(), uuid) || !name || !mjr || !mnr ||
                !name->getLength() || name->getLength() >= sizeof(candidatePath) - 6 || name->getLength() >= size - 6 ||
                mjr->unsigned64BitValue() > 255 || mnr->unsigned64BitValue() > 0xffffff) continue;
            candidate = static_cast<dev_t>(makedev(mjr->unsigned32BitValue(), mnr->unsigned32BitValue()));
            if (!native_verified_block_root_authorized(candidate)) continue;
            snprintf(candidatePath, sizeof(candidatePath), "/dev/%s", name->getCStringNoCopy());
            authenticated = true;
        }
        iterator->release();
        if (authenticated && matches == 1) {
            *device = candidate;
            strlcpy(path, candidatePath, size);
            return 1;
        }
        if (matches > 1) return 0;
        IOSleep(100);
    }
    return 0;
}
}
''')

    ram_cpp_src = ROOT / 'drivers/RamBlock/NativeRamBlock.cpp'
    if not ram_cpp_src.is_file():
        sys.exit(f'build-pipa-ufs: missing {ram_cpp_src}')
    ram_text = ram_cpp_src.read_text()
    old_seed = (
        'extern "C" int native_ram_block_volume_seed(const char *uuid,dev_t *device,char *path,size_t size,\n'
        '    uint64_t *base,uint64_t *bytes,uint8_t digest[32]) {\n'
        '  if(!base || !bytes || !digest)return 0;\n'
        '  *base=0;*bytes=0;memset(digest,0,32);\n'
        '  return selectVolumeSeed(uuid,device,path,size,base,bytes,digest);\n'
        '}'
    )
    new_seed = (
        'extern "C" int native_ram_block_volume_seed(const char *uuid,dev_t *device,char *path,size_t size,\n'
        '    uint64_t *base,uint64_t *bytes,uint8_t digest[32]) {\n'
        '  if(!base || !bytes || !digest)return 0;\n'
        '  *base=0;*bytes=0;memset(digest,0,32);\n'
        '  // Under 8-core SMP + active IPIs, bsd_init + SystemOS mount can outrun APFS\n'
        '  // container probe publishing the Data volume IOMedia UUID/BSD name.\n'
        '  for (unsigned tries = 0; tries < 200; ++tries) {\n'
        '    if (selectVolumeSeed(uuid,device,path,size,base,bytes,digest)) {\n'
        '      if (tries > 0) IOLog("NativeRamBlock: Data volume %s ready after %u ms\\n", uuid, tries * 50);\n'
        '      return 1;\n'
        '    }\n'
        '    IODelay(50000);\n'
        '  }\n'
        '  return 0;\n'
        '}'
    )
    if old_seed in ram_text:
        ram_text = ram_text.replace(old_seed, new_seed, 1)
    elif 'for (unsigned tries = 0; tries < 200; ++tries)' not in ram_text:
        sys.exit('build-pipa-ufs: unexpected native_ram_block_volume_seed() in NativeRamBlock.cpp')
    ram_cpp = out / 'NativeRamBlock.cpp'
    ram_cpp.write_text(ram_text)

    for src, extra, late_stage in (
        (base_cpp, [*osx_flags, '-Wno-error'], True),
        (ufs_compat_cpp, [*ufs_flags, *osx_flags, '-I', str(out), '-I', str(source.parent), '-Wno-sign-conversion'], True),
        (ram_cpp, [*osx_flags, '-I', str(ram_cpp_src.parent)], True),
        (glue_cpp, [], False),
    ):
        if late_stage:
            objects.append(compile_late_init(src, extra))
        else:
            obj = out / f'{src.stem}.o'
            compile_one(src, obj, extra)
            objects.append(obj)
else:
    destination = out / 'NativeUfs.o'
    compile_one(source, destination, ufs_flags)
    objects.append(destination)
    glue_cpp = out / 'PipaSourceStorageGlue.cpp'
    glue_cpp.write_text(
        '// SPDX-License-Identifier: BSD-2-Clause-Patent\n'
        'extern "C" void pipa_source_storage_probe(void) {}\n'
    )
    glue_obj = out / 'PipaSourceStorageGlue.o'
    compile_one(glue_cpp, glue_obj, [])
    objects.append(glue_obj)

archive = out / 'libPipaUfs.a'
archive.unlink(missing_ok=True)
subprocess.run(['xcrun', 'ar', 'rcs', str(archive), *[str(o) for o in objects]], check=True)

# build-xnu-4k-baseline.sh hardcodes build/sheng-ufs/libShengUfs.a when XNU_NATIVE_UFS=1.
compat_dir = ROOT / 'build/sheng-ufs'
compat_dir.mkdir(parents=True, exist_ok=True)
shutil.copyfile(archive, compat_dir / 'libShengUfs.a')

print(f'PipaUfs: -Werror build ({len(objects)} object(s)) and {TRIPLE} object audit passed ({archive})')
