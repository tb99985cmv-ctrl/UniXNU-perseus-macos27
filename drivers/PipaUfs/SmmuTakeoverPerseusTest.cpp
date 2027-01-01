// SPDX-License-Identifier: BSD-2-Clause-Patent
// Regression fixture from perseus v28 COM5, 2027-01-01 12:37:25.
#include <array>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <utility>
#include <vector>
#include "SmmuTakeover.h"

int main()
{
  std::array<uint32_t, 0x100000 / 4> regs{};
  auto reset = [&] {
    regs.fill(0);
    regs[0x20 / 4] = 0x4c017e4c; // 76 stream-match groups, AArch64 stage 1
    regs[0x24 / 4] = 0x5000002d; // 64 global pages, 45 context banks
    regs[0x28 / 4] = 0x00005555; // 48-bit IAS/OAS/UBS, 4 KiB granule
    regs[(0x800 + 4 * 4) / 4] = 0x800f00e0;
    regs[(0xc00 + 4 * 4) / 4] = 0x00000002; // TRANSLATE, bank 2
    regs[(0x1000 + 4 * 2) / 4] = 0x00010000;
    regs[(0x1800 + 4 * 2) / 4] = 1;
    regs[(64 + 2) * 4096 / 4] = 0x000000e0; // stage 1 disabled
  };
  auto read = [&](unsigned at) { return regs.at(at / 4); };
  auto plan = [&] { return planUfsSmmu(0xe0, 0x8cb5e9000ULL, 0x22000, read); };

  reset();
  UfsSmmuPlan p = plan();
  assert(!p.error && p.firmware && p.slot == 4 && p.bank == 2);
  assert(p.smr == 0x800f00e0 && p.s2cr == 2 && p.pages == 64);
  std::vector<std::pair<unsigned, uint32_t>> writes;
  auto write = [&](unsigned at, uint32_t value) {
    writes.emplace_back(at, value);
    regs.at(at / 4) = value;
  };
  assert(!configureUfsSmmu(p, 0xe0, read, write) && writes.empty());

  // A masked group is required on perseus; adopting only ID 0xe0 would leave 0xe1-0xef unmatched.
  reset(); regs[(0x800 + 4 * 4) / 4] = 0x800000e0; assert(plan().error);
  reset(); regs[(0x800 + 4 * 5) / 4] = 0x800f00e0; regs[(0xc00 + 4 * 5) / 4] = 2; assert(plan().error);
  reset(); regs[(0xc00 + 4 * 4) / 4] = 0x00010002; assert(plan().error); // BYPASS is not the observed path
  reset(); regs[(64 + 2) * 4096 / 4] |= 1; assert(plan().error);
  reset(); regs[(0x1800 + 4 * 2) / 4] = 0; assert(plan().error);

  // Any register change between planning and configuration is refused without a write.
  reset(); p = plan(); regs[(0xc00 + 4 * 4) / 4] = 3; writes.clear();
  assert(configureUfsSmmu(p, 0xe0, read, write) && writes.empty());

  std::puts("PASS: perseus v28 masked firmware UFS SMMU mapping is reused without MMIO writes");
}
