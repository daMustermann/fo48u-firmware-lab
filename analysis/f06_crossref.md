# F06 cross-reference of the published F08 panel-care / host-command sites

**Reference image (per CONTRIBUTING.md):** `F08 / 2022-11-115`,
`firmware/F08-20221115/FO48U_MP_F08_20221115_r9120_SIDEKICK_USE.bin`,
2,031,616 bytes, SHA-256 `3dd2e95afce675d3b299dc29bffa1bf43aaee5efdad12d88a562442804bfdf5f`.
This PR adds no new firmware image (CONTRIBUTING.md: "the existing
unmodified stock reference is the only published firmware"); it adds a
script that a reviewer runs against their own F06 copy.

## Motivation

STATUS.md states: *"No F06 firmware image is available, so live
observations do not validate the F08 patches."* AGENTS.md repeats the same
gap in its open-blockers list. This PR does not close that gap by adding a
binary — it closes the narrower, reproducible part of it: whether the
panel-care thresholds and host-command gates documented for F08 are
specific to F08, or were already present in the prior firmware revision.

## What was checked

Every site in STATUS.md's "Key addresses" table and
`analysis/knowledge_base.json`'s `panel_protection` / `command_table`
entries that has a concrete bank:address was used as a content signature
(wildcarding only the specific immediate operand under test) and searched
for in an F06 image. F06 is a different compiled layout from F08 — roughly
75–85% of each code bank differs byte-for-byte — so F08's bank:address
values do not carry over to F06 directly; each site's F06 location was
found independently by content, not assumed.

Reproduce with:

```bash
python3 analysis/verify_f06_crossref.py /path/to/your/F06.bin
```

The script verifies the local F08 copy's SHA-256 before using it as the
reference, then reports, per site, where the same byte pattern occurs in
both images.

## Findings

All of the following are **exact byte matches** (modulo the one
wildcarded operand, where noted) — i.e. the same code, relocated by the
recompile between F06 and F08, not a fuzzy or inferred match.

| Site | F08 (as currently documented) | F06 (this PR) | Result |
| :-- | :-- | :-- | :-- |
| APCS elapsed-use threshold | `13:CAA8` | `18:AFF6` | Identical skeleton; operand `04h` (4) in both |
| TSS reminder threshold | `13:CB1A` | `18:B068` | Identical skeleton; operand `24h` (36) in both |
| AOCS modulo/divisor constant (`7C 05 7D DC` = 1500) | `13:CAD3` | `18:B021` | Byte-identical constant load |
| Host command-table gate, APCS cmd `80` | `12:68A9` | `2:F891` | Byte-identical (15 B) |
| Host command-table gate, AOCS cmd `82` | `12:68B9` | `2:F8A1` | Byte-identical (15 B) |
| AOCS gate → `D12D` bit 1 set | `12:68BD` | `2:F8A5` | Byte-identical (10 B skeleton) |
| Bank-9 APCS service handler | `9:A14C` | `9:A0AA` | Byte-identical bit-clear skeleton |
| Bank-9 AOCS service handler | `9:A1C0` | `9:A11E` | Byte-identical bit-clear skeleton |
| Data banks 20–30 | — | — | **100% byte-identical**, all 720,896 bytes |

### Reading on the open blockers

- **Panel-care thresholds (APCS 4h / AOCS 1500h / TSS 36h) are unchanged
  between this F06 and F08.** They moved banks (18→13 for the scheduler,
  2→12 for the host-command gate) in the recompile, but the values and
  surrounding code are identical. This is consistent with a build
  relocation, not a functional change to panel protection, between these
  two images.
- **The host/Sidekick APCS (`80`) / AOCS (`82`) command-table gates and the
  bank-9 service-item handlers already exist, byte-for-byte, in this F06.**
  This narrows "when did this mechanism appear" but does not touch any of
  STATUS.md's actual open blockers (physical transport origin of
  `FF24/FF25`/`FE88/FE89`, runtime origin of `D180`/`C68A`/`D8FE`, or
  joystick-to-service-action selection) — those remain exactly as open as
  before this PR.
- **Data banks 20–30 are untouched between these two images.** Independent
  confirmation, from a second real image, of the "preserve stock banks
  20–30" assumption already used by the patch tooling.

### Open / not established by this PR

- **F06 provenance is unresolved.** This F06 image's internal version
  string reads `F06` + date `20220525` (2022-05-25), at file offset
  `0xB9A3C`. Gigabyte's public downloads page lists an F06 release dated
  2022-09-07 describing an unrelated fix ("Fixed the flicker issue when
  activate Aim Stabilizer at 4K 60hz"). These dates do not match. This may
  be an earlier/internal F06 build rather than the public release, a
  regional variant, or something else — flagged here, not resolved. A
  reviewer with an independently-sourced F06 dump (ideally one whose
  provenance to a specific public release can be confirmed) could settle
  this by running the same script and comparing results.
- **No execution, transport, or recovery question is touched.** This is a
  static, read-only, two-image byte comparison. It says nothing about
  physical ingress, joystick events, or flashing. The release verdict is
  unchanged: **FAIL / DO NOT FLASH.**
- This PR adds no firmware binary, per CONTRIBUTING.md. A reviewer needs
  their own F06 copy to run `analysis/verify_f06_crossref.py`; its
  docstring records this F06 copy's SHA-256/MD5 for identification, not as
  an assertion that this repository has validated that specific file.
