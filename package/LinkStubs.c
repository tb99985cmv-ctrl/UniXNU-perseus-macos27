// SPDX-License-Identifier: BSD-2-Clause-Patent
// No-op definitions of the probe hooks the patched XNU references while pipa_defconfig leaves their component out.
// Each hook runs only on its boot argument, which board.toml does not pass; the kernel link needs the symbol anyway.

// offline-component-load-probes.patch, bsd_init: called on offline-legacy-register=1 (NativeLegacyDisplay). Weak: with
// CONFIG_XNU_NATIVE_LEGACY_DISPLAY the display archive's LegacyDisplayProbe.cpp defines the real probe.
void native_legacy_display_probe(void);
__attribute__((weak)) void native_legacy_display_probe(void)
{
}

// NativeHidInput registers its button callback with a board button driver (power, volume up/down). Weak: Buttons.c (in the
// display archive) defines the real one. The kernel is linked statically, where an undefined weak reference does not link.
void native_buttons_set_sink(void (*sink)(void *, unsigned), void *context);
__attribute__((weak)) void native_buttons_set_sink(void (*sink)(void *, unsigned), void *context)
{
  (void)sink;
  (void)context;
}

// NativeAdrenoPublish.cpp (CONFIG_XNU_NATIVE_ADRENO) hands the Metal plugin's exported pipeline caches to the board log, which
// UniXNU-tb128fu's BootLog.c writes into NativeUfs's export region. pipa has no UFS write path yet: -4 is BootLog.c's answer
// when there is no export region.
typedef unsigned int u32;
/* Stack allocation alignment shift (32 KiB = 1 << 15) for 4 KiB native kernels;
 * bound by XnuPrelink 24A446/26C5035r fixtures for AMFI _CEElementIterate stack check. */
const int unixnu_kernel_stack_shift = 15;

/* Optional macOS 27.3 exit-trace hook (macos-droidvm-k27-parity.patch). */
void native_exit_trace(int pid, const char *name, int status);
void native_exit_trace(int pid, const char *name, int status)
{
  (void)pid;
  (void)name;
  (void)status;
}

int boot_log_export_put(u32 generation, u32 total, u32 offset, const void *data, u32 size);
int boot_log_export_put(u32 generation, u32 total, u32 offset, const void *data, u32 size)
{
  (void)generation;
  (void)total;
  (void)offset;
  (void)data;
  (void)size;
  return -4;
}

// UniXNU main's ArmCpu (2026-12-18, 1e2da72) declares these weak_import, and the arm64e static link cannot leave an undefined weak
// reference (its authenticated pointer has no target). The sheng XNU patches that define them are not part of the pipa kernel:
// no platform idle hooks (XNU never calls them, so ArmCpu's idle path stays unused), the panel never reads as "off", the system
// never reads as sleeping and no GPU render is ever active. Weak, so a real definition replaces them.
__attribute__((weak)) void *arm64_platform_idle_enter_hook;
__attribute__((weak)) void *arm64_platform_idle_resume_hook;
__attribute__((weak)) volatile u32 native_legacy_panel_off;
__attribute__((weak)) volatile u32 sheng_system_sleeping;
// sheng_sched_has_active_gpu_render is defined in PipaPlatformSleep.cpp (strong, as ArmCpu's authenticated pointer needs).

/* Perseus adaptations: weak fallbacks for omitted pipa component hooks. */
_Bool sheng_sched_has_active_gpu_render(void) { return 0; }  // STRONG: ArmCpu auth_ptr requires non-weak binding
__attribute__((weak)) void sheng_pmgr_run(void) {}

/* Required when BOOT_PROGRESS=0 and display hooks are omitted (LinkStubs-only definitions). */
volatile unsigned int native_external_display_active = 0;
void boot_progress_poll(void) {}

/* Strong no-op stubs for optional Wi-Fi weak_imports when Ath12kWifi is not present (resolve LC_DYLD_CHAINED_FIXUPS imports=0) */
void nw_board_mac(unsigned char *a);
void nw_board_mac(unsigned char *a) { (void)a; }
int nw_wifi_bss_get(void);
int nw_wifi_bss_get(void) { return -19; }
int nw_wifi_connect(void);
int nw_wifi_connect(void) { return -19; }
int nw_wifi_disconnect(void);
int nw_wifi_disconnect(void) { return -19; }
int nw_wifi_power(void);
int nw_wifi_power(void) { return -19; }
int nw_wifi_scan(void);
int nw_wifi_scan(void) { return -19; }
int nw_wifi_scan_frequencies(void);
int nw_wifi_scan_frequencies(void) { return -19; }

/* QcomXnuUsbDebug (SDM845 USB CDC console) weak_import fallbacks: arm64e static link
 * cannot leave weak_import symbols with authenticated pointers ($auth_ptr$ia$) undefined.
 * Weak definitions return "unsupported"/failure and are replaced if a real driver is linked. */
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
__attribute__((weak)) bool nabu_spmi_init(void) { return false; }
__attribute__((weak)) bool nabu_spmi_enabled(void) { return false; }
__attribute__((weak)) int nabu_spmi_apid_for(uint8_t sid, uint16_t reg) { (void)sid; (void)reg; return -1; }
__attribute__((weak)) bool nabu_spmi_ext_readl(uint16_t apid, uint16_t reg, uint8_t *out) { (void)apid; (void)reg; (void)out; return false; }
__attribute__((weak)) bool nabu_spmi_ext_read(uint16_t apid, uint16_t reg, uint8_t *out, size_t len) { (void)apid; (void)reg; (void)out; (void)len; return false; }

__attribute__((weak)) volatile uint32_t native_adreno_a6xx_stats[24];
__attribute__((weak)) uint32_t native_adreno_get_gpu_freq(uint32_t *requested_khz, uint32_t *vote, uint32_t *ready) { (void)requested_khz; (void)vote; (void)ready; return 0; }
__attribute__((weak)) uint32_t native_adreno_gpu_profile_read(uint64_t *a, uint32_t b, uint32_t *c, uint32_t *d, uint32_t *e) { (void)a; (void)b; (void)c; (void)d; (void)e; return (uint32_t)-19; }
__attribute__((weak)) uint32_t native_adreno_gpu_profile_start(uint32_t ms) { (void)ms; return (uint32_t)-19; }
__attribute__((weak)) void native_adreno_gpu_profile_stop(void) {}
__attribute__((weak)) int native_adreno_set_hwcg(int enable) { (void)enable; return -19; }

__attribute__((weak)) volatile uint32_t native_legacy_direct[17];
__attribute__((weak)) volatile uint32_t native_legacy_surfaces[14];
__attribute__((weak)) volatile uint32_t native_legacy_transfer[8];
__attribute__((weak)) volatile uint32_t native_legacy_validation[6];

__attribute__((weak)) int native_ufs_log_read(uint64_t rel, uint32_t blocks, void *dst) { (void)rel; (void)blocks; (void)dst; return 0; }
__attribute__((weak)) int native_ufs_tel_open(uint64_t *first_lba, uint64_t *blocks, const char **why) { (void)first_lba; (void)blocks; if (why) *why = "unsupported"; return 0; }
__attribute__((weak)) int native_ufs_tel_read(uint64_t rel, uint32_t blocks, void *dst) { (void)rel; (void)blocks; (void)dst; return 0; }
__attribute__((weak)) int native_ufs_tel_sync(void) { return 0; }
__attribute__((weak)) int native_ufs_tel_write(uint64_t rel, uint32_t blocks, const void *src) { (void)rel; (void)blocks; (void)src; return 0; }
