#!/usr/bin/env python3
"""Execute stock F08 routines in an offline 8051 emulator and check the results.

Read-only: loads the hash-verified stock image through build_custom.load_source(),
runs the unmodified instructions in emu8051.Emu and compares the outcome with what
the bytes establish. Nothing is written, no patch is applied and no hardware is
modelled. This is NOT a monitor simulation; see the limits printed at the end.

Usage (from the repository root):
    python -B analysis/verify_emulation.py
"""
from __future__ import annotations

import sys

from build_custom import file_offset, load_source
from emu8051 import Emu, Trap

# Original bytes at the entry points used below; a mismatch stops the check.
ANCHORS = (
    ('thunk 0:2DB2', 0, 0x2DB2, '90539d020c54'),
    ('return builder 0:0C54', 0, 0x0C54, 'e552541f2323c0e07450c0e0c082c08302'),
    ('bank entry 0:5030', 0, 0x5030, '780c804a'),
    ('switch 0:507E', 0, 0x507E, 'c890fffff552120dd0f0e8'),
    ('dispatcher 9:97DB', 9, 0x97DB, '90c693ebf0efb41e00400302a49c'),
    ('table entry 23', 9, 0x9835, '02a14c'),
    ('table entry 24', 9, 0x9838, '02a1c0'),
    ('minutes compare 13:CA80', 13, 0xCA80, '943c'),
    ('hour increment 13:CA84', 13, 0xCA84, '90d13ee004'),
    ('APCS compare 13:CAA8', 13, 0xCAA8, '9404'),
    ('AOCS divisor 13:CAD3', 13, 0xCAD3, '7c057ddc'),
    ('APCS handler 12:68A9', 12, 0x68A9, '90cfdee064027023'),
    ('AOCS handler 12:68B9', 12, 0x68B9, '90cfdee0b4021490'),
)

CHECKS = []


def check(name):
    def deco(fn):
        CHECKS.append((name, fn))
        return fn
    return deco


def expect(data, bank, addr, wanted, what):
    got = bytes(data[file_offset(bank, addr):file_offset(bank, addr) + len(bytes.fromhex(wanted))]).hex()
    if got != wanted:
        raise AssertionError(f'{what}: bytes at {bank}:{addr:04X} are {got}, expected {wanted}')


@check('the firmware\'s cross-bank call enters bank 12 and returns to the caller\'s bank')
def cross_bank(data):
    """0:2DB2 is `MOV DPTR,#539D; LJMP 0C54`. 0:0C54 pushes a synthetic return address
    for the caller's bank (internal RAM 0x52, shifted left twice, below 0x50) and the
    target; 0:5030/0:507E move the target bank through R0 into the latch and the
    selector at XDATA FFFF."""
    for start in (5, 18):
        m = Emu(data)
        entered = []
        m.trace = lambda e: entered.append(e.n) if (e.bank == 12 and e.pc == 0x539D and not entered) else None
        m.call(start, 0x2DB2)
        assert entered and len(entered) == 1 and m.seen_banks == {0, 12}, (start, entered, m.seen_banks)
        assert m.bank == start and m.i[0x52] == start, (start, m.bank, m.i[0x52])
        print(f'PASS: cross-bank call from bank {start}: 12:539D entered at step {entered[0]}, '
              f'bank and latch restored to {start}')


@check('12:68A9 and 12:68B9 set the matching D12D bit only when XDATA CFDE == 2')
def command_handlers(data):
    """`12:68A9` reads CFDE (`MOV DPTR,#CFDE; MOVX A,@DPTR; XRL A,#02; JNZ`); the
    accepted path writes D12D. CFDE 00 01 02 03 FF are tried for both handlers."""
    for handler, bit, name in ((0x68A9, 0x01, 'APCS 12:68A9'), (0x68B9, 0x02, 'AOCS 12:68B9')):
        for cfde in (0, 1, 2, 3, 0xFF):
            m = Emu(data)
            m.x[0xCFDE] = cfde
            m.x[0xD12D] = 0
            try:
                m.call(12, handler, limit=3000)
            except Trap:
                pass   # the accepted path continues into notification code; D12D is already written
            assert m.x[0xD12D] == (bit if cfde == 2 else 0), (name, cfde, m.x[0xD12D])
        print(f'PASS: {name}: D12D bit set for CFDE = 02 only (CFDE 00 01 02 03 FF)')


@check('service-menu items 23 and 24 change only XDATA 0BAD / 0BAE, never D12D')
def service_menu(data):
    """9:97DB stores R3 at C693 and jumps through the table at 9:97F0 by R7; entry 23
    (`9:9835`) is `LJMP A14C`, entry 24 (`9:9838`) is `LJMP A1C0`."""
    for item, addr in ((23, 0x0BAD), (24, 0x0BAE)):
        m = Emu(data)
        m.x[0xD12D], m.x[0x0BAD], m.x[0x0BAE] = 0, 0x11, 0x22
        written = []
        original = m.xw

        def logged(a, v, _o=original, _w=written):
            if a != 0xFFFF:
                _w.append(a)
            _o(a, v)
        m.xw = logged
        try:
            m.call(9, 0x97DB, r7=item, r3=0, limit=3000)
        except Trap:
            pass
        # C693 is written by the dispatcher entry itself.
        touched = sorted(a for a in set(written) if a >= 0x0100 and a != 0xC693)
        low = sorted(a for a in set(written) if a < 0x0100)
        assert touched == [addr] and m.x[addr] != (0x11 if item == 23 else 0x22) and m.x[0xD12D] == 0, (item, touched)
        print(f'PASS: service item {item}: XDATA {addr:04X} changed, D12D unchanged '
              f'(also written through @Ri with P2 = 0: {["%04X" % a for a in low]})')


@check('13:CA7B adds an hour at 60 minutes and requests a clean when elapsed hours reach 4')
def scheduler(data):
    """At 13:CA7B..13:CA96, minutes (XDATA D13F) reaching 0x3C add one to the hour
    counter (D13E, carry into D13D) and clear the minutes. At 13:CAA6..13:CAA8 the
    hours since the reference (D12E:D12F) are compared with 4 before D12D bit 0 is
    set at 13:CAB9."""
    def run(minutes, now_lo, ref_lo):
        m = Emu(data)
        m.x[0xD13F], m.x[0xD13D], m.x[0xD13E] = minutes, 0, now_lo
        m.x[0xD12E], m.x[0xD12F], m.x[0xD12D] = 0, ref_lo, 0
        m.hooks[(99, 0x2B9C)] = lambda e: None      # notification in another bank: outside this check
        try:
            m.call(13, 0xCA7B, limit=3000)
        except Trap:
            pass                                     # later code waits for hardware
        return m
    m = run(59, 10, 6)                               # 59 minutes, four hours elapsed: nothing may change
    assert m.x[0xD13E] == 10 and m.x[0xD12D] == 0, (m.x[0xD13E], m.x[0xD12D])
    print('PASS: 59 minutes: no hour added, no request')
    bits = [run(60, elapsed, 0).x[0xD12D] & 1 for elapsed in range(9)]
    assert bits == [0, 0, 0, 1, 1, 1, 1, 1, 1], bits
    print('PASS: 60 minutes: request bit for 0..8 elapsed hours before the rollover = '
          '0 0 0 1 1 1 1 1 1 (the rollover adds the fourth hour)')


def main() -> int:
    data = bytes(load_source())
    for what, bank, addr, wanted in ANCHORS:
        expect(data, bank, addr, wanted, what)
    print(f'PASS: {len(ANCHORS)} original byte ranges at the executed entry points')
    failed = 0
    for name, fn in CHECKS:
        try:
            fn(data)
        except Exception as exc:                                      # fail closed
            failed += 1
            print(f'FAIL: {name}: {type(exc).__name__}: {exc}')
    print('LIMIT: standard instructions only, no hardware; routines that wait for a peripheral '
          'run to the step limit; execution shows what the stock code does with the given '
          'memory contents, not what a monitor does')
    print('PASS: stock routines executed in the offline emulator' if not failed
          else f'FAIL: {failed} of {len(CHECKS)} emulation checks')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
