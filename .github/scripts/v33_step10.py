import sys, os, json, shutil, subprocess, traceback, re, hashlib, struct, zlib, time
from pathlib import Path

root = Path.cwd()
dev = root / 'device'
uni = root / 'unixnu-deps/UniXNU'
out = root / 'out'
diag = Path('/tmp/v33-diag-out')
if diag.exists():
    shutil.rmtree(diag)
diag.mkdir(parents=True, exist_ok=True)
log_lines = []

def log(*a):
    s = ' '.join(str(x) for x in a)
    print(s, flush=True)
    log_lines.append(s)

def gh_err(title, text):
    t = str(text).replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
    print(f'::error title={title}::{t[-1800:]}', flush=True)

def sh(cmd, **kw):
    log('RUN:', ' '.join(str(x) for x in cmd[:2]), f'({len(cmd)} args)')
    p = subprocess.run([str(x) for x in cmd], capture_output=True, text=True, **kw)
    log('RC =', p.returncode)
    if p.stdout:
        log('--- STDOUT ---\n' + p.stdout[-12000:])
    if p.stderr:
        log('--- STDERR ---\n' + p.stderr[-12000:])
    return p

def save_logs():
    (diag / 'pack-step.log').write_text('\n'.join(log_lines) + '\n', encoding='utf-8')

def git_push_dir(branch, src_dir, message, split_files=False):
    tmp = Path('/tmp') / ('pub-git-' + branch)
    if tmp.exists():
        shutil.rmtree(tmp)
    if split_files:
        tmp.mkdir(parents=True)
        for f in sorted(Path(src_dir).iterdir()):
            if f.is_file() and f.stat().st_size > 8 * 1024 * 1024:
                data = f.read_bytes()
                n = (len(data) + 8*1024*1024 - 1) // (8*1024*1024)
                for i in range(n):
                    (tmp / (f.name + f'.part{i:02d}')).write_bytes(data[i*8*1024*1024:(i+1)*8*1024*1024])
            elif f.is_file():
                shutil.copy2(f, tmp / f.name)
        (tmp / 'CHUNKED.txt').write_text('Files >8MiB are split as <name>.partNN; concatenate in order.\n')
    else:
        shutil.copytree(src_dir, tmp)
    (tmp / 'README.txt').write_text(message + '\n')
    subprocess.run(['git', 'init', '-q'], cwd=tmp, check=True)
    subprocess.run(['git', 'config', 'user.name', 'github-actions[bot]'], cwd=tmp, check=True)
    subprocess.run(['git', 'config', 'user.email', 'github-actions[bot]@users.noreply.github.com'], cwd=tmp, check=True)
    subprocess.run(['git', 'config', 'http.postBuffer', '524288000'], cwd=tmp, check=True)
    subprocess.run(['git', 'config', 'http.version', 'HTTP/1.1'], cwd=tmp, check=True)
    subprocess.run(['git', 'add', '-A'], cwd=tmp, check=True)
    subprocess.run(['git', 'commit', '-q', '-m', message], cwd=tmp, check=True)
    url = f"https://x-access-token:{os.environ['GH_TOKEN']}@github.com/{os.environ['GITHUB_REPOSITORY']}.git"
    last_err = ''
    for attempt in range(4):
        p = subprocess.run(
            ['git', '-c', 'http.lowSpeedLimit=1024', '-c', 'http.lowSpeedTime=120', 'push', '--force', url, f'HEAD:refs/heads/{branch}'],
            cwd=tmp, capture_output=True, text=True)
        log('PUSH branch', branch, 'attempt', attempt+1, 'rc =', p.returncode, p.stderr[-600:])
        if p.returncode == 0:
            return True
        last_err = p.stderr[-1500:]
        time.sleep(5)
    gh_err('GIT_PUSH_FAILED_' + branch.replace('-', '_'), f'{branch}: {last_err}')
    return False

EXPECTED_KERNEL_SHA = 'c75df155607da190299ee6b408dff0fb0041e2f0b01c45bbb125721c8622b952'
DATA_UUID_EXPECTED = 'A8E070FC-A146-4CB4-8E9E-D41CA24CF3B6'
status = {'pack_ok': False, 'published': {}}

try:
    log('PYTHON =', sys.version, sys.executable)
    import ctypes, lzma, _lzma as _lzma_ext
    log('lzma wrapper =', lzma.__file__, 'C ext =', _lzma_ext.__file__)
    _lib = ctypes.CDLL(_lzma_ext.__file__)
    _lib.lzma_version_number.restype = ctypes.c_uint32
    lv = _lib.lzma_version_number()
    log('linked liblzma version_number =', lv)
    assert lzma.decompress(lzma.compress(b'v33-lzma-probe')) == b'v33-lzma-probe', 'basic lzma roundtrip failed'
    assert sys.version_info[:3] == (3, 13, 18), f'unexpected python {sys.version}'

    work_dir = Path(os.environ['WORK_DIR']).resolve()
    kdst = work_dir / 'kernel/kernel.macho'
    kdst.parent.mkdir(parents=True, exist_ok=True)
    cands = list((root / 'downloaded-kernel').rglob('kernel.macho'))
    assert cands, 'downloaded artifact missing kernel.macho'
    shutil.copyfile(cands[0], kdst)
    ksha = hashlib.sha256(kdst.read_bytes()).hexdigest()
    log('kernel.macho sha256 =', ksha)
    assert ksha == EXPECTED_KERNEL_SHA, f'kernel sha mismatch: {ksha}'

    sys.path.insert(0, str(uni / 'scripts'))
    from unixnu import config, cli, boot_template
    prefix_bytes = (dev / 'assets/boot_prefix_1ae000.bin').read_bytes()
    k_size = struct.unpack_from('<I', prefix_bytes, 8)[0]
    dec = zlib.decompressobj(31)
    combined = dec.decompress(prefix_bytes[4096:4096+k_size])
    fv_start = combined.find(b'_FVH', 64) - 40
    fd_len = struct.unpack_from('<Q', combined, fv_start + 32)[0]
    fd = combined[fv_start:fv_start+fd_len]
    test_pe = b'MZ' + os.urandom(120000)
    test_fd, rep = boot_template.replace_loader(fd, test_pe, '1b64af87-8415-4b57-9b16-680d70913b9f')
    assert boot_template.loader_pe(test_fd, '1b64af87-8415-4b57-9b16-680d70913b9f') == test_pe
    log('PREFLIGHT LZMA roundtrip OK on real FV')

    rtdir = Path('/tmp/v33-rt-reuse')
    if rtdir.exists():
        shutil.rmtree(rtdir)
    token_url = f"https://x-access-token:{os.environ['GH_TOKEN']}@github.com/{os.environ['GITHUB_REPOSITORY']}.git"
    pf = sh(['git', 'clone', '--depth', '1', '--branch', 'v33-runtime-assets', token_url, str(rtdir)])
    assert pf.returncode == 0, 'clone v33-runtime-assets failed'
    info = json.loads((rtdir / 'inputs.json').read_text())
    local_map = {'data_ramdisk': 'data.dbr', 'trust_cache': 'owner-trust.bundle', 'gpu_addon': 'desktop-addon.bin'}
    valid = info.get('data_volume_uuid') == DATA_UUID_EXPECTED
    for k, fn in local_map.items():
        p = rtdir / fn
        if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != info['inputs'][k]['sha256']:
            valid = False
        else:
            info['inputs'][k]['path'] = str(p.resolve())
    assert valid, 'v33-runtime-assets validation failed'
    in_work = work_dir / 'runtime/inputs.json'
    in_work.parent.mkdir(parents=True, exist_ok=True)
    in_work.write_text(json.dumps(info, indent=2) + '\n')
    log('REUSED runtime inputs OK (skipped seed + runtime rebuild)')

    argv_c = ['build', 'runtime', '-D', str(dev), '--out', str(out), '--os', 'macos-27', '--unique-chip-id', '00000001']
    ctx_c = config.Context(cli.parser().parse_args(argv_c))
    ctx_c.need_config()
    t = ctx_c.config_path.read_text()
    t, n = re.subn(r'^CONFIG_XNU_OWNER_DATA_VOLUME_UUID=.*$', f'CONFIG_XNU_OWNER_DATA_VOLUME_UUID="{DATA_UUID_EXPECTED}"', t, flags=re.M)
    log('config_path', ctx_c.config_path, 'UUID replacements =', n)
    if n == 1:
        ctx_c.config_path.write_text(t)

    cmd = [sys.executable, str(dev / 'scripts/pack-perseus-darwinboot.py'),
           '--unixnu', str(uni), '--device', str(dev), '--out', str(out), '--os', 'macos-27',
           '--unique-chip-id', '00000001',
           '--darwinboot-efi', str(Path(os.environ['RUNNER_TEMP']) / 'darwinboot-loader/build/DarwinBoot/RELEASE_CLANGPDB/AARCH64/DarwinBoot.efi'),
           '--darwinboot-revision', 'e27fa7b0708023282b7bc9850e2b913efe96b51c',
           '--output-dir', str(out / 'boot-v33')]
    p1 = sh(cmd, cwd=uni)
    bdir = out / 'boot-v33'
    bdir32 = bdir / 'boot_perseus_v32_darwinboot.img'
    bdir33 = bdir / 'boot_perseus_v33_darwinboot.img'
    if bdir32.is_file() and not bdir33.is_file():
        shutil.copy2(bdir32, bdir33)
    ok = bdir33.is_file() and (bdir / 'manifest.json').is_file() and p1.returncode == 0
    status['pack_ok'] = ok
    log('OFFICIAL PACK OK =', ok)
except Exception:
    status['error'] = traceback.format_exc()
    log('EXCEPTION:\n' + status['error'])

save_logs()
small_dir = Path('/tmp/v33-small-result')
if small_dir.exists():
    shutil.rmtree(small_dir)
small_dir.mkdir()
shutil.copy2(diag / 'pack-step.log', small_dir / 'pack-step.log')
(small_dir / 'status.json').write_text(json.dumps(status, indent=2) + '\n')
bdir = out / 'boot-v33'
for fn in ('manifest.json', 'unixnu.toml'):
    if (bdir / fn).is_file():
        shutil.copy2(bdir / fn, small_dir / fn)
try:
    status['published']['v33-pack-result'] = git_push_dir('v33-pack-result', small_dir, f'v33 pack result run {os.environ.get("GITHUB_RUN_ID")}')
except Exception:
    gh_err('PUBLISH_SMALL_CRASH', traceback.format_exc())
    status['published']['v33-pack-result'] = False

if status['pack_ok']:
    stage = Path('/tmp/v33-full-stage')
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir()
    for fn in ('boot_perseus_v33_darwinboot.img', 'manifest.json', 'unixnu.toml'):
        if (bdir / fn).is_file():
            shutil.copy2(bdir / fn, stage / fn)
    try:
        full_ok = git_push_dir('v33-boot-image', stage, f'v33 official pack image run {os.environ.get("GITHUB_RUN_ID")}')
    except Exception:
        gh_err('PUBLISH_FULL_CRASH', traceback.format_exc())
        full_ok = False
    status['published']['v33-boot-image'] = full_ok
    if not full_ok:
        try:
            status['published']['v33-boot-chunks'] = git_push_dir(
                'v33-boot-chunks', stage, f'v33 official pack image 8MiB chunks run {os.environ.get("GITHUB_RUN_ID")}', split_files=True)
        except Exception:
            gh_err('PUBLISH_CHUNK_CRASH', traceback.format_exc())
            status['published']['v33-boot-chunks'] = False
    (small_dir / 'status.json').write_text(json.dumps(status, indent=2) + '\n')
    try:
        git_push_dir('v33-pack-result', small_dir, f'v33 pack result updated run {os.environ.get("GITHUB_RUN_ID")}')
    except Exception:
        gh_err('PUBLISH_UPDATE_CRASH', traceback.format_exc())

save_logs()
if not status['pack_ok']:
    gh_err('PACK_SCRIPT_FAILED', status.get('error', 'pack rc != 0'))
    sys.exit(1)
sys.exit(0)
