#!/usr/bin/env python3
"""Cross-reference an F06 image against byte-verified F08 panel-care /
host-command sites. Read-only: locates sites by content search and reports
matches. Writes nothing and sends nothing to a monitor.

STATUS.md and AGENTS.md both state that no F06 firmware image is available,
so live observations cannot validate whether the F08 patch notes (and the
F08-relative bank:address table in STATUS.md's "Key addresses" section)
describe something specific to F08, or something present since at least the
prior firmware revision. This script answers that for every site currently
published in STATUS.md / analysis/knowledge_base.json's `panel_protection`
and `command_table` entries.

The F06 image is NOT bundled with this script or the repository, per
CONTRIBUTING.md ("the existing unmodified stock reference is the only
published firmware"). Supply your own copy's path as the sole argument.

Usage:
    python3 analysis/verify_f06_crossref.py /path/to/F06.bin

Expected F06 identification (reported, not asserted, since no prior PR has
fixed an "official" F06 hash in this repository):
    size   2,031,616 bytes
    sha256 3ac6f4c0fdd70b506f8bcd3497cb8f9d115d425af4cf999a5997b802802bf1fc
    md5    12acc987c96e7c410356dc526d94577d
    internal version string "F06" + "20220525" at file offset 0xB9A3C

That internal date (2022-05-25) does not match Gigabyte's public F06
changelog entry (dated 2022-09-07, "Fixed the flicker issue when activate
Aim Stabilizer at 4K 60hz"). This may be an earlier/internal F06 build
rather than the public release. Flagged here, not resolved.
"""
import sys
import hashlib
from pathlib import Path

ANALYSIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = ANALYSIS_DIR.parent
F08_IMAGE = REPO_ROOT / "firmware" / "F08-20221115" / "FO48U_MP_F08_20221115_r9120_SIDEKICK_USE.bin"
F08_SHA256 = "3dd2e95afce675d3b299dc29bffa1bf43aaee5efdad12d88a562442804bfdf5f"
BANK_SIZE = 0x10000


def loc(offset: int) -> str:
    return f"{offset // BANK_SIZE}:{offset % BANK_SIZE:04X}"


def search_skeleton(data: bytes, sig: bytes, wildcards=()) -> list:
    """Find sig in data, ignoring byte positions listed in `wildcards`."""
    out = []
    L = len(sig)
    for off in range(len(data) - L):
        ok = True
        for i, b in enumerate(sig):
            if i in wildcards:
                continue
            if data[off + i] != b:
                ok = False
                break
        if ok:
            out.append(off)
    return out


# Each site's F08 (bank, offset, length, wildcard-byte-indices) as currently
# published in STATUS.md's "Key addresses" table and
# analysis/knowledge_base.json's panel_protection / command_table entries.
SITES = {
    "APCS elapsed-use threshold (panel_protection.APCS)":
        (13, 0xCAA8, 18, [1]),   # wildcard: the immediate threshold-hours operand
    "TSS reminder threshold (panel_protection.TSS)":
        (13, 0xCB1A, 18, [1]),
    "Host command-table gate, APCS cmd 80 (command_table)":
        (12, 0x68A9, 15, []),
    "Host command-table gate, AOCS cmd 82 (command_table)":
        (12, 0x68B9, 15, []),
    "AOCS gate -> D12D bit 1 set":
        (12, 0x68BD, 10, []),
}

# AOCS modulo/divisor constant (panel_protection.AOCS: 1500h == 0x05DC)
AOCS_CONST = bytes.fromhex("7C057DDC")

# Bank-9 service-item handlers (STATUS.md "Service-menu entry records")
BANK9_SIGS = {
    "Bank-9 APCS service handler": bytes.fromhex("ED701290" + "00F1" + "E054FEF0"),
    "Bank-9 AOCS service handler": bytes.fromhex("ED701290" + "00F1" + "E054FDF0"),
}


def main():
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(1)

    f06_path = Path(sys.argv[1])
    f06 = f06_path.read_bytes()
    print(f"F06 candidate: {f06_path}")
    print(f"  size   {len(f06)}")
    print(f"  sha256 {hashlib.sha256(f06).hexdigest()}")
    print(f"  md5    {hashlib.md5(f06).hexdigest()}")
    print()

    if not F08_IMAGE.exists():
        print(f"ERROR: reference F08 image not found at {F08_IMAGE}", file=sys.stderr)
        print("Run this script from a full (LFS-fetched) checkout of the repository.",
              file=sys.stderr)
        sys.exit(2)

    f08 = F08_IMAGE.read_bytes()
    f08_hash = hashlib.sha256(f08).hexdigest()
    if f08_hash != F08_SHA256:
        print(f"ERROR: {F08_IMAGE} does not match the documented F08 SHA-256.",
              file=sys.stderr)
        print(f"  expected {F08_SHA256}", file=sys.stderr)
        print(f"  got      {f08_hash}", file=sys.stderr)
        sys.exit(2)
    print(f"Reference F08 image verified: {F08_IMAGE.name} ({f08_hash})")
    print()

    print("== Threshold / gate cross-reference ==")
    for name, (bank, off, n, wc) in SITES.items():
        p8 = bank * BANK_SIZE + off
        sig = f08[p8:p8 + n]
        m8 = search_skeleton(f08, sig, wc)
        m6 = search_skeleton(f06, sig, wc)
        print(f"{name}:")
        print(f"  F08 site {loc(p8)} -> self-match: {[loc(x) for x in m8]}")
        print(f"  Same signature in F06 at:         {[loc(x) for x in m6]}")
        if wc and m6:
            for x in m6:
                print(f"    F06 operand value = {f06[x + wc[0]]}  "
                      f"(F08 operand value = {f08[p8 + wc[0]]})")
        print()

    print("AOCS 1500h constant load (7C 05 7D DC):")
    print(f"  F08: {[loc(x) for x in search_skeleton(f08, AOCS_CONST)]}")
    print(f"  F06: {[loc(x) for x in search_skeleton(f06, AOCS_CONST)]}")
    print()

    print("== Bank-9 service-item handlers ==")
    for name, sig in BANK9_SIGS.items():
        print(f"{name}:")
        print(f"  F08: {[loc(x) for x in search_skeleton(f08, sig)]}")
        print(f"  F06: {[loc(x) for x in search_skeleton(f06, sig)]}")
    print()

    lo = 20 * BANK_SIZE
    identical = f06[lo:] == f08[lo:] if len(f06) > lo else False
    print(f"Data banks 20-30 identical between F06 and F08: {identical} "
          f"({len(f08) - lo} bytes compared)")

    # Internal F06 version string, reported only (not asserted: no prior PR
    # has fixed an "official" F06 hash in this repository).
    import re
    m = re.search(rb"F06", f06)
    if m:
        ctx = f06[m.start():m.start() + 16]
        print(f"\nF06 internal identifier near offset 0x{m.start():X}: {ctx!r}")


if __name__ == "__main__":
    main()
