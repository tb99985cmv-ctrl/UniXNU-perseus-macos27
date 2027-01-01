#!/usr/bin/env python3
"""Package the patched Perseus macOS 27.3 kernel with official UniXNU payload/ramdisk helpers.

Uses official payload.build (official devicetree.generate, unixnu.toml and mtools FAT
volume) and official ramdisk.encode/decode (UNXNFAT1 with TianoCompress --uefi), then
appends the UNXNFAT1 container after the verified Mu-Silicium/BootShim Android prefix.
Reuses only official loaders already inside that prefix (UniXNU menu + DarwinBoot).
"""
import argparse
import ast
import gzip
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
DEFAULT_PREFIX_SHA256 = 'b48d70750995eaee02ceb604b257875f8a06e435d57224de1d36933c1bbdb9ff'
PREFIX_LEN = 0x1AE000


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def mtools_env():
    return dict(os.environ, MTOOLS_SKIP_CHECK='1', TZ='UTC')


def mcopy_from(fat, src, dst):
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(['mcopy', '-i', str(fat), src, str(dst)], env=mtools_env(), check=True, capture_output=True)
    return dst


def mcopy_to(fat, src, dst):
    subprocess.run(['mdel', '-i', str(fat), dst], env=mtools_env(), check=False, capture_output=True)
    subprocess.run(['mcopy', '-i', str(fat), str(src), dst], env=mtools_env(), check=True, capture_output=True)


def load_adt_alias_helper(device):
    """Reuse add_aapl_phandle_aliases from export-perseus-adt.py without running its CLI top-level."""
    source_path = Path(device) / 'scripts/export-perseus-adt.py'
    tree = ast.parse(source_path.read_text(encoding='utf-8'))
    wanted = {'_parse_tree', '_serialize_tree', 'add_aapl_phandle_aliases'}
    nodes = [node for node in tree.body
             if (isinstance(node, ast.FunctionDef) and node.name in wanted)
             or (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'PROP_FMT' for t in node.targets))]
    module = ast.Module(body=nodes, type_ignores=[])
    ns = {'struct': struct}
    exec(compile(ast.fix_missing_locations(module), str(source_path), 'exec'), ns)
    return ns['add_aapl_phandle_aliases']


DARWINBOOT_GUID = '1b64af87-8415-4b57-9b16-680d70913b9f'
DARWINBOOT_LATEST = 'e27fa7b0708023282b7bc9850e2b913efe96b51c'
PAGE_SIZE = 4096


def build_boot_image_with_loader(prefix, unxfat_bytes, darwinboot_pe, boot_template):
    """Replace embedded DarwinBoot PE via official boot_template and repack Android v1 boot image.

    Preserves the exact BootShim, all other 94 inner-FV modules and the appended hardware DTB;
    updates only kernel_size and ramdisk_size in the original 4 KiB Android header.
    """
    page = PAGE_SIZE
    k_size, k_addr, _, r_addr, second_size = struct.unpack_from('<5I', prefix, 8)
    assert struct.unpack_from('<I', prefix, 40)[0] == 1 and second_size == 0, 'expected Android v1 prefix header'
    assert prefix[page:page + 2] == b'\x1f\x8b', 'prefix kernel payload must be gzip'
    decoder = zlib.decompressobj(31)
    combined = decoder.decompress(prefix[page:page + k_size])
    tree = decoder.unused_data
    assert combined[56:60] == b'ARMd' and tree[:4] == b'\xd0\x0d\xfe\xed', 'unexpected BootShim or DTB layout'
    fv_start = combined.find(b'_FVH', 64) - 40
    assert fv_start >= 64
    fd_len = struct.unpack_from('<Q', combined, fv_start + 32)[0]
    shim, fd = combined[:fv_start], combined[fv_start:fv_start + fd_len]
    old_pe = boot_template.loader_pe(fd, DARWINBOOT_GUID)
    assert darwinboot_pe != old_pe, 'replacement DarwinBoot PE is identical to embedded one'
    new_fd, replace_report = boot_template.replace_loader(fd, darwinboot_pe, DARWINBOOT_GUID)
    assert len(new_fd) == len(fd)
    new_combined = shim + new_fd
    new_kernel = gzip.compress(new_combined, mtime=0) + tree

    header = bytearray(prefix[:page])
    struct.pack_into('<I', header, 8, len(new_kernel))
    struct.pack_into('<I', header, 16, len(unxfat_bytes))
    kernel_pages = (len(new_kernel) + page - 1) // page * page
    ramdisk_offset = page + kernel_pages
    image = bytearray(bytes(header) + new_kernel + bytes(ramdisk_offset - page - len(new_kernel)) + unxfat_bytes)
    if len(image) % page:
        image.extend(b'\x00' * (page - len(image) % page))

    # Full byte roundtrip verification from the produced image.
    img = bytes(image)
    rk_size, rk_addr, rr_size, rr_addr, rsec = struct.unpack_from('<5I', img, 8)
    assert (rk_size, rk_addr, rr_size, rr_addr, rsec) == (len(new_kernel), k_addr, len(unxfat_bytes), r_addr, 0)
    z2 = zlib.decompressobj(31)
    c2 = z2.decompress(img[page:page + rk_size])
    assert c2 == new_combined and z2.unused_data == tree
    assert boot_template.loader_pe(c2[fv_start:fv_start + fd_len], DARWINBOOT_GUID) == darwinboot_pe
    r_off = page + (rk_size + page - 1) // page * page
    assert img[r_off:r_off + rr_size] == unxfat_bytes
    replace_report['embedded_previous_loader_sha256'] = hashlib.sha256(old_pe).hexdigest()
    return img, replace_report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--unixnu', required=True, help='UniXNU checkout root')
    parser.add_argument('--device', default=str(DEVICE), help='perseus device repository root')
    parser.add_argument('--out', default=str(DEVICE.parent / 'out'), help='UniXNU --out directory')
    parser.add_argument('--os', default='macos-27')
    parser.add_argument('--unique-chip-id', default='00000001')
    parser.add_argument('--boot-prefix', default=str(DEVICE / 'assets/boot_prefix_1ae000.bin'))
    parser.add_argument('--darwinboot-efi', required=True, help='freshly built DarwinBoot.efi (pinned upstream revision)')
    parser.add_argument('--darwinboot-revision', default=DARWINBOOT_LATEST)
    parser.add_argument('--output-dir', help='output directory (default: <work>/boot-v32)')
    args = parser.parse_args()

    uni = Path(args.unixnu).resolve()
    device = Path(args.device).resolve()
    out = Path(args.out).resolve()
    os.chdir(uni)
    sys.path.insert(0, str(uni / 'scripts'))

    from unixnu import boot_template, cli, config, payload, ramdisk  # noqa: E402

    argv = [
        'build', 'payload', '-D', str(device), '--out', str(out), '--os', args.os,
        '--unique-chip-id', args.unique_chip_id,
    ]
    parsed = cli.parser().parse_args(argv)
    ctx = config.Context(parsed)
    ctx.need_config()

    kernel = ctx.work / 'kernel/kernel.macho'
    assert kernel.is_file(), f'patched kernel not found: {kernel}'
    inputs_path = ctx.work / 'runtime/inputs.json'
    assert inputs_path.is_file(), f'runtime inputs.json not found: {inputs_path}; run build runtime kernel first'
    runtime_info = json.loads(inputs_path.read_text(encoding='utf-8'))
    rt_inputs = runtime_info['inputs']
    for key in ('data_ramdisk', 'trust_cache', 'gpu_addon'):
        assert key in rt_inputs, f'missing {key} in {inputs_path}'
        p = Path(rt_inputs[key]['path'])
        assert p.is_file(), f'runtime {key} missing: {p}'
        assert sha256_file(p) == rt_inputs[key]['sha256'], f'runtime {key} sha256 mismatch: {p}'
    data_seed = Path(rt_inputs['data_ramdisk']['path'])
    trust_bundle = Path(rt_inputs['trust_cache']['path'])
    gpu_addon = Path(rt_inputs['gpu_addon']['path'])

    cfg = ctx.need_config()
    assert cfg.get('XNU_OWNER_DATA_VOLUME_UUID') == runtime_info['data_volume_uuid'], (
        f"kernel DATA UUID {cfg.get('XNU_OWNER_DATA_VOLUME_UUID')} != seed UUID {runtime_info['data_volume_uuid']}")

    ctx.args.data_ramdisk = str(data_seed)
    ctx.args.owner_trust_cache = str(trust_bundle)
    ctx.args.gpu_addon = str(gpu_addon)
    ctx.args.skip_setup = False
    ctx.args.unique_chip_id = args.unique_chip_id
    ctx.uefi = ctx.option('uefi', 'UNIXNU_UEFI')

    payload.begin_build(ctx)
    payload.build(ctx, kernel=kernel)
    payload.finish_build(ctx)

    out_payload, fat_image, report_path = payload.paths(ctx)
    assert fat_image.is_file()

    # Add AAPL,phandle aliases for XNU IOKit AddPHandle (official generator emits phandle).
    add_aliases = load_adt_alias_helper(device)
    with tempfile.TemporaryDirectory(prefix='perseus-fat-adt-') as td:
        td_path = Path(td)
        adt_in_fat = mcopy_from(fat_image, '::/EFI/UniXNU/Payloads/kernel.macho.adt', td_path / 'kernel.macho.adt')
        original_adt = adt_in_fat.read_bytes()
        new_adt, changed = add_aliases(original_adt)
        adt_in_fat.write_bytes(new_adt)
        mcopy_to(fat_image, adt_in_fat, '::/EFI/UniXNU/Payloads/kernel.macho.adt')
        adt_verify = mcopy_from(fat_image, '::/EFI/UniXNU/Payloads/kernel.macho.adt', td_path / 'adt-verify.bin')
        assert adt_verify.read_bytes() == new_adt, 'FAT ADT writeback verification failed'
        print(f'ADT AAPL,phandle aliases added: {len(changed)}')

        # Byte-verify FAT contents by extracting back and comparing hashes.
        for name, expected in (
            ('kernel.macho', sha256_file(kernel)),
            ('kernel.macho.trustcache', sha256_file(trust_bundle)),
            ('kernel.macho.gpuaddon', sha256_file(gpu_addon)),
            ('scratch-data.img', sha256_file(data_seed)),
        ):
            got = mcopy_from(fat_image, f'::/EFI/UniXNU/Payloads/{name}', td_path / name)
            assert sha256_file(got) == expected, f'FAT byte verification failed for {name}'

        toml_text = mcopy_from(fat_image, '::/EFI/UniXNU/unixnu.toml', td_path / 'unixnu.toml').read_text(encoding='utf-8')

    adt_blob = new_adt
    for token in (b'PackedRAMDisk', b'TrustCache', b'GpuAddon', b'unique-chip-id', b'chip-id', b'darwinboot-memory-size'):
        assert token in adt_blob, f'ADT missing required property {token}'
    for text in ('type = "xnu"', 'initrd = "Payloads/scratch-data.img"', 'timeout = 0', 'native-ufs-probe=0'):
        assert text in toml_text, f'unixnu.toml missing {text}'
    assert 'native-ufs-probe=16' not in toml_text and 'native-ufs-diagnostics=1' not in toml_text

    # Official UNXNFAT1 encode + decode roundtrip proof.
    output_dir = Path(args.output_dir).resolve() if args.output_dir else ctx.work / 'boot-v32'
    output_dir.mkdir(parents=True, exist_ok=True)
    unxfat = output_dir / 'payload.unxnfat1'
    ramdisk.encode(fat_image, unxfat)
    decoded = output_dir / 'payload.decoded.img'
    ramdisk.decode(unxfat, decoded)
    fat_sha = sha256_file(fat_image)
    assert sha256_file(decoded) == fat_sha, 'UNXNFAT1 roundtrip SHA-256 mismatch'
    decoded.unlink()

    prefix = Path(args.boot_prefix).read_bytes()
    assert len(prefix) == PREFIX_LEN and prefix[:8] == b'ANDROID!', 'bad boot prefix'
    assert hashlib.sha256(prefix).hexdigest() == DEFAULT_PREFIX_SHA256, 'boot prefix sha256 mismatch'
    darwinboot_efi = Path(args.darwinboot_efi).resolve()
    assert darwinboot_efi.is_file() and darwinboot_efi.read_bytes()[:2] == b'MZ', 'missing or invalid DarwinBoot.efi'
    unxfat_bytes = unxfat.read_bytes()
    image_bytes, loader_report = build_boot_image_with_loader(
        prefix, unxfat_bytes, darwinboot_efi.read_bytes(), boot_template
    )

    boot_img = output_dir / 'boot_perseus_v32_darwinboot.img'
    boot_img.write_bytes(image_bytes)
    shutil.copyfile(fat_image, output_dir / 'payload.img')
    (output_dir / 'unixnu.toml').write_text(toml_text, encoding='utf-8')

    manifest = {
        'schema': 'perseus-darwinboot-v32',
        'kernel_sha256': sha256_file(kernel),
        'adt_sha256': hashlib.sha256(new_adt).hexdigest(),
        'data_seed_sha256': sha256_file(data_seed),
        'data_volume_uuid': runtime_info['data_volume_uuid'],
        'trust_bundle_sha256': sha256_file(trust_bundle),
        'boot_shims_addon_sha256': sha256_file(gpu_addon),
        'fat_sha256': fat_sha,
        'unxnfat1_sha256': sha256_file(unxfat),
        'unxnfat1_bytes': len(unxfat_bytes),
        'boot_img': boot_img.name,
        'boot_img_bytes': boot_img.stat().st_size,
        'boot_img_sha256': sha256_file(boot_img),
        'unixnu_toml_sha256': hashlib.sha256(toml_text.encode('utf-8')).hexdigest(),
        'darwinboot_revision': args.darwinboot_revision,
        'darwinboot_loader': loader_report,
    }
    (output_dir / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    (output_dir / 'inputs.json').write_bytes(inputs_path.read_bytes())
    if report_path.is_file():
        shutil.copyfile(report_path, output_dir / 'payload.json')
    print(json.dumps(manifest, indent=2))


if __name__ == '__main__':
    main()
