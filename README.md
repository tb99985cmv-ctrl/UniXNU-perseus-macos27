# UniXNU-perseus-macos27

Xiaomi Mi MIX 3 (`perseus`, Snapdragon 845 / SDM845, ARMv8.2 without hardware PAC)
native **macOS 27.3 (`26C5035r`, XNU `12377.121.6`)** arm64e Software PAC bring-up.

## Goal
Boot native macOS 27.3 arm64e on perseus to the macOS desktop. iOS material is used
only as a driver / device-tree / storage reference, never as the target OS.

## Reused upstream implementations (no self-invented PAC)
- Official `UniXNU` `main` `profiles/os/macos-27.3-26C5035r` and `arm64e` arch patches.
- `7HE-W0R1D/UniXNU-pipa-macos27` Software PAC runtime (`PipaSwPac*`, Tier 2 SLEH + Tier 3 binary patcher)
  and 22 XNU 12377 SW-PAC patches (proven on SM8250, no hardware PAC).
- `Lyon-heng/UniXNU-pipa-macos27` `drivers/PipaUfs` NativeUfs source, matched to `sdm845-ufshc`.
- `UniXNU/UniXNU-sdm845-common` `sheng-platform-power.patch` (disabled PMGR via config for v1 link)
  and `sheng-platfrom` SDM845 patch compatibility with OS series.

## Patches (verified offline on pristine Apple xnu-12377.121.6)
Total **202 patches**, `patches.plan` resolves 202 unique paths, **202/202 apply cleanly**:
1. `arch:patches/xnu/series` (110)
2. `soc:patches/xnu-12377/series` (2: `sheng-platform-power`, `native-smp-secondary`)
3. `os:patches/xnu/series` (67)
4. `device:patches/xnu/series` (0)
5. `device:patches/xnu-12377/series` (23: pipa 01–19, 21–23 + `24-swpac-early-init.patch`)

`24-swpac-early-init.patch` runs `perseus_swpac_boot_init()` (SW-PAC probe + patcher init +
source-storage probe) in `bsd_init` right after the optional PMGR block, before IOKit time and VFS.

## Cloud build
`.github/workflows/macos-build.yml` (`workflow_dispatch`, `runs-on: macos-26`, Xcode 26.6)
runs `defconfig` → `fetch` → `ipsw fetch` → `tree` → `build kernel` → optional Tier 1
`rewrite-arm64e-pac.py --allow-arm64` and uploads `kernel.macho` plus complete logs.

Local FAT repack uses proven perseus FAT (`boot_v349_ufsnative.img`) and replaces
`EFI/UNIXNU/PAYLOADS/kernel.macho` for `fastboot boot` (RAM-only, no partition write).
