#!/usr/bin/env python3
"""Apply proven SDM845/Perseus local kernel fixes onto a CI-built kernel.macho.

Uses LC_SYMTAB symbol anchors + exact expected original bytes (never fixed absolute VAs),
plus ARM64 branch re-encoding for relocated call targets, and re-seals corecrypto FIPS HMAC.
On CI run 53065084648 (v9) input, reproduces v21 kernel.macho byte-for-byte (sha256 f92b104c...).
"""
import argparse
import hashlib
import hmac
import struct
from pathlib import Path

SM = '__ZL16smmuBypassStreamtR11OSSharedPtrI11IOMemoryMapEPjyy'


def b_insn(src_va: int, dst_va: int, link: bool = False) -> bytes:
    delta = dst_va - src_va
    assert delta % 4 == 0, (hex(src_va), hex(dst_va))
    imm = delta >> 2
    assert -(1 << 25) <= imm < (1 << 25), (hex(src_va), hex(dst_va), 'branch out of range')
    word = (0x94000000 if link else 0x14000000) | (imm & 0x03FFFFFF)
    return struct.pack('<I', word)


CANONICAL_UDOT_OLD_HEX = [
    '6358204e24e4004f05e4006f06e4006f8694836e4258204e03e4006f8394826e6228a06e2158204e03e4006f8394816e0058204e8594806ea028a06e6068a06ec268a06e0084e24e00b8f15e0800669e09408052280108cb',
    '6358204e24e4004f05e4006f06e4006f8694836e4258204e03e4006f8394826e6228a06e2158204e03e4006f8394816e0058204e8594806ea028a06e6068a06ec268a06e0084e24e00b8f15e0800669e09408052200108cb',
    '01e4006f0258200e23e4000f6194822e',
]

UDOT_NEW_HEX = [
    '0058204e2158204e4258204e6358204e00bc214e42bc234e00bc224e0028206e0028606e0028a06e00b8f15e0800669e09408052280108cb1f2003d51f2003d51f2003d51f2003d51f2003d51f2003d51f2003d51f2003d5',
    '0058204e2158204e4258204e6358204e00bc214e42bc234e00bc224e0028206e0028606e0028a06e00b8f15e0800669e09408052200108cb1f2003d51f2003d51f2003d51f2003d51f2003d51f2003d51f2003d51f2003d5',
    '01e4006f0258200e41b8310e1f2003d5',
]
CAVE_TEMPLATE_HEX = 'f40300aa882640b909791c53290500112a0080524921c91a0b1d00128c2240b98c1d00120d1080529f010d6b8c318d1a06008052df000c6b82040054cd741e538e020d8bcd0148b9cd03f836ae791053efff8f52ee012e0aaf011852ce010f0adf3d0072e1020054ce741e538f020e8bee014cb9cf1d00124f020034ff010b6b0202005430010f0b10ce74d39102108b300240b970010037e60300b9ef0700b9e90b00b9ed0f00b9ee1300b930008052f0570039f0530039ff0f00f913981a14c6040011dcffff1785971a14'

class Kernel:
    def __init__(self, path: Path):
        self.path = path
        self.data = bytearray(path.read_bytes())
        assert struct.unpack_from('<I', self.data, 0)[0] == 0xfeedfacf
        self.segs = []
        self.k_hoff = None
        off = 32
        ncmds = struct.unpack_from('<I', self.data, 16)[0]
        for _ in range(ncmds):
            cmd, cs = struct.unpack_from('<II', self.data, off)
            if cmd == 0x19:
                vm, vsz, fo, fsz = struct.unpack_from('<QQQQ', self.data, off + 24)
                self.segs.append((vm, vm + vsz, fo, fsz))
            elif cmd == 0x80000035:  # LC_FILESET_ENTRY
                _, hdr, nameoff = struct.unpack_from('<2QI', self.data, off + 8)
                name = bytes(self.data[off + nameoff:off + cs]).split(b'\0')[0].decode()
                if name == 'com.apple.kernel':
                    self.k_hoff = hdr
            off += cs
        assert self.k_hoff is not None
        self.syms = {}
        o2 = self.k_hoff + 32
        for _ in range(struct.unpack_from('<I', self.data, self.k_hoff + 16)[0]):
            cmd, cs = struct.unpack_from('<II', self.data, o2)
            if cmd == 2:
                symoff, nsyms, stroff, _ = struct.unpack_from('<IIII', self.data, o2 + 8)
                for i in range(nsyms):
                    n_strx, n_type, n_sect, n_desc, n_value = struct.unpack_from('<IBBHQ', self.data, symoff + i * 16)
                    if n_value and n_strx and (n_type & 0x7F) in (0xE, 0xF):
                        end = self.data.find(b'\x00', stroff + n_strx, stroff + n_strx + 512)
                        nm = bytes(self.data[stroff + n_strx:end]).decode('utf-8', 'replace')
                        self.syms.setdefault(nm, []).append(n_value)
            o2 += cs

    def va2off(self, va):
        for s0, s1, fo, fsz in self.segs:
            if s0 <= va < s1:
                return fo + (va - s0)
        raise KeyError(hex(va))

    def word_at(self, va):
        return self.data[self.va2off(va):self.va2off(va) + 4]

    def put_word(self, va, wb):
        assert len(wb) == 4
        self.data[self.va2off(va):self.va2off(va) + 4] = wb

    def find_sym(self, name, checks=None):
        """checks: list of (rel_off, expected_hex_bytes) used to disambiguate duplicate names."""
        cands = self.syms.get(name, [])
        good = []
        for v in cands:
            ok = True
            for rel, exp in (checks or []):
                if self.word_at(v + rel).hex() != exp:
                    ok = False
                    break
            if ok:
                good.append(v)
        assert len(good) == 1, f'{name}: expected 1 matching symbol, got {[hex(x) for x in good]}'
        return good[0]

    def patch_word_checked(self, sym_name, rel, old_hex, new_hex):
        v = self.find_sym(sym_name, [(rel, old_hex)])
        self.put_word(v + rel, bytes.fromhex(new_hex))
        print(f'patched {sym_name}+{hex(rel)}: {old_hex} -> {new_hex}')

    def apply_udot_fixes(self, reference_udot_blocks):
        for idx, (old_seq, new_seq) in enumerate(reference_udot_blocks):
            cnt = self.data.count(old_seq)
            assert cnt == 1, f'udot block {idx}: expected 1 match of old SIMD sequence, found {cnt}'
            pos = self.data.find(old_seq)
            self.data[pos:pos + len(old_seq)] = new_seq
            print(f'patched udot block {idx} at fileoff {hex(pos)}')

    def apply_smmu_hook(self, cave_template):
        smmu = self.find_sym(SM, [(0xF0, 'f40300aa')])
        vecs = self.find_sym('_ExceptionVectorsBase')
        # Find an all-NOP run starting inside [_ExceptionVectorsBase+0x500, +0x800), size >= 0xD0
        cave_va = None
        for cand_off in range(0x500, 0x800, 4):
            cand_va = vecs + cand_off
            if all(self.word_at(cand_va + i * 4) == b'\x1f\x20\x03\xd5' for i in range(0xD0 // 4)):
                cave_va = cand_va
                break
        assert cave_va is not None, 'no suitable NOP cave near _ExceptionVectorsBase'
        assert self.word_at(smmu + 0x320) is not None and self.word_at(smmu + 0xF4) is not None
        cave = bytearray(cave_template)
        cave[0xBC:0xC0] = b_insn(cave_va + 0xBC, smmu + 0x320)
        cave[0xC8:0xCC] = b_insn(cave_va + 0xC8, smmu + 0xF4)
        for i in range(0, 0xCC, 4):
            self.put_word(cave_va + i, bytes(cave[i:i + 4]))
        self.put_word(smmu + 0xF0, b_insn(smmu + 0xF0, cave_va))
        print(f'patched smmuBypassStream+0xf0 -> cave {hex(cave_va)} (vecs+{hex(cave_va - vecs)})')

    def seal_fips(self):
        data = self.data
        ncmds = struct.unpack_from('<I', data, 16)[0]
        off = 32
        changed = 0
        for _ in range(ncmds):
            cmd, clen = struct.unpack_from('<II', data, off)
            if cmd == 0x80000035:
                _, hdr, nameoff = struct.unpack_from('<2QI', data, off + 8)
                name = bytes(data[off + nameoff:off + clen]).split(b'\0')[0].decode()
                m_ncmds = struct.unpack_from('<I', data, hdr + 16)[0]
                moff = hdr + 32
                text_sec = None
                hmac_off = None
                for _ in range(m_ncmds):
                    mcmd, mlen = struct.unpack_from('<II', data, moff)
                    if mcmd == 0x19:
                        nsects = struct.unpack_from('<I', data, moff + 64)[0]
                        for i in range(nsects):
                            so = moff + 72 + i * 80
                            sn = bytes(data[so:so + 16]).rstrip(b'\0')
                            sgn = bytes(data[so + 16:so + 32]).rstrip(b'\0')
                            sz = struct.unpack_from('<Q', data, so + 40)[0]
                            foff = struct.unpack_from('<I', data, so + 48)[0]
                            if sn == b'__text' and sgn in (b'__TEXT', b'__TEXT_EXEC') and text_sec is None:
                                text_sec = (foff, sz)
                            elif sn == b'__fips_hmacs' and sz == 32:
                                hmac_off = foff
                    moff += mlen
                if text_sec is not None and hmac_off is not None and name != 'com.apple.kernel':
                    new_mac = hmac.digest(b'\0', bytes(data[text_sec[0]:text_sec[0] + text_sec[1]]), 'sha256')
                    if bytes(data[hmac_off:hmac_off + 32]) != new_mac:
                        data[hmac_off:hmac_off + 32] = new_mac
                        changed += 1
                        print(f're-sealed FIPS HMAC for {name} at {hex(hmac_off)}')
            off += clen
        return changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('input', type=Path)
    ap.add_argument('output', type=Path)
    args = ap.parse_args()

    k = Kernel(args.input)

    # 1) Fixed position-independent word patches (console/kprintf/tee log-to-USB + dbgtrap ADD)
    k.patch_word_checked('_console_write', 0x28, '08010034', '08000014')
    k.patch_word_checked('_kprintf', 0x38, 'e9050037', '1f2003d5')
    k.patch_word_checked('_kprintf', 0x44, '89050037', '1f2003d5')
    k.patch_word_checked('_qcom_usb_tee', 0x30, '00030054', '1f2003d5')
    k.patch_word_checked('_qcom_usb_tee', 0x3C, '903e45f9', 'fd7b42a9')
    k.patch_word_checked('_qcom_usb_tee', 0x40, '900300b4', 'f44f41a9')
    k.patch_word_checked('_qcom_usb_tee', 0x44, 'f00700f9', 'ffc30091')
    k.patch_word_checked('_qcom_usb_tee', 0x48, '700400f0', 'c0035fd6')
    k.patch_word_checked('_handle_debugger_trap', 0x46C, '10023391', '10223691')

    # BL to _qcom_usb_debug_panic_drain (re-encoded for target location)
    dbg = k.find_sym('_handle_debugger_trap')
    # verify old word at dbg+0x4f0 is a BL (opcode bits 31:26 == 0b100101)
    w_old = struct.unpack('<I', k.word_at(dbg + 0x4F0))[0]
    assert (w_old & 0xFC000000) == 0x94000000, hex(w_old)
    drain_va = k.find_sym('_qcom_usb_debug_panic_drain')
    k.put_word(dbg + 0x4F0, b_insn(dbg + 0x4F0, drain_va, link=True))
    print('patched _handle_debugger_trap+0x4f0 BL -> _qcom_usb_debug_panic_drain')

    # 2) UDOT -> cnt/addp sequences (position-independent SIMD patterns)
    k.apply_udot_fixes(list(zip([bytes.fromhex(h) for h in CANONICAL_UDOT_OLD_HEX],
                                [bytes.fromhex(h) for h in UDOT_NEW_HEX])))

    # 3) SMMU bypass stream hook into verified NOP cave near _ExceptionVectorsBase
    k.apply_smmu_hook(bytes.fromhex(CAVE_TEMPLATE_HEX))

    # 4) FIPS HMAC seal
    n_sealed = k.seal_fips()
    print('FIPS members re-sealed:', n_sealed)

    args.output.write_bytes(bytes(k.data))
    print('output size:', len(k.data), 'sha256:', hashlib.sha256(k.data).hexdigest())


if __name__ == '__main__':
    main()
