#!/usr/bin/env python3
"""Small 8051 emulator for executing routines of the stock FO48U F08 image offline.

Instruction core derived from `tools/emu.py` of the MO27Q28G Static Control
project (https://github.com/jotafauzanh/mo27q28g_cfw06_static_control_enabler),
used under the MIT license; its notice is reproduced below as the license
requires. Changes made here for the F08 image:

* the shared-code boundary is 0x536C, the first offset at which any code bank
  differs from bank 0 (code below it is fetched from bank 0, code above it from
  the selected bank);
* the bank latch is internal RAM 0x52, where the firmware's own bank-switch
  routine keeps the current bank;
* exchange instructions (XCH 0xC5..0xCF, XCHD 0xD6/0xD7) and CJNE @Ri are
  implemented: the bank switch at `0:507E` starts with `XCH A,R0`, so no
  cross-bank call can run without them;
* flag handling of MUL, DIV and SUBB follows the standard 8051 definitions.

This executes the standard instruction set only. No hardware is modelled: there
are no timers, interrupts or peripherals, and XDATA reads of unmapped addresses
return zero. A routine that waits for hardware must be replaced with a hook or
it runs until the step limit stops it. Results describe the stock instructions,
not the behaviour of a powered monitor.

--------------------------------------------------------------------------------
MIT License

Copyright (c) 2026 jotafauzanh

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
--------------------------------------------------------------------------------
"""
from __future__ import annotations


class Trap(Exception):
    """Raised on an unsupported opcode, a step limit or a stack problem."""


class Emu:
    COMMON_END = 0x536C

    def __init__(self, image: bytes, common_end: int | None = None, trace=None):
        if len(image) < 20 * 0x10000:
            raise ValueError('image must hold at least 20 banks')
        self.img = image
        self.CE = common_end if common_end is not None else self.COMMON_END
        self.i = bytearray(256)        # internal RAM + SFR space
        self.sfr = self.i              # alias: direct addresses >= 0x80 (SFRs) share the array
        self.x = bytearray(65536)      # XDATA
        self.bank = 0
        self.hooks = {}                # (bank or 99 for shared code, address) -> callable(emu)
        self.log = []
        self.trace = trace             # callable(bank, pc, opcode) or None
        self.seen_banks = set()
        self.n = 0

    # ---- registers ---------------------------------------------------------
    def rb(self): return self.sfr[0xd0] & 0x18

    def r(self, n): return self.i[self.rb() + n]

    def wr(self, n, v): self.i[self.rb() + n] = v & 255

    def A(self): return self.sfr[0xe0]

    def wa(self, v): self.sfr[0xe0] = v & 255

    def c(self): return self.sfr[0xd0] >> 7

    def wc(self, v): self.sfr[0xd0] = (self.sfr[0xd0] & 0x7f) | (0x80 if v else 0)

    def d(self, a): return self.i[a] if a < 128 else self.sfr[a]

    def wd(self, a, v):
        if a < 128: self.i[a] = v & 255
        else: self.sfr[a] = v & 255

    def bit(self, b):
        a = (0x20 + (b >> 3)) if b < 128 else b & 0xf8
        return self.d(a) >> (b & 7) & 1

    def wbit(self, b, v):
        a = (0x20 + (b >> 3)) if b < 128 else b & 0xf8
        self.wd(a, (self.d(a) & ~(1 << (b & 7))) | ((1 if v else 0) << (b & 7)))

    def dp(self): return self.sfr[0x83] << 8 | self.sfr[0x82]

    def wdp(self, v): self.sfr[0x83] = v >> 8 & 255; self.sfr[0x82] = v & 255

    def push(self, v): self.sfr[0x81] = (self.sfr[0x81] + 1) & 255; self.i[self.sfr[0x81]] = v & 255

    def pop(self):
        v = self.i[self.sfr[0x81]]; self.sfr[0x81] = (self.sfr[0x81] - 1) & 255; return v

    # ---- memory with the FO48U bank model ----------------------------------
    def code(self, a):
        bank = self.bank if a >= self.CE else 0
        self.seen_banks.add(bank)
        return self.img[(bank << 16) + (a & 0xffff)]

    def xr(self, a): return self.bank if a == 0xffff else self.x[a]

    def xw(self, a, v):
        if a == 0xffff: self.bank = v & 31
        else: self.x[a] = v

    # ---- arithmetic helpers ------------------------------------------------
    def add(self, v, cy=0):
        a = self.A(); t = a + v + cy; ov = (~(a ^ v) & (a ^ t)) >> 7 & 1
        ac = ((a & 15) + (v & 15) + cy) > 15
        self.wc(t > 255)
        self.sfr[0xd0] = (self.sfr[0xd0] & ~0x44) | (ov << 2) | (0x40 if ac else 0)
        self.wa(t)

    def sub(self, v):
        a = self.A(); cy = self.c(); t = a - v - cy; res = t & 0xff
        ov = 1 if ((a ^ v) & (a ^ res)) & 0x80 else 0          # signed overflow
        ac = 1 if ((a & 15) - (v & 15) - cy) < 0 else 0         # borrow out of bit 3
        self.sfr[0xd0] = (self.sfr[0xd0] & ~0xC4) | (ov << 2) | (ac << 6)
        self.wc(t < 0)
        self.wa(res)

    # ---- driving -----------------------------------------------------------
    def call(self, bank, addr, limit=200000, sp=0x56, **regs):
        """Start in `bank` at `addr` and run until the function returns.

        Registers may be preset as r0=..,r7=...; the caller's bank is recorded in
        the bank latch (internal RAM 0x52) exactly as the switch routine expects.
        Returns R7 (the usual Keil return register).
        """
        self.bank = bank; self.i[0x52] = bank
        self.sfr[0x81] = sp; self.push(0xfe); self.push(0xff)
        self.pc = addr; self.n = 0
        for k, v in regs.items(): self.wr(int(k[1]), v)
        while self.pc != 0xfffe:
            key = (self.bank if self.pc >= self.CE else 99, self.pc)
            h = self.hooks.get(key)
            if h:
                h(self); hi = self.pop(); lo = self.pop(); self.pc = hi << 8 | lo; continue
            if self.trace: self.trace(self)
            self.step(); self.n += 1
            if self.n > limit: raise Trap('limit at %02d:%04x' % (self.bank, self.pc))
        return self.r(7)

    # ---- one instruction ---------------------------------------------------
    def step(self):
        s = self
        p = s.pc; o = s.code(p); a = s.code((p + 1) & 0xffff); b = s.code((p + 2) & 0xffff)
        lo = o & 15; hi = o >> 4
        rel = lambda x, n: (p + n + (x - 256 if x > 127 else x)) & 0xffff
        s.pc = (p + 1) & 0xffff

        def J(c, x, n): s.pc = rel(x, n) if c else (p + n) & 0xffff

        def ret():
            h = s.pop(); l = s.pop(); s.pc = h << 8 | l

        def callto(t, n):
            q = p + n; s.push(q & 255); s.push(q >> 8); s.pc = t

        if o == 0: return
        if lo == 1:
            t = ((p + 2) & 0xf800) | ((o >> 5) << 8) | a
            if hi & 1: callto(t, 2)
            else: s.pc = t
            return
        if o == 2: s.pc = a << 8 | b; return
        if o == 0x12: callto(a << 8 | b, 3); return
        if o in (0x22, 0x32): ret(); return
        if o == 0x73: s.pc = (s.A() + s.dp()) & 0xffff; return
        if o == 0x80: s.pc = rel(a, 2); return
        if o == 0x40: J(s.c(), a, 2); return
        if o == 0x50: J(not s.c(), a, 2); return
        if o == 0x60: J(s.A() == 0, a, 2); return
        if o == 0x70: J(s.A() != 0, a, 2); return
        if o == 0x10:
            v = s.bit(a)
            if v: s.wbit(a, 0)
            J(v, b, 3); return
        if o == 0x20: J(s.bit(a), b, 3); return
        if o == 0x30: J(not s.bit(a), b, 3); return
        if o == 0xd5:                                   # DJNZ direct,rel
            v = (s.d(a) - 1) & 255; s.wd(a, v); J(v != 0, b, 3); return
        A = s.A()
        if o == 3: s.wa(A >> 1 | (A & 1) << 7); return
        if o == 0x13: c = s.c(); s.wc(A & 1); s.wa(A >> 1 | c << 7); return
        if o == 0x23: s.wa(A << 1 | A >> 7); return
        if o == 0x33: c = s.c(); s.wc(A >> 7); s.wa(A << 1 | c); return
        if o == 0xc4: s.wa(A << 4 | A >> 4); return
        if o == 0xe4: s.wa(0); return
        if o == 0xf4: s.wa(~A); return
        if o == 0xd4:                                    # DA A: decimal adjust after addition
            if (A & 15) > 9 or s.sfr[0xd0] & 0x40: A = (A + 6) & 255
            if A > 0x99 or s.c(): A = (A + 0x60) & 255; s.wc(1)
            s.sfr[0xd0] &= ~0x44; s.wa(A); return
        psw = s.sfr[0xd0]
        if o == 0xa4:                                    # MUL AB: CY=0, OV=1 when the high byte is not zero
            t = A * s.sfr[0xf0]; s.wa(t); s.sfr[0xf0] = t >> 8
            s.sfr[0xd0] = (psw & ~0x84) | (0x04 if t >> 8 else 0)
            return
        if o == 0x84:                                    # DIV AB: CY=0, OV=1 when B was zero
            B = s.sfr[0xf0]; s.sfr[0xd0] = (psw & ~0x84) | (0x04 if B == 0 else 0)
            if B: s.wa(A // B); s.sfr[0xf0] = A % B
            return
        if o == 0xa3: s.wdp(s.dp() + 1); return
        if o == 0xe0: s.wa(s.xr(s.dp())); return
        if o == 0xf0: s.xw(s.dp(), A); return
        if o == 0x93: s.wa(s.code((A + s.dp()) & 0xffff)); return
        if o == 0x83: s.wa(s.code((A + p + 1) & 0xffff)); return
        if o in (0xe2, 0xe3): s.wa(s.xr(s.sfr[0xa0] << 8 | s.r(o & 1))); return
        if o in (0xf2, 0xf3): s.xw(s.sfr[0xa0] << 8 | s.r(o & 1), A); return
        if o == 0xc3: s.wc(0); return
        if o == 0xd3: s.wc(1); return
        if o == 0xb3: s.wc(not s.c()); return
        if o == 0x90: s.wdp(a << 8 | b); s.pc = p + 3; return
        if o == 0xc0: s.push(s.d(a)); s.pc = p + 2; return
        if o == 0xd0: s.pc = p + 2; s.wd(a, s.pop()); return
        if o == 0xc2: s.wbit(a, 0); s.pc = p + 2; return
        if o == 0xd2: s.wbit(a, 1); s.pc = p + 2; return
        if o == 0xb2: s.wbit(a, not s.bit(a)); s.pc = p + 2; return
        if o == 0x92: s.wbit(a, s.c()); s.pc = p + 2; return
        if o == 0xa2: s.wc(s.bit(a)); s.pc = p + 2; return
        if o == 0x72: s.wc(s.c() | s.bit(a)); s.pc = p + 2; return
        if o == 0x82: s.wc(s.c() & s.bit(a)); s.pc = p + 2; return
        if o == 0xa0: s.wc(s.c() | (1 - s.bit(a))); s.pc = p + 2; return
        if o == 0xb0: s.wc(s.c() & (1 - s.bit(a))); s.pc = p + 2; return
        F = {4: lambda x, y: x | y, 5: lambda x, y: x & y, 6: lambda x, y: x ^ y}
        if lo == 2 and hi in F: s.wd(a, F[hi](s.d(a), A)); s.pc = p + 2; return
        if lo == 3 and hi in F: s.wd(a, F[hi](s.d(a), b)); s.pc = p + 3; return
        # exchange instructions (added for the FO48U bank switch)
        if o == 0xc5:                                    # XCH A,direct
            v = s.d(a); s.wa(v); s.wd(a, A); s.pc = p + 2; return
        if o in (0xc6, 0xc7):                            # XCH A,@Ri (XDATA via P2:Ri)
            adr = s.sfr[0xa0] << 8 | s.r(o & 1); v = s.xr(adr); s.wa(v); s.xw(adr, A); s.pc = p + 1; return
        if 0xc8 <= o <= 0xcf:                           # XCH A,Rn
            n = o & 7; v = s.r(n); s.wa(v); s.wr(n, A); s.pc = p + 1; return
        if o in (0xd6, 0xd7):                            # XCHD A,@Ri
            adr = s.sfr[0xa0] << 8 | s.r(o & 1); v = s.xr(adr)
            s.wa((A & 0xf0) | (v & 0x0f)); s.xw(adr, (v & 0xf0) | (A & 0x0f)); s.pc = p + 1; return
        if o in (0xb6, 0xb7):                            # CJNE @Ri,#data,rel (internal RAM indirect)
            v = s.i[s.r(o & 1)]; s.wc(v < a)
            s.pc = rel(b, 3) if v != a else (p + 3) & 0xffff; return
        # operand forms (structure of the original emulator)
        if lo == 4:
            if hi == 0: s.wa(A + 1); return
            if hi == 1: s.wa(A - 1); return
            if hi == 0xb: s.wc(A < a); J(A != a, b, 3); return
            v = a; s.pc = p + 2; g = None
            if hi == 7: s.wa(a); return
        else:
            if lo == 5: g = lambda: s.d(a); w = lambda v: s.wd(a, v); n = 2
            elif lo in (6, 7): g = lambda: s.i[s.r(lo - 6)]; w = lambda v: s.i.__setitem__(s.r(lo - 6), v & 255); n = 1
            elif lo >= 8: g = lambda: s.r(lo - 8); w = lambda v: s.wr(lo - 8, v); n = 1
            else: raise Trap('op %02x at %02d:%04x' % (o, s.bank, p))
            s.pc = p + n
            if hi == 0: w(g() + 1); return
            if hi == 1: w(g() - 1); return
            if hi == 7:
                if lo == 5: s.wd(a, b); s.pc = p + 3
                else: w(a); s.pc = p + 2
                return
            if hi == 8:
                if lo == 5: s.wd(b, s.d(a)); s.pc = p + 3
                else: s.wd(a, g()); s.pc = p + 2
                return
            if hi == 0xa: w(s.d(a)); s.pc = p + 2; return
            if hi == 0xb:
                if lo == 5: v = s.d(a); s.wc(A < v); J(A != v, b, 3)
                else: v = g(); s.wc(v < a); J(v != a, b, 3)
                return
            if hi == 0xc: v = g(); w(A); s.wa(v); return
            if hi == 0xd:
                if lo == 5: v = (g() - 1) & 255; w(v); J(v != 0, b, 3)
                elif lo >= 8: v = (g() - 1) & 255; w(v); J(v != 0, a, 2)
                else: raise Trap('op %02x' % o)
                return
            if hi == 0xe: s.wa(g()); return
            if hi == 0xf: w(A); return
            v = g()
        if hi == 2: s.add(v)
        elif hi == 3: s.add(v, s.c())
        elif hi in F: s.wa(F[hi](A, v))
        elif hi == 9: s.sub(v)
        else: raise Trap('op %02x' % o)
