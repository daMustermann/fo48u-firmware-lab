# Host update stack: report format and update flow

This is **static analysis of the vendor host files** that ship in the official
FO48U F06 updater package. Every statement below is tied to bytes in a
SHA-256-pinned vendor file and is checked by `analysis/verify_host_stack.py`.
No vendor file is redistributed here. **Nothing in this evidence was sent to a
monitor**: no report, no register access and no flash operation was issued to
obtain it. It extends [Sidekick host bank verification](sidekick-checksum.md),
which documents the CRC-8 comparison of a different (32-bit) build of the same
library, and [Sidekick protocol](sidekick-protocol.md), which documents the DDC
frames carried over the same transport.

This is **not** a flash test, not a validated update procedure and not a
recommendation to flash any image. The device-side meaning of most of the
registers below is not established; see "Limits".

## Vendor inputs

| File | SHA-256 | Origin |
| :--- | :--- | :--- |
| `AORUS_FO48U_F06_220819.zip` | `1024819fdeebbf7d7928caa0654c8d45ac158a151ad571b92a32841f868b6003` | official FO48U F06 package |
| `AORUS_FO48U_F06.exe` | `7b5816d5dfd4124227d1ff3b447a83ab644f35d60b2cfd58482282c5c2c33ca6` | inside the ZIP; a self-extracting archive that 7-Zip opens without running it |
| `RtHIDlib.dll` (64-bit) | `c17dead83dd78334419f9a81e700a67a2fc1d74e0d705f3b99fec1f1febb6c03` | `FWUPD/` inside the extractor |
| `RTKCmd_x64.dll` | `9b1cfcdf5ba0421cf695767c8c8816f75edf102931683fc6d1f7b69ebf38a968` | `FWUPD/` |
| `RFlash.dll` (64-bit) | `372dbffe2d369b86fecaa21d711d9bf1e1e09b0e4387619a38528a9a4ad53a2f` | `FWUPD/` |
| `UpdFW_RTK.exe` (managed) | `b6db6b59d855d43469b4f86bc9db5e46e9577fa575725b99c071c09fd22e0679` | `FWUPD/` |
| `upd.xml` | `d88b8ed70bc5a5069910cad15d39de8ae1a9f424665b91372a521ff0f6311686` | `FWUPD/`; the update profile |

The 64-bit `RFlash.dll` is a different file from the 32-bit build documented in
`sidekick-checksum.md` (`09586d4b…`). Addresses below are RVAs (offsets from the
start of the PE image) in the 64-bit files.

## HID report format (`RtHIDlib.dll`)

`HID_i2cwrite` (RVA `0x8270`) and `HID_i2cread` (`0x7DC0`) build one report in a
private buffer and pass it to `HidD_SetOutputReport`; the answer is fetched with
`HidD_GetInputReport` immediately afterwards. Both calls are reached through the
jump thunks at `0x9417` and `0x9411`, whose import slots resolve to
`HID.DLL!HidD_SetOutputReport` and `HID.DLL!HidD_GetInputReport`.

The report body the library builds is 192 bytes: a 64-byte header followed by up
to 128 payload bytes. The first byte of the buffer is left zero (the report
number); the header starts at the second byte.

| Header byte (after the report number) | Value | Evidence |
| :--- | :--- | :--- |
| 0 | `0x40` | dword constant `0xC640` stored at RVA `0x82BD` |
| 1 | opcode: `0xC6` for I²C write, `0xD6` for I²C write-then-read | same store; word `0xD640` at `0x7E7F` |
| 6 (write) | number of payload bytes | `0x82D7` |
| 8 (write) | I²C slave address byte | `0x82E9` |
| 10 | `0x80 OR speed` | `0x82D3` |
| 2..5 (read) | register address, little-endian | `0x7E86` onward |
| 6 (read) | number of bytes to read | `0x7E86` |

The caller's bytes are copied to offset 64 of the body. Other opcodes built by the
same pattern are `0xC8` (flash write, header word `0xC840` at `0x89C5`) and
`0xD8` (flash read, `0xD8C0` at `0x840C`).

Consequence for the DDC frames in `sidekick-protocol.md`: the `51 83 01 E0 …`
bytes are the **payload** of an I²C-write report addressed to slave `0x6E`
(the DDC/CI address). They are not a report header, and they start 64 bytes into
the report body.

## Two I²C slaves behind the transport

* **`0x6E`** carries the DDC-style frames documented in `sidekick-protocol.md`.
* **`0x94`** is the register interface used by `RFlash.dll` (`0x4C000` holds
  `0x94`). Every register access is a two-byte I²C write, `register` then
  `value`, through helper `0x33A0`; register reads use one written register byte
  and one byte read back (`0x3300`). `sidekick-checksum.md` already records the
  CRC-engine access on this slave in the 32-bit build.

## What the updater front-end calls

`UpdFW_RTK.exe` reads `upd.xml` and calls `RFlash.dll!fnNewFlashBIOS` from its
worker method (method body at RVA `0x2580`; the two `ldc.i4` operands `0x0BDA`
and `0x1100` are at `0x25AB` and `0x25B0`). The FO48U profile in `upd.xml` is
`<model>FO48U</model>`, `<type>2</type>`, `<fw>F06.bin</fw>`. The type value is
passed as the first argument.

## Update flow in `RFlash.dll!fnNewFlashBIOS` (RVA `0x3740`), type 2

All register pairs below are writes to slave `0x94`.

| Step | Register writes | Evidence (RVA) |
| :--- | :--- | :--- |
| Controller reset | `6F=80`; wait for bit 7; `F4=9F F5=06 F4=A0 F5=74` | `0x29D0` |
| Parameter block | `F2=(F2 AND 00h) OR 7Fh`; `55=7Fh`; `55=(55 AND 80h) OR 7Eh`; `56..5F` from the mode table | `0x2070` |
| Timing block | `6A=03 6B=0B 6C=00 62=06 63=50 ED=88 EE=04` | `0x2C60` |
| Entry, type 2 | `F4=9F F5=10`; `F4=10`; read `F5`; `F5=(F5 AND F8h) OR 01h`; `E3=(E3 AND FBh) OR 04h` | `0x1CB8`, `0x1CC1`, `0x1CE4`, `0x1D16` |
| Identity read | SPI `9F` (`60=46 61=9F 60=47`) then `AB` (`60=5A 61=AB … 60=5B`); result compared with `C2 20 16 15` but not enforced | `0x1A90` |
| First check | `60=68 61=01 64=(value) 60=69`; wait for bit 0 | `0x1E30` |
| Per bank, counting down | erase: `64=bank 65=00 66=00 60=B8 61=D8 60=B9`; wait for bit 0 clear; device CRC must equal `DEh` | `0x134E`, `0x13A1` |
| Page program | `6D=02 71=FF 64=bank 66=00`; 256 pages: wait for `6F` bit 4, `65=page`, four 65-byte writes `70` + 64 data bytes, `6F=A0`, wait for `6F` bit 5 clear | `0x2B6A` |
| Verify | CRC range `64..66` start, `72..74` end, `6F bit 2`, result in `75`; compared with the host CRC-8 of the file slice | `0x2750`, `sidekick-checksum.md` |
| Final pair | `F4=EE F5=02` | `0x3A86` |

Mode table, bytes written to `0x56`, `0x5A`, `0x5B`, `0x5C`, `0x5F` (`0x59` is
always 3):

| Type | `56` | `5A` | `5B` | `5C` | `5F` | Start bank |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 0 | `47` | `36` | `22` | `26` | `01` | `10h` |
| 1 | `23` | `09` | `04` | `0C` | `01` | `10h` |
| 2 | `80` | `40` | `2E` | `31` | `02` | `20h` |
| 3 | `80` | `36` | `3B` | `38` | `02` | `20h` |
| 4 | `F0` | `80` | `4E` | `75` | `02` | `20h` |

The start-bank value is a static: `0x10` in the data at `0x4C004`, overwritten
with `0x20` on the type 2/3/4 branches (`0x38D3`, `0x38E4`). The updater
front-end passes type `2`.

## Write geometry

The flow computes `bank_count = file_size / 0x10000` and writes bank `i` of the
image to device bank `start_bank + i`, from the last bank down to the first. For
the stock image (2,031,616 bytes, 31 banks) and type 2 that is device banks
`0x20..0x3E`: byte addresses `0x200000..0x3EFFFF` of a 32 Mbit flash. Bank `0x3F`
is not addressed, and no erase, page-program or CRC step addresses a bank below
`0x20`. (The identity step sets the address registers to zero before its second
command; that is a device command, not a bank operation.)

The erased-bank test compares the device CRC with `DEh` (`0x13A1`). `DEh` is the
CRC-8 (polynomial `0x07`, initial value 0, as in `sidekick-checksum.md`) of
65,536 bytes of `FFh`; the verifier computes this.

## Confidence and limits

**Byte-verified** (pinned files, exact bytes): the report layout, the two I²C
slave addresses, the register pairs and their order, the mode table, the
start-bank constant, the CRC comparison constant, the front-end call and the
profile type.

**Interpretation**: that the flow writes only the upper part of the flash
follows from the arithmetic above; it assumes the device bank number is the
high byte of a 24-bit flash address, which is how the CRC range registers are
loaded (`0x64..0x66`).

**Not established**:

* what any listed register does on the device, including the final `F4=EE F5=02`;
* whether the running firmware, the code banks 0–19 of the reference image,
  remain in use while the flow runs, or which region the device executes after
  the final pair;
* whether the device accepts or acts on any of these reports;
* whether any interrupted state is recoverable.

No monitor was used for this evidence. A later contributor who observes live
traffic would be adding new evidence, not confirming this document.

## Reproduce

Extract the official package with 7-Zip **without running the extractor**, then
run the verifier against the directory that holds the five files (Python 3,
standard library only):

```bash
python -B analysis/verify_host_stack.py <directory-with-the-extracted-FWUPD-files>
```

Expected output ends with `PASS: 16 host update-stack checks`. The verifier
refuses any file whose SHA-256 differs and stops at the first mismatching byte
range. To read the bytes by hand, use any x86-64 disassembler on the pinned
files; the image base is `0x180000000`, so RVA `0x134E` is virtual address
`0x18000134E`. The disassembly used while writing this document was produced
with Capstone 5.0.9 and Ghidra 12.2; neither is needed by the verifier.
