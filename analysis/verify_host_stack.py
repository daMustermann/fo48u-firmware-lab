#!/usr/bin/env python3
"""Verify the host update-stack findings against hash-pinned vendor files.

Offline only. No vendor file is loaded or executed by the operating system, no
device API is called and nothing is written. The reviewer supplies a directory that
holds the unmodified files extracted from the official FO48U F06 updater
self-extracting package (7-Zip extraction of `AORUS_FO48U_F06.exe`); the vendor
binaries themselves are never committed to this repository.

Each check pins a file by SHA-256 first, then compares exact bytes at a fixed
RVA (file-relative address inside the PE image) or exact text. A different
build is refused rather than re-verified. See analysis/host-update-stack.md.

Usage:
    python -B analysis/verify_host_stack.py <directory-with-FWUPD-files>

The directory must contain `RtHIDlib.dll`, `RTKCmd_x64.dll`, `RFlash.dll`,
`UpdFW_RTK.exe` and `upd.xml`.
"""
import argparse
import hashlib
import struct
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Pinned vendor inputs (SHA-256). Any other build is refused.
# ---------------------------------------------------------------------------
PINNED = {
    'RtHIDlib.dll': 'c17dead83dd78334419f9a81e700a67a2fc1d74e0d705f3b99fec1f1febb6c03',
    'RTKCmd_x64.dll': '9b1cfcdf5ba0421cf695767c8c8816f75edf102931683fc6d1f7b69ebf38a968',
    'RFlash.dll': '372dbffe2d369b86fecaa21d711d9bf1e1e09b0e4387619a38528a9a4ad53a2f',
    'UpdFW_RTK.exe': 'b6db6b59d855d43469b4f86bc9db5e46e9577fa575725b99c071c09fd22e0679',
    'upd.xml': 'd88b8ed70bc5a5069910cad15d39de8ae1a9f424665b91372a521ff0f6311686',
}


# ---------------------------------------------------------------------------
# Minimal PE reader (standard library only)
# ---------------------------------------------------------------------------
class PE:
    def __init__(self, raw: bytes):
        self.raw = raw
        if raw[:2] != b'MZ':
            raise ValueError('not an MZ image')
        pe = struct.unpack_from('<I', raw, 0x3C)[0]
        if raw[pe:pe + 4] != b'PE\0\0':
            raise ValueError('not a PE image')
        machine, nsec, _, _, _, optsize, _ = struct.unpack_from('<HHIIIHH', raw, pe + 4)
        opt = pe + 24
        magic = struct.unpack_from('<H', raw, opt)[0]
        self.pe32plus = magic == 0x20B
        if magic not in (0x10B, 0x20B):
            raise ValueError('unknown optional-header magic')
        self.machine = machine
        self.image_base = struct.unpack_from('<Q' if self.pe32plus else '<I', raw, opt + 24)[0]
        dd = opt + (112 if self.pe32plus else 96)
        self.data_dirs = [struct.unpack_from('<II', raw, dd + 8 * i) for i in range(16)]
        self.sections = []
        sec = opt + optsize
        for i in range(nsec):
            name, vsize, va, rsize, rptr = struct.unpack_from('<8sIIII', raw, sec + 40 * i)
            self.sections.append((name.rstrip(b'\0').decode('latin1'), va, vsize, rptr, rsize))
        self._imports = None

    def offset(self, rva: int) -> int:
        for _, va, vsize, rptr, rsize in self.sections:
            if va <= rva < va + max(vsize, rsize):
                return rptr + (rva - va)
        if rva < min(s[1] for s in self.sections):
            return rva
        raise ValueError(f'RVA {rva:#x} is not mapped')

    def at(self, rva: int, n: int) -> bytes:
        off = self.offset(rva)
        return self.raw[off:off + n]

    def imports(self) -> dict[int, str]:
        """Map import-address-table slots (VA) to `DLL!Name`."""
        if self._imports is not None:
            return self._imports
        out = {}
        if self.data_dirs[1][0]:
            desc = self.offset(self.data_dirs[1][0])
            ptr_size = 8 if self.pe32plus else 4
            fmt = '<Q' if self.pe32plus else '<I'
            ord_flag = 1 << (ptr_size * 8 - 1)
            while True:
                oft, _, _, name_rva, ft = struct.unpack_from('<IIIII', self.raw, desc)
                if not (oft or name_rva or ft):
                    break
                thunk = self.offset(oft or ft)
                slot = self.image_base + ft
                i = 0
                while True:
                    (val,) = struct.unpack_from(fmt, self.raw, thunk + i * ptr_size)
                    if not val:
                        break
                    if not val & ord_flag:
                        hint = self.offset(val)
                        end = self.raw.index(b'\0', hint + 2)
                        dll = self._cstr(self.offset(name_rva))
                        out[slot + i * ptr_size] = f'{dll}!{self.raw[hint + 2:end].decode("latin1")}'
                    i += 1
                desc += 20
        self._imports = out
        return out

    def _cstr(self, off: int) -> str:
        return self.raw[off:self.raw.index(b'\0', off)].decode('latin1')


def jump_thunk_target(pe: PE, rva: int) -> int:
    """VA referenced by a `FF 25 disp32` (jmp [rip+disp32]) thunk."""
    b = pe.at(rva, 6)
    assert b[:2] == b'\xFF\x25', b.hex()
    return pe.image_base + rva + 6 + struct.unpack('<i', b[2:6])[0]


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------
def check(name):
    def deco(fn):
        CHECKS.append((name, fn))
        return fn
    return deco


CHECKS = []


@check('RtHIDlib: I2C-write report header starts with the word 0xC640')
def _(f):
    assert f.hid.at(0x82BD, 8) == bytes.fromhex('c744242040c60000')


@check('RtHIDlib: speed byte is combined with 0x80')
def _(f):
    assert f.hid.at(0x82D3, 4) == bytes.fromhex('4080cf80')


@check('RtHIDlib: I2C-read report header starts with the word 0xD640')
def _(f):
    assert f.hid.at(0x7E7F, 7) == bytes.fromhex('66c744242040d6')


@check('RtHIDlib: flash-read report header 0xD8C0, flash-write header 0xC840')
def _(f):
    assert f.hid.at(0x840C, 7) == bytes.fromhex('66c7442420c0d8')
    assert f.hid.at(0x89C5, 7) == bytes.fromhex('66c744244840c8')


@check('RtHIDlib: reports leave through HidD_SetOutputReport and answers come from HidD_GetInputReport')
def _(f):
    imports = f.hid.imports()
    assert imports[jump_thunk_target(f.hid, 0x9417)] == 'HID.DLL!HidD_SetOutputReport'
    assert imports[jump_thunk_target(f.hid, 0x9411)] == 'HID.DLL!HidD_GetInputReport'


@check('RFlash: erased-bank test compares the device CRC with 0xDE')
def _(f):
    assert f.rf.at(0x13A1, 8) == bytes.fromhex('817c2420de000000')


@check('RFlash: 64 KiB erase strobe writes 0xB8, 0xD8, 0xB9 to the command pair 0x60/0x61')
def _(f):
    assert f.rf.at(0x134E, 27) == bytes.fromhex(
        'b2b8b160e849200000'   # 0x60 <- 0xB8
        'b2d8b161e840200000'   # 0x61 <- 0xD8
        'b2b9b160e837200000')  # 0x60 <- 0xB9


@check('RFlash: mode-2 entry writes F4=9F/F5=10 then F5=(F5&F8)|1 and E3=(E3&FB)|4')
def _(f):
    assert f.rf.at(0x1CB8, 9) == bytes.fromhex('b29fb1f4e8df160000')   # F4 <- 0x9F
    assert f.rf.at(0x1CC1, 9) == bytes.fromhex('b210b1f5e8d6160000')   # F5 <- 0x10
    assert f.rf.at(0x1CE4, 8) == bytes.fromhex('25f800000083c801')
    assert f.rf.at(0x1D16, 8) == bytes.fromhex('25fb00000083c804')


@check('RFlash: parameter table, mode 0 (0x56=47 5A=36 5B=22 5C=26 5F=01) and mode 2 (0x56=80 5A=40 5B=2E 5C=31 5F=02)')
def _(f):
    for rva, hx in ((0x20C9, 'c644242326'), (0x20CE, 'c644242222'), (0x20D3, 'c644242136'),
                    (0x20D8, 'c644242047'), (0x20DD, 'c644242401'),
                    (0x2102, 'c644242331'), (0x2107, 'c64424222e'), (0x210C, 'c644242140'),
                    (0x2111, 'c644242080'), (0x2116, 'c644242402')):
        assert f.rf.at(rva, 5) == bytes.fromhex(hx), (hex(rva), hx)


@check('RFlash: fnNewFlashBIOS stores start bank 0x20 (two mode branches)')
def _(f):
    assert f.rf.at(0x38D3, 10) == bytes.fromhex('c7052787040020000000')
    assert f.rf.at(0x38E4, 10) == bytes.fromhex('c7051687040020000000')


@check('RFlash: final register pair written by the update is F4=EE, F5=02')
def _(f):
    assert f.rf.at(0x3A86, 4) == bytes.fromhex('b202b1ee')


@check('RFlash: page data is offered to register 0x70')
def _(f):
    assert f.rf.at(0x2B6A, 5) == bytes.fromhex('c644043070')
    assert f.rf.at(0x2B97, 5) == bytes.fromhex('c644043070')


@check('RFlash: register interface is I2C slave 0x94; default start-bank static is 0x10')
def _(f):
    assert f.rf.at(0x4C000, 1) == b'\x94'
    assert f.rf.at(0x4C004, 4) == b'\x10\x00\x00\x00'


@check('UpdFW_RTK: the worker calls fnNewFlashBIOS with 0x0BDA and 0x1100')
def _(f):
    assert f.exe.at(0x25AB, 5) == bytes.fromhex('20da0b0000')      # ldc.i4 0x0BDA
    assert f.exe.at(0x25B0, 6) == bytes.fromhex('200011000016')    # ldc.i4 0x1100; ldc.i4.0


@check('upd.xml: FO48U update profile selects type 2')
def _(f):
    text = f.xml.decode('utf-8-sig')
    for needle in ('<model>FO48U</model>', '<type>2</type>', '<fw>F06.bin</fw>'):
        assert needle in text, needle


@check('derived: CRC-8 (poly 0x07) of an erased 64 KiB bank is 0xDE, the value the host requires')
def _(_f):
    table = []
    for v in range(256):
        for _ in range(8):
            v = ((v << 1) ^ 0x07) & 0xFF if v & 0x80 else (v << 1) & 0xFF
        table.append(v)
    crc = 0
    for b in bytes([0xFF]) * 65536:
        crc = table[crc ^ b]
    assert crc == 0xDE
    # 31 banks of 64 KiB placed at bank 0x20 (0x20..0x3E inclusive) occupy
    # device bytes 0x200000..0x3EFFFF; bank 0x3F is not addressed by the flow
    first = 0x20 * 0x10000
    last = (0x20 + 31 - 1) * 0x10000 + 0xFFFF
    assert (first, last) == (0x200000, 0x3EFFFF)
    assert last - first + 1 == 31 * 0x10000
    # the shipped image is 2,031,616 bytes = 31 whole banks, as the flow requires
    assert 2_031_616 // 0x10000 == 31 and 2_031_616 % 0x10000 == 0


class Files:
    pass


def load(vendor_dir: Path) -> Files:
    f = Files()
    for name, digest in PINNED.items():
        path = vendor_dir / name
        if not path.is_file():
            raise FileNotFoundError(f'{path} not found; supply the directory holding the extracted FWUPD files')
        raw = path.read_bytes()
        actual = hashlib.sha256(raw).hexdigest()
        if actual != digest:
            raise ValueError(f'{name} has SHA-256 {actual}; refusing a different build')
        print(f'PASS: {name} matches the pinned SHA-256')
    f.hid = PE((vendor_dir / 'RtHIDlib.dll').read_bytes())
    f.rf = PE((vendor_dir / 'RFlash.dll').read_bytes())
    f.exe = PE((vendor_dir / 'UpdFW_RTK.exe').read_bytes())
    f.xml = (vendor_dir / 'upd.xml').read_bytes()
    return f


def verify(vendor_dir: Path) -> int:
    files = load(vendor_dir)
    passed = 0
    for name, fn in CHECKS:
        fn(files)
        passed += 1
        print(f'PASS: {name}')
    print(f'PASS: {passed} host update-stack checks')
    return passed


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('vendor_dir', type=Path)
    args = parser.parse_args()
    try:
        verify(args.vendor_dir)
    except Exception as exc:                                  # fail closed
        print(f'FAIL: {type(exc).__name__}: {exc}')
        sys.exit(1)
