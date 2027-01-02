"""X-E4 v2.01 HYB2 r7 ISP + Movie (0x0430) + RAW Conv (0x067d) + SD /LUTS/*.cube overlay.

Strictly isolated in sd_fullisp_v7; never modifies root tools/ or earlier milestones.
"""
from __future__ import annotations

import hashlib
import json
import struct
import sys
import zlib
from pathlib import Path

if not __debug__:
    raise RuntimeError("Do not disable assertions")
sys.dont_write_bytecode = True

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT / "tools"))

import build_xe4_hyb2 as hyb2
import build_xe4_hyb2_lut as sd
import build_xe4_nn_ra as old
import lut_tools
import r7_layout as r7
import sd_cube_loader as scl
from build_xe4_nn_ra import B2_CTX_OFF, FLOG_OFF, ID_OFF, cs, load_imm
from unicorn import UC_ARCH_ARM, UC_MODE_ARM, Uc
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R4,
    UC_ARM_REG_R5,
    UC_ARM_REG_R6,
    UC_ARM_REG_SP,
)

ROOT = PROJECT
OUT_DIR = ROOT / "output" / "XE4_HYB2_XPAN_FULLISP_XM5_v201_r14"
STOCK_DAT = sd.STOCK_DAT
STOCK_SHA = sd.STOCK_SHA
B1, B5, B6, B7 = hyb2.B1, hyb2.B5, hyb2.B6, hyb2.B7
HYB2_HDR_SIZE = hyb2.HYB2_HDR_SIZE
HYB2_META_MAX = hyb2.HYB2_META_MAX
HYB2_MAGIC = hyb2.HYB2_MAGIC
HYB2_STUB_BASE = hyb2.HYB2_STUB_BASE
SLOT_A_BASE = r7.SLOT_A_BASE
sdb = sd.sdb
packer = sd.packer
asm = r7.asm
pad_nop = r7.pad_nop

M1_SHA = "13a1ae503d15df57b6b5f27eb559163fbadf357d9c3fec6a7dab57e550792449"
M2_SHA = "b11eccb62a3e0011658de46fc6624a085098f2e090fcfe0a2d33c425890f1e42"
B2_REF = "f8e825a4fb37fb355864aaa65923effe05028b77be548cc5870465ac88afda8f"

sha = lambda data: hashlib.sha256(data).hexdigest()

# Runtime control block aliases
ACTIVE_STILL_SLOT_VA = r7.ACTIVE_STILL_SLOT_VA
ACTIVE_MOVIE_SLOT_VA = r7.ACTIVE_MOVIE_SLOT_VA
ACTIVE_RAW_SLOT_VA = r7.ACTIVE_RAW_SLOT_VA
CUSTOM_LUT_COUNT_VA = r7.CUSTOM_LUT_COUNT_VA
SD_LOAD_STATE_VA = r7.SD_LOAD_STATE_VA
LAST_LV_SLOT_VA = r7.LAST_LV_SLOT_VA
IN_RAW_DEV_VA = r7.IN_RAW_DEV_VA
PB_BADGE_ACTIVE_VA = r7.PB_BADGE_ACTIVE_VA
SD_LUT_POOL_VA = r7.SD_LUT_POOL_VA
assert IN_RAW_DEV_VA == r7.CTRL_BASE_VA + 32
assert PB_BADGE_ACTIVE_VA == r7.CTRL_BASE_VA + 36
assert ACTIVE_RAW_SLOT_VA + 24 == IN_RAW_DEV_VA
assert IN_RAW_DEV_VA + 4 == PB_BADGE_ACTIVE_VA
assert LAST_LV_SLOT_VA + 8 == PB_BADGE_ACTIVE_VA
assert CUSTOM_LUT_COUNT_VA + 24 == PB_BADGE_ACTIVE_VA

# Custom-setting library (C1..C7) LUT-shadow sync (see 0x0113D9B4 library copy routine).
# Library slots 0..6 (= C1..C7) each own a 0x400-byte record block at 0x01A4E368 + slot*0x400
# (= 0x01A4678C + 0x7BDC, bank-0 field-engine record area).  Stock fields only reach K=0x330,
# so +0x3E0..+0x3E3 is unused and travels with the whole 0x400-byte NVRAM block I/O unchanged.
SEL_REC_BASE_VA = 0x01A4_E368       # record block of library slot 0
SEL_CUR_LIB_VA = 0x01AF_3DA1        # 0x01AF35A8 + 0x7F9: Edit Custom Setting menu slot (0=C1..6=C7, 7=BASE)
SEL_EDIT_MODE_VA = 0x01AF_3DA6      # 0x01AF35A8 + 0x7FE: 1 while inside Edit/Save Custom Setting menu
SEL_ACT_STILL_LIB_VA = 0x01AF_3DA8  # 0x01AF35A8 + 0x800: active Still custom bank (0=C1..6=C7, 7=BASE)
SEL_ACT_MOVIE_LIB_VA = 0x01AF_3DAA  # 0x01AF35A8 + 0x802: active Movie custom bank (0=C1..6=C7, 7=BASE)
SEL_SHADOW_OFF = 0x3E0              # +0x3E0 still slot, +1 movie slot, +2 raw slot, +3 marker
SEL_SHADOW_MAGIC = 0xA5


def apply_r7_overlay(
    origs: dict[int, bytes],
    patched: dict[int, bytes],
    buf: bytearray,
    meta: dict,
) -> tuple[dict[str, int], dict]:
    """Embed SD cube loader in IMG7, append X-M5 donor ISP data to SLOT_A, and wire all r7 hooks."""
    assert sha((ROOT / "firmware/FWUP0034_XM5.DAT").read_bytes()) == (
        "0ee53160737b770ca9927b11885140228df1142d2694ba2e8e32b127f205c03c"
    )
    assert sha((ROOT / "unpacked_xm5/xm5_slot7.bin").read_bytes()) == (
        "8bd88929e684021633b7eedef4669794fc15077c5b59318f5a136322551d621f"
    )

    syms: dict[str, int] = {
        "last_lv_slot_va": LAST_LV_SLOT_VA,
        "menu_meta_va": meta["menu_meta_va"],
        "sd_lit_va": meta["sd_lit_va"],
        "sd_kw_tbl_va": meta["sd_kw_tbl_va"],
        "trans_42d_va": meta["trans_42d_va"],
        "trans_67d_va": meta["trans_67d_va"],
        "trans_438_va": meta["trans_438_va"],
    }

    # 1. Append immutable X-M5 donor ISP data to SLOT_A (must stay <= 0x00ec_0000)
    donor_base = SLOT_A_BASE + len(buf)
    edits, rgb, banks, tables = old.extract_xm5_donor()
    parts: dict[str, list] = {}

    def data(name: str, val: bytes) -> int:
        assert val and name not in parts
        buf.extend(bytes((-len(buf)) % 8))
        addr = SLOT_A_BASE + len(buf)
        parts[name] = [hex(addr), len(val)]
        buf.extend(val)
        return addr

    index = bytearray()
    pool: dict[bytes, int] = {}
    for bank in banks:
        for k in range(256):
            body = bank.get(k, bank[0])
            index += struct.pack("<H", pool.setdefault(body, len(pool)))
    assert len(index) == 2048 and len(pool) == 497 and sum(map(len, banks)) == 705
    idx = data("B2_index", bytes(index))
    bodies = data("B2_curves", b"".join(pool))

    p = tables["profiles"]
    assert len(p) == 80
    tables["profiles"] = p[:20] + p[50:] + p[20:50]
    table_addrs = {k: data("B2_" + k, v) for k, v in tables.items()}

    def block(start: int, count: int) -> bytes:
        return bytes(edits[k] for k in range(start, start + count))

    mat = data("matrices", b"".join(struct.pack("<9Q", *struct.unpack("<9H", block(p0, 18))) for p0 in (41356, 41428)))
    chroma = bytearray()
    for p0 in (42104, 42136):
        c0 = struct.unpack("<4h", block(p0, 8))
        chroma.extend(struct.pack("<4q", c0[0], c0[2], c0[3], c0[1]))
    c_data = data("C", bytes(chroma))
    ab_data = data("AB", b"".join(block(p0 + 4, 20) + block(p0, 4) for p0 in (45144, 45192)))
    nn = [rgb[old.CURVE_LIB5 + k * 76] for k in (22, 23, 24)]
    rgb_addr = data("RGB_NN", b"".join(record[14:] for record in nn) + nn[1][4:14])

    from xm5_native import donor_tables, read_bank
    bank = read_bank(ROOT)
    for p0, va in ((41356, 0xACB4), (41428, 0xACD8)):
        assert block(p0, 18) == bank[va : va + 18]
    nn_pair, ra_descriptors = donor_tables((ROOT / "unpacked_xm5/xm5_slot7.bin").read_bytes(), bank)
    nn_raw = data("NN_pair8", nn_pair)
    ra_data = data("RA_six_axes", ra_descriptors)

    # 1b. Append the small UTF-8 -> UTF-16LE title decoder into SLOT_A (executable DRAM gap).
    buf.extend(bytes((-len(buf)) % 8))
    utf8_va = SLOT_A_BASE + len(buf)
    helper_code = scl.assemble_utf8_helper(utf8_va)
    buf.extend(helper_code)
    buf.extend(bytes((-len(buf)) % 64))
    assert SLOT_A_BASE + len(buf) <= r7.SLOT_A_STATIC_CEIL, hex(SLOT_A_BASE + len(buf))
    assert len(buf) <= r7.SLOT_A_MAX

    # 1c. EXIF FilmMode (0x1401) getter hook stub in SLOT_A tail.
    #     IMG6 0x02167ebc maps ctx[0x5c4] (film index) through jump table 0x2167f00; every extended
    #     key 25..36 clamps to index 11 -> 0x500 (PRO Neg. Std / NS).  We hook that return site
    #     (0x02167ff8 `mov r0, #0x500`) via a 12-byte IMG6 veneer (SLOT_A is outside direct ARM B
    #     range of IMG6) and report the active custom slot instead:
    #         slot 1  NN       -> 0xA00 (Nostalgic Neg., official)
    #         slot 2  RA       -> 0xB00 (Reala Ace, official)
    #         slot 3..12 L1..L10 -> 0x901..0x90A (X-T3 cfw / X-Pro3 EROS convention for LUT rows)
    #     Slot 0 (stock) returns 0x500 unchanged.  Reads the same CTRL fields as get_active_slot:
    #     raw conv uses [+8] when [+32] != 0, movie (ctx[0x5b0]==0x2d) uses [+4], else still [+0],
    #     clamped by count+2.
    buf.extend(bytes((-len(buf)) % 8))
    exif_film_va = SLOT_A_BASE + len(buf)
    exif_film_code = asm(f"""
        ldrb   r1, [r0, #0x5b0]
        movw   r2, #{r7.CTRL_BASE_VA & 0xFFFF}
        movt   r2, #{r7.CTRL_BASE_VA >> 16}
        ldr    r3, [r2, #32]
        cmp    r3, #0
        ldrne  r3, [r2, #8]
        bne    clamp
        cmp    r1, #0x2d
        ldreq  r3, [r2, #4]
        ldrne  r3, [r2, #0]
      clamp:
        ldr    r1, [r2, #12]
        cmp    r1, #10
        movhi  r1, #10
        add    r1, r1, #2
        cmp    r3, r1
        movhi  r3, #0
        cmp    r3, #0
        beq    stock_500
        cmp    r3, #1
        moveq  r0, #0xa00
        beq    done
        cmp    r3, #2
        movweq r0, #0xb00
        beq    done
        sub    r0, r3, #3
        movw   r1, #0x901
        add    r0, r1, r0
        pop    {{r4, r5, fp, pc}}
      stock_500:
        mov    r0, #0x500
      done:
        pop    {{r4, r5, fp, pc}}
    """, exif_film_va)
    buf.extend(exif_film_code)
    buf.extend(bytes((-len(buf)) % 8))

    # 1c2. EXIF FilmMode getter entry hook (IMG6 0x02167ebc `push {r4, r5, fp, lr}`).
    #      Film Simulation Bracket frames carry the custom film index 27..38 in ctx[0x5c4]
    #      (0x02170120: ctx[0x5ac]==6 -> ctx[0x5c4]=ctx[0x614]; 0x0217012c copies the per-frame
    #      bracket film index).  Note the encoding is NOT the raw setting key 25..36: the bracket
    #      pipeline stores 25 + route selector (selector 2..13 = NN, RA, L1..L10, i.e. 26 + ID_OFF,
    #      the same +2 offset the menu loader uses: first_key+2 / entry base_count+2), so
    #        27 NN -> 0xA00, 28 RA -> 0xB00, 29..38 L1..L10 -> 0x901..0x90A
    #      Stock 0x02167ef0 only dispatches 1..20 (jump table 0x2167f00) and returns 0 for these,
    #      so bracket shots got EXIF FilmMode 0 and no playback badge (an r16 draft assumed the
    #      raw key base 25 and shifted every bracket badge by +2; fixed here).
    #      Single-shot custom films use ctx[0x5c4]=10 (donor NN) and are handled by 1c (hook at
    #      0x02167ff8).  Here we map the bracket index directly, BEFORE the stock prologue, and
    #      fall through to the untouched stock body for every other value.
    exif_film_bracket_va = SLOT_A_BASE + len(buf)
    exif_film_bracket_code = asm(f"""
        ldrb   r3, [r0, #0x5c4]
        sub    ip, r3, #27
        cmp    ip, #11
        bhi    ef_stock
        cmp    ip, #0
        moveq  r0, #0xa00
        bxeq   lr
        cmp    ip, #1
        movweq r0, #0xb00
        bxeq   lr
        movw   r2, #{CUSTOM_LUT_COUNT_VA & 0xFFFF}
        movt   r2, #{CUSTOM_LUT_COUNT_VA >> 16}
        ldr    r2, [r2]
        cmp    r2, #10
        movhi  r2, #10
        add    r2, r2, #1
        cmp    ip, r2
        movhi  r0, #0x500
        bxhi   lr
        movw   r0, #0x8ff
        add    r0, r0, ip
        bx     lr
      ef_stock:
        push   {{r4, r5, fp, lr}}
        add    fp, sp, #0xc
        ldrb   r3, [r0, #0x5b0]
        b      0x02167ec8
    """, exif_film_bracket_va)
    buf.extend(exif_film_bracket_code)
    buf.extend(bytes((-len(buf)) % 64))
    assert SLOT_A_BASE + len(buf) <= r7.SLOT_A_STATIC_CEIL, hex(SLOT_A_BASE + len(buf))
    assert len(buf) <= r7.SLOT_A_MAX

    # 1d. Playback film-simulation predicate hook function (SLOT_A; IMG7 0x03a903e8 replaced by a
    #     12-byte veneer at 0x03dd8ff4, the last 12 B of the IMG7 cave).  Stock compares the
    #     playback photo film index ([[0x018d3a34]+0x437]) against one stock slot argument.
    #     With our decode hook the stored index is 16..27 for custom rows; report them as stock
    #     slot 14 (Classic Neg.) so the playback UI builds its 36x36 film-badge item, whose GVFF
    #     id is then redirected to our custom badge by the GVFF lookup helper (r7_layout.py).
    buf.extend(bytes((-len(buf)) % 8))
    pb_pred_va = SLOT_A_BASE + len(buf)
    pb_pred_code = asm(f"""
        push    {{r4, r5, fp, lr}}
        add     fp, sp, #0xc
        mov     r4, r0
        movw    r12, #{0x03A8D434 & 0xFFFF}
        movt    r12, #{0x03A8D434 >> 16}
        blx     r12
        cmp     r0, #1
        beq     pb_pred_zero
        movw    r3, #0x3a34
        movt    r3, #0x18d
        ldr     r2, [r3]
        cmp     r2, #0
        beq     pb_pred_zero
        movw    r3, #0x437
        ldrsb   r0, [r2, r3]
        sub     r1, r0, #{r7.PB_CUSTOM_INDEX_BASE}
        movw    r3, #{r7.PB_BADGE_ACTIVE_VA & 0xFFFF}
        movt    r3, #{r7.PB_BADGE_ACTIVE_VA >> 16}
        cmp     r1, #{r7.MAX_TOTAL_CUSTOM - 1}
        movls   r2, #1
        movhi   r2, #0
        str     r2, [r3]
        movls   r0, #14
      pb_pred_cmp:
        cmp     r0, r4
        movne   r0, #0
        moveq   r0, #1
        pop     {{r4, r5, fp, pc}}
      pb_pred_zero:
        movw    r3, #{r7.PB_BADGE_ACTIVE_VA & 0xFFFF}
        movt    r3, #{r7.PB_BADGE_ACTIVE_VA >> 16}
        mov     r0, #0
        str     r0, [r3]
        pop     {{r4, r5, fp, pc}}
    """, pb_pred_va)
    buf.extend(pb_pred_code)
    buf.extend(bytes((-len(buf)) % 64))
    assert SLOT_A_BASE + len(buf) <= r7.SLOT_A_STATIC_CEIL, hex(SLOT_A_BASE + len(buf))
    assert len(buf) <= r7.SLOT_A_MAX

    # 1e. Custom-setting library (C1..C7) LUT-slot shadow sync.  Stock copies all ~250 per-library
    #     fields through 0x0113D9B4, called as 0x1021260(src_lib, dst_lib, sub, mode) where library
    #     slots 0..6 = C1..C7, 7 = live/BASE, and 8 = sentinel for the active library.
    #     sub (r2)==1 or mode (r3)==0x25 resets/initializes from ROM defaults (clears shadow & active
    #     slot); with sub==0 and r0==r1, mode==0x5f saves/commits live -> rec[r5] and mode==0x5e
    #     reloads rec[r4] -> live; when r0!=r1, dst=7 applies, src=7 saves, else copies shadow.
    buf.extend(bytes((-len(buf)) % 8))
    rec_sync_va = SLOT_A_BASE + len(buf)
    rec_sync_code = asm(f"""
        push   {{r0-r12, lr}}
        mov    r4, r0
        mov    r5, r1
        mov    r6, r3
        mov    r12, r2
        cmp    r4, #8
        bne    rs_chk_r5
        {load_imm('r7', SEL_EDIT_MODE_VA)}
        ldrb   r4, [r7]
        cmp    r4, #1
        {load_imm('r7', SEL_CUR_LIB_VA)}
        ldrbeq r4, [r7]
        beq    rs_chk_r5
        {load_imm('r7', r7.MODE_FLAG_VA)}
        ldrb   r4, [r7]
        cmp    r4, #0x2d
        {load_imm('r7', SEL_ACT_MOVIE_LIB_VA)}
        ldrbeq r4, [r7]
        {load_imm('r7', SEL_ACT_STILL_LIB_VA)}
        ldrbne r4, [r7]
      rs_chk_r5:
        cmp    r5, #8
        bne    rs_chk_rng
        {load_imm('r7', SEL_EDIT_MODE_VA)}
        ldrb   r5, [r7]
        cmp    r5, #1
        {load_imm('r7', SEL_CUR_LIB_VA)}
        ldrbeq r5, [r7]
        beq    rs_chk_rng
        {load_imm('r7', r7.MODE_FLAG_VA)}
        ldrb   r5, [r7]
        cmp    r5, #0x2d
        {load_imm('r7', SEL_ACT_MOVIE_LIB_VA)}
        ldrbeq r5, [r7]
        {load_imm('r7', SEL_ACT_STILL_LIB_VA)}
        ldrbne r5, [r7]
      rs_chk_rng:
        cmp    r4, #8
        bhs    rs_done
        cmp    r5, #8
        bhs    rs_done
        {load_imm('r7', SEL_REC_BASE_VA)}
        {load_imm('r8', ACTIVE_STILL_SLOT_VA)}
        cmp    r12, #1
        cmpne  r6, #0x25
        bne    rs_non_reset
        cmp    r5, #7
        beq    rs_clear
        add    r9, r7, r5, lsl #10
        mov    r10, #0
        str    r10, [r9, #{SEL_SHADOW_OFF}]
        {load_imm('r11', SEL_ACT_STILL_LIB_VA)}
        ldrb   r12, [r11]
        cmp    r12, r5
        streq  r10, [r8, #0]
        {load_imm('r11', SEL_ACT_MOVIE_LIB_VA)}
        ldrb   r12, [r11]
        cmp    r12, r5
        streq  r10, [r8, #4]
        b      rs_done
      rs_non_reset:
        cmp    r4, r5
        bne    rs_diff
        cmp    r6, #0x5f
        bne    rs_chk_reload
        cmp    r5, #7
        bhs    rs_done
        {load_imm('r11', SEL_EDIT_MODE_VA)}
        ldrb   r10, [r11]
        cmp    r10, #1
        {load_imm('r11', SEL_CUR_LIB_VA)}
        ldrbeq r10, [r11]
        beq    rs_5f_chk
        {load_imm('r11', r7.MODE_FLAG_VA)}
        ldrb   r10, [r11]
        cmp    r10, #0x2d
        {load_imm('r11', SEL_ACT_MOVIE_LIB_VA)}
        ldrbeq r10, [r11]
        {load_imm('r11', SEL_ACT_STILL_LIB_VA)}
        ldrbne r10, [r11]
      rs_5f_chk:
        cmp    r5, r10
        bne    rs_done
        b      rs_save_mode
      rs_chk_reload:
        cmp    r6, #0x5e
        bne    rs_done
        cmp    r4, #7
        blo    rs_reload_mode
        b      rs_done
      rs_save_mode:
        add    r9, r7, r5, lsl #10
        ldrb   r10, [r9, #{SEL_SHADOW_OFF + 3}]
        cmp    r10, #{SEL_SHADOW_MAGIC}
        beq    rs_sm_write
        mov    r10, #0
        str    r10, [r9, #{SEL_SHADOW_OFF}]
        mov    r10, #{SEL_SHADOW_MAGIC}
        strb   r10, [r9, #{SEL_SHADOW_OFF + 3}]
      rs_sm_write:
        {load_imm('r11', r7.MODE_FLAG_VA)}
        ldrb   r10, [r11]
        cmp    r10, #0x2d
        ldreq  r10, [r8, #4]
        strbeq r10, [r9, #{SEL_SHADOW_OFF + 1}]
        ldrne  r10, [r8, #0]
        strbne r10, [r9, #{SEL_SHADOW_OFF}]
        b      rs_done
      rs_reload_mode:
        add    r9, r7, r4, lsl #10
        {load_imm('r11', r7.MODE_FLAG_VA)}
        ldrb   r11, [r11]
        cmp    r11, #0x2d
        moveq  r11, #1
        movne  r11, #0
        ldrb   r10, [r9, #{SEL_SHADOW_OFF + 3}]
        cmp    r10, #{SEL_SHADOW_MAGIC}
        addeq  r12, r9, r11
        ldrbeq r10, [r12, #{SEL_SHADOW_OFF}]
        movne  r10, #0
        cmp    r11, #0
        streq  r10, [r8, #0]
        strne  r10, [r8, #4]
        b      rs_done
      rs_diff:
        cmp    r5, #7
        beq    rs_apply_lib
        cmp    r4, #7
        beq    rs_save_mode
        add    r9, r7, r5, lsl #10
        add    r11, r7, r4, lsl #10
        ldr    r10, [r11, #{SEL_SHADOW_OFF}]
        str    r10, [r9, #{SEL_SHADOW_OFF}]
        b      rs_done
      rs_apply_lib:
        add    r9, r7, r4, lsl #10
        ldrb   r10, [r9, #{SEL_SHADOW_OFF + 3}]
        cmp    r10, #{SEL_SHADOW_MAGIC}
        bne    rs_clear
        ldrb   r10, [r9, #{SEL_SHADOW_OFF}]
        str    r10, [r8, #0]
        ldrb   r10, [r9, #{SEL_SHADOW_OFF + 1}]
        str    r10, [r8, #4]
        ldrb   r10, [r9, #{SEL_SHADOW_OFF + 2}]
        str    r10, [r8, #8]
        b      rs_done
      rs_clear:
        mov    r10, #0
        str    r10, [r8, #0]
        str    r10, [r8, #4]
        str    r10, [r8, #8]
      rs_done:
        pop    {{r0-r12, lr}}
        push   {{r4, r5, r6, r7, r8, sb, sl, fp, lr}}
        b      {0x0113D9B4 + 4:#x}
    """, rec_sync_va)
    buf.extend(rec_sync_code)
    buf.extend(bytes((-len(buf)) % 64))
    assert SLOT_A_BASE + len(buf) <= r7.SLOT_A_STATIC_CEIL, hex(SLOT_A_BASE + len(buf))
    assert len(buf) <= r7.SLOT_A_MAX
    syms["rec_sync"] = rec_sync_va

    # 1e2. Custom-setting bank switch (IMG6 0x01FA7938, right after storing r4 -> [0x01AF3DA8/+0x802]).
    #      Restores the Still/Movie active LUT slot from the selected bank's shadow (or clears to 0
    #      when switching to BASE or an unmarked library).
    buf.extend(bytes((-len(buf)) % 8))
    lib_switch_sync_va = SLOT_A_BASE + len(buf)
    lib_switch_sync_code = asm(f"""
        push   {{r0, r2, r3, lr}}
        {load_imm('r3', r7.MODE_FLAG_VA)}
        ldrb   r2, [r3]
        cmp    r2, #0x2d
        moveq  r2, #1
        movne  r2, #0
        cmp    r4, #7
        bhs    lss_zero
        {load_imm('r3', SEL_REC_BASE_VA)}
        add    r3, r3, r4, lsl #10
        ldrb   r0, [r3, #{SEL_SHADOW_OFF + 3}]
        cmp    r0, #{SEL_SHADOW_MAGIC}
        bne    lss_zero
        add    r3, r3, r2
        ldrb   r0, [r3, #{SEL_SHADOW_OFF}]
        b      lss_store
      lss_zero:
        mov    r0, #0
      lss_store:
        {load_imm('r3', ACTIVE_STILL_SLOT_VA)}
        cmp    r2, #0
        streq  r0, [r3, #0]
        strne  r0, [r3, #4]
        pop    {{r0, r2, r3, lr}}
        mov    r1, #0
        bx     lr
    """, lib_switch_sync_va)
    buf.extend(lib_switch_sync_code)

    # 1e3. Boot-time active custom bank restore (IMG5 0x01169E18: `strb r0, [r6, #0x803]`).
    #      Restores ACTIVE_STILL_SLOT_VA from [r6, #0x800] (Still bank) and ACTIVE_MOVIE_SLOT_VA
    #      independently from [r6, #0x802] (Movie bank), clearing to 0 on BASE (>=7) or unmarked.
    buf.extend(bytes((-len(buf)) % 8))
    boot_lib_sync_va = SLOT_A_BASE + len(buf)
    boot_lib_sync_code = asm(f"""
        strb   r0, [r6, #0x803]
        push   {{r0, r1, r2, r3, lr}}
        {load_imm('r1', ACTIVE_STILL_SLOT_VA)}
        ldrb   r0, [r6, #0x800]
        cmp    r0, #7
        bhs    bls_still_zero
        {load_imm('r2', SEL_REC_BASE_VA)}
        add    r2, r2, r0, lsl #10
        ldrb   lr, [r2, #{SEL_SHADOW_OFF + 3}]
        cmp    lr, #{SEL_SHADOW_MAGIC}
        ldrbeq lr, [r2, #{SEL_SHADOW_OFF}]
        movne  lr, #0
        b      bls_still_store
      bls_still_zero:
        mov    lr, #0
      bls_still_store:
        str    lr, [r1, #0]
        ldrb   r0, [r6, #0x802]
        cmp    r0, #7
        bhs    bls_movie_zero
        {load_imm('r2', SEL_REC_BASE_VA)}
        add    r2, r2, r0, lsl #10
        ldrb   lr, [r2, #{SEL_SHADOW_OFF + 3}]
        cmp    lr, #{SEL_SHADOW_MAGIC}
        ldrbeq lr, [r2, #{SEL_SHADOW_OFF + 1}]
        movne  lr, #0
        b      bls_movie_store
      bls_movie_zero:
        mov    lr, #0
      bls_movie_store:
        str    lr, [r1, #4]
        pop    {{r0, r1, r2, r3, lr}}
        bx     lr
    """, boot_lib_sync_va)
    buf.extend(boot_lib_sync_code)
    buf.extend(bytes((-len(buf)) % 64))
    assert SLOT_A_BASE + len(buf) <= r7.SLOT_A_STATIC_CEIL, hex(SLOT_A_BASE + len(buf))
    assert len(buf) <= r7.SLOT_A_MAX
    syms["lib_switch_sync"] = lib_switch_sync_va
    syms["boot_lib_sync"] = boot_lib_sync_va

    # 1f. SEND_EVENT (0x0114491c) hook body: event 0x31 for Still (0x42d/0x42f) / Movie (0x430/0x433)
    #     maps custom keys 25..36 to a LUT slot, stores it in CTRL, hands stock value 12 to the
    #     field engine, and mirrors ONLY the changed mode byte (still=+0, movie=+1) into the
    #     appropriate custom library shadow (CUR_LIB when EDIT_MODE==1, else ACT_STILL/ACT_MOVIE).
    buf.extend(bytes((-len(buf)) % 8))
    set_event_va = SLOT_A_BASE + len(buf)
    set_event_code = asm(f"""
        push   {{r4, r5, r6, r7, fp, lr}}
        cmp    r0, #0x31
        bne    ev_cont
        movw   ip, #0x042d
        cmp    r1, ip
        movwne ip, #0x042f
        cmpne  r1, ip
        beq    ev_still
        movw   ip, #0x0430
        cmp    r1, ip
        movwne ip, #0x0433
        cmpne  r1, ip
        bne    ev_cont
        mov    r6, #1
        {load_imm('lr', ACTIVE_MOVIE_SLOT_VA)}
        b      ev_apply
      ev_still:
        mov    r6, #0
        {load_imm('lr', ACTIVE_STILL_SLOT_VA)}
      ev_apply:
        {load_imm('ip', CUSTOM_LUT_COUNT_VA)}
        mov    r4, #0
        str    r4, [ip, #20]
        str    r4, [ip, #24]
        ldr    ip, [ip]
        cmp    ip, #10
        movhi  ip, #10
        add    ip, ip, #1
        sub    r4, r2, #25
        cmp    r4, ip
        addls  r4, r4, #1
        movhi  r4, #0
        str    r4, [lr]
        movls  r2, #12
        {load_imm('r5', SEL_EDIT_MODE_VA)}
        ldrb   r7, [r5]
        cmp    r7, #1
        {load_imm('r5', SEL_CUR_LIB_VA)}
        ldrbeq r7, [r5]
        beq    ev_bank_ok
        cmp    r6, #0
        {load_imm('r5', SEL_ACT_STILL_LIB_VA)}
        ldrbeq r7, [r5]
        {load_imm('r5', SEL_ACT_MOVIE_LIB_VA)}
        ldrbne r7, [r5]
      ev_bank_ok:
        cmp    r7, #7
        bhs    ev_cont
        {load_imm('r5', SEL_REC_BASE_VA)}
        add    r5, r5, r7, lsl #10
        ldrb   r7, [r5, #{SEL_SHADOW_OFF + 3}]
        cmp    r7, #{SEL_SHADOW_MAGIC}
        beq    ev_shadow_ok
        mov    r7, #0
        str    r7, [r5, #{SEL_SHADOW_OFF}]
        mov    r7, #{SEL_SHADOW_MAGIC}
        strb   r7, [r5, #{SEL_SHADOW_OFF + 3}]
      ev_shadow_ok:
        add    r5, r5, r6
        strb   r4, [r5, #{SEL_SHADOW_OFF}]
      ev_cont:
        b      {sd.SEND_EVENT_VA + 4:#x}
    """, set_event_va)
    buf.extend(set_event_code)
    buf.extend(bytes((-len(buf)) % 64))
    assert SLOT_A_BASE + len(buf) <= r7.SLOT_A_STATIC_CEIL, hex(SLOT_A_BASE + len(buf))
    assert len(buf) <= r7.SLOT_A_MAX
    syms["iset_event"] = set_event_va

    # 1g. Aspect ratios 0 (4:3) / 4 (65:24 XPan) / 5 (5:4): keep them alive at RUNTIME, clamp
    #     only the FLASH IMAGES (stock firmware only understands 1/2/3 = 3:2/16:9/1:1 and
    #     freezes on boot if 0/4/5 is persisted).
    #     Runtime: the three 0x219 (aspect) normalizers only accepted 1/2/3 and collapsed 0/4/5
    #     to 0/2/16:9, so the camera really ran in 16:9; the old seal/staging hooks also rewrote
    #     the RAM shadow itself.  They are gone; instead 0..5 pass through:
    #       - 0x012785E8 (shadow base rebuild, 0x219 -> shadow 0x01AF9C00+0x2C8)
    #       - 0x0127B7A4 (record rebuild,    0x219 -> records +0x5F)
    #       - 0x010B2E68 (snapshot byte 0x01B27188+0x84 -> setting value)
    #     Flash safety, on the staged copies only (RAM shadow untouched):
    #       - 0x0127B62C copies the 7 shadow records to the flash image 0x0185C2D4+0x104; its
    #         post-memcpy instruction 0x0127B650 is hooked (bl -> stage_clamp) to clamp each
    #         staged record byte +0x5F to 2 when it is not 1/2/3.
    #       - 0x0127832C builds the 0x8000-byte base settings flash image at 0x0184C2CC from
    #         shadow base 0x01AF9C08 (image +0x104..+0x7BD8 = the 0x7AD4 base block, so the
    #         aspect byte shadow +0x2C0 sits at image +0x3C4), diffs it against the flash
    #         cache and writes it.  Right after the 0x7AD4 memcpy, 0x01278358 (`sub r4,r4,#4`)
    #         is hooked (bl -> base_img_clamp) to clamp image +0x3C4 to 2 when not 1/2/3.
    #         (r17 fix: the r16 hook on 0x011F8F60 targeted the unrelated 0x600-byte buffer
    #         0x01B40796, so 4/5 still reached flash and the next stock boot froze.)
    buf.extend(bytes((-len(buf)) % 8))

    norm219_va = SLOT_A_BASE + len(buf)
    code = asm(f"""
      norm219:
        cmp    r0, #5
        movhi  r0, #0
        b      0x01278600
      norm219_b:
        cmp    r0, #5
        movhi  r0, #0
        b      0x0127B7BC
      snap219:
        movw   r3, #0x7188
        movt   r3, #0x1b2
        ldrb   r0, [r3, #0x84]
        cmp    r0, #5
        movhi  r0, #0
        bx     lr
    """, norm219_va)
    buf.extend(code)
    norm219_b_va = norm219_va + 12
    snap219_va = norm219_va + 24

    stage_clamp_va = SLOT_A_BASE + len(buf)
    code = asm(f"""
      stage_clamp:
        push   {{r0, r1, r3, lr}}
        mov    r0, r4
        mov    r1, #7
      sc_loop:
        ldrb   r3, [r0, #0x5f]
        cmp    r3, #1
        beq    sc_ok
        cmp    r3, #2
        beq    sc_ok
        cmp    r3, #3
        beq    sc_ok
        mov    r3, #2
        strb   r3, [r0, #0x5f]
      sc_ok:
        add    r0, r0, #0x400
        subs   r1, r1, #1
        bne    sc_loop
        pop    {{r0, r1, r3, lr}}
        mov    r2, #0x32
        bx     lr
    """, stage_clamp_va)
    buf.extend(code)

    buf.extend(bytes((-len(buf)) % 8))
    base_img_clamp_va = SLOT_A_BASE + len(buf)
    code = asm(f"""
      base_img_clamp:
        sub    r4, r4, #4
        ldrb   r3, [r4, #0x3c4]
        cmp    r3, #1
        beq    bic_ok
        cmp    r3, #2
        beq    bic_ok
        cmp    r3, #3
        beq    bic_ok
        mov    r3, #2
        strb   r3, [r4, #0x3c4]
      bic_ok:
        bx     lr
    """, base_img_clamp_va)
    buf.extend(code)
    buf.extend(bytes((-len(buf)) % 64))
    assert SLOT_A_BASE + len(buf) <= r7.SLOT_A_STATIC_CEIL, hex(SLOT_A_BASE + len(buf))
    assert len(buf) <= r7.SLOT_A_MAX
    syms["norm219"] = norm219_va
    syms["norm219_b"] = norm219_b_va
    syms["snap219"] = snap219_va
    syms["stage_clamp"] = stage_clamp_va
    syms["base_img_clamp"] = base_img_clamp_va

    # 1h. Playback INFO aspect-ratio string table ("4:3 ", "3:2 ", "16:9 ", "1:1 ", "65:24 ", "5:4 ").
    #     The former 0x03aab260 pb_ratio_prefix hook was removed because 0x03aab38c calls strcpy
    #     (0x03dd81c0) and overwrites the prepended ratio; the default playback info bar uses
    #     0x03a918b0 -> pb_res_prefix (section 1i) instead.
    buf.extend(bytes((-len(buf)) % 8))
    pb_ratio_str_va = SLOT_A_BASE + len(buf)
    ratio_names = ["4:3 ", "3:2 ", "16:9 ", "1:1 ", "65:24 ", "5:4 "]
    ratio_blob = b"".join(n.encode() + b"\0" + bytes(8 - len(n) - 1) for n in ratio_names)
    assert len(ratio_blob) == 48, len(ratio_blob)
    buf.extend(ratio_blob)
    buf.extend(bytes((-len(buf)) % 8))

    # ctx_film (formerly the last 52 B IMG6 stub) lives in SLOT_A to keep IMG6 free.
    ctx_film_va = SLOT_A_BASE + len(buf)
    ctx_film_code = asm(f"""
        sub   ip, r1, #25
        cmp   ip, #11
        bhi   cf_stock
        add   ip, ip, #1
        strb  ip, [r0, #{ID_OFF - 0x5A:#x}]
        cmp   ip, #2
        movls r3, #10
        movhi r3, #6
        strb  r3, [r0]
        bx    lr
      cf_stock:
        push  {{fp}}
        mov   fp, sp
        b     0x1fffdd4
    """, ctx_film_va)
    buf.extend(ctx_film_code)
    buf.extend(bytes((-len(buf)) % 8))

    # 1i. Playback INFO plain "WxH" formatter prefix (the path actually shown on the default
    #     playback info bar).  0x03a918b0 builds "WxH" into the 50-byte buffer 0x0387ec50 from
    #     the playback photo dimensions at [[0x018d3a34]+0x40c/+0x40e]; 0x03a91904 is its single
    #     epilogue (movw r0,#0xec50; movt r0,#0x387; sub sp,fp,#0x10; pop {r4,r5,r6,fp,pc}).
    #     Hook 0x03a91904 (via a 4-byte IMG6 trampoline) to compute long*1000/short directly from
    #     the playback photo's own dimensions (independent of shooting aspect [[0x01a425d0]+0x70]
    #     and handling both landscape and portrait), and prepend "<ratio> " using pb_ratio_str.
    #     Non-standard ratios, empty buffers, NULL pointers, or lengths >= 50 stay untouched.
    pb_res_prefix_va = SLOT_A_BASE + len(buf)
    pb_res_prefix_code = asm(f"""
      pb_res_prefix:
        movw   r4, #0xec50
        movt   r4, #0x387
        ldrb   r5, [r4]
        cmp    r5, #0
        beq    prp_ret
        movw   r0, #0x3a34
        movt   r0, #0x18d
        ldr    r0, [r0]
        cmp    r0, #0
        beq    prp_ret
        movw   r3, #0x40c
        ldrh   r1, [r0, r3]
        movw   r3, #0x40e
        ldrh   r2, [r0, r3]
        cmp    r1, #0
        cmpne  r2, #0
        beq    prp_ret
        cmp    r1, r2
        movlo  r3, r1
        movlo  r1, r2
        movlo  r2, r3
        movw   r3, #1000
        mul    r0, r1, r3
        udiv   r0, r0, r2
        movw   r3, #980
        sub    r3, r0, r3
        cmp    r3, #40
        movls  r0, #3
        bls    prp_have_ratio
        movw   r3, #1220
        sub    r3, r0, r3
        cmp    r3, #60
        movls  r0, #5
        bls    prp_have_ratio
        movw   r3, #1300
        sub    r3, r0, r3
        cmp    r3, #65
        movls  r0, #0
        bls    prp_have_ratio
        movw   r3, #1460
        sub    r3, r0, r3
        cmp    r3, #80
        movls  r0, #1
        bls    prp_have_ratio
        movw   r3, #1730
        sub    r3, r0, r3
        cmp    r3, #90
        movls  r0, #2
        bls    prp_have_ratio
        movw   r3, #2600
        sub    r3, r0, r3
        cmp    r3, #220
        movls  r0, #4
        bhi    prp_ret
      prp_have_ratio:
        movw   r1, #{pb_ratio_str_va & 0xFFFF}
        movt   r1, #{pb_ratio_str_va >> 16}
        add    r1, r1, r0, lsl #3
        mov    r2, #0
      prp_plen:
        ldrb   r0, [r1, r2]
        cmp    r0, #0
        addne  r2, r2, #1
        bne    prp_plen
        mov    r3, #0
      prp_olen:
        ldrb   r0, [r4, r3]
        cmp    r0, #0
        addne  r3, r3, #1
        bne    prp_olen
        add    r5, r2, r3
        cmp    r5, #50
        bhs    prp_ret
      prp_shift:
        ldrb   r0, [r4, r3]
        add    r5, r3, r2
        strb   r0, [r4, r5]
        subs   r3, r3, #1
        bcs    prp_shift
        mov    r3, #0
      prp_copy:
        cmp    r3, r2
        bge    prp_ret
        ldrb   r0, [r1, r3]
        strb   r0, [r4, r3]
        add    r3, r3, #1
        b      prp_copy
      prp_ret:
        movw   r0, #0xec50
        movt   r0, #0x387
        sub    sp, fp, #0x10
        pop    {{r4, r5, r6, fp, pc}}
    """, pb_res_prefix_va)
    buf.extend(pb_res_prefix_code)
    buf.extend(bytes((-len(buf)) % 8))

    # 1i2. Playback info-bar WxH visibility guard (SLOT_A; called from the 4 info-bar builders
    #      0x03aec4e4/0x03af2160/0x03af7674/0x03afd374 via a 4-byte IMG6 trampoline).
    #      Preserves the stock still-photo & UI-mode checks from 0x03a919d0..0x03a91a3c while
    #      dropping the >16:9 wide-only filter; 0x03a919d0 itself and the touch-bar Play-button
    #      callers (0x03c63394/0x03c65af0) stay stock.
    pb_show_res_va = SLOT_A_BASE + len(buf)
    pb_show_res_code = asm(f"""
      pb_show_res:
        movw   r1, #0x3a34
        movt   r1, #0x18d
        ldr    r1, [r1]
        cmp    r1, #0
        beq    psr_zero
        ldrb   r3, [r1]
        cmp    r3, #4
        cmpne  r3, #1
        beq    psr_zero
        movw   r2, #0x08b8
        movt   r2, #0x018d
        ldr    r2, [r2]
        cmp    r2, #0
        beq    psr_chk_type
        add    r2, r2, #0x9000
        ldrb   r2, [r2, #0x13b]
        cmp    r2, #0x29
        beq    psr_zero
      psr_chk_type:
        movw   r2, #0x5f4
        ldrh   r2, [r1, r2]
        cmp    r2, #0x30
        beq    psr_zero
        movw   r2, #0x40c
        ldrh   r3, [r1, r2]
        cmp    r3, #0
        beq    psr_zero
        movw   r2, #0x40e
        ldrh   r2, [r1, r2]
        cmp    r2, #0
        beq    psr_zero
        mov    r0, #1
        bx     lr
      psr_zero:
        mov    r0, #0
        bx     lr
    """, pb_show_res_va)
    buf.extend(pb_show_res_code)
    buf.extend(bytes((-len(buf)) % 64))
    assert SLOT_A_BASE + len(buf) <= r7.SLOT_A_STATIC_CEIL, hex(SLOT_A_BASE + len(buf))
    assert len(buf) <= r7.SLOT_A_MAX
    syms["pb_ratio_str"] = pb_ratio_str_va
    syms["pb_res_prefix"] = pb_res_prefix_va
    syms["pb_show_res"] = pb_show_res_va
    syms["ctx_film"] = ctx_film_va

    # 0. Embed SD /LUTS/*.cube loader in verified zero-filled IMG7 .text cave [0x03dd_81f0, 0x03dd_8f80)
    sd_code, sd_info = scl.assemble_sd_cube_loader(
        meta["menu_meta_va"], meta["sd_lit_va"], meta["sd_lit_offs"], meta["sd_kw_tbl_va"], utf8_va
    )
    assert not any(
        i.mnemonic.startswith("v")
        for k in range(0, len(sd_code), 4)
        for i in cs.disasm(sd_code[k : k + 4], r7.SD_LOADER_CAVE_VA + k)
    ), "NEON/VFP forbidden in sd_cube_loader"
    img7 = bytearray(patched[7])
    sd_off = r7.SD_LOADER_CAVE_VA - B7
    assert origs[7][sd_off : sd_off + len(sd_code)] == bytes(len(sd_code)), "IMG7 SD cave not zero"
    assert img7[sd_off : sd_off + len(sd_code)] == bytes(len(sd_code)), "IMG7 SD cave already modified"
    img7[sd_off : sd_off + len(sd_code)] = sd_code
    patched[7] = bytes(img7)
    syms["sd_maybe_load"] = sd_info["sd_maybe_load"]
    syms["utf8_to_utf16"] = utf8_va

    # 2. Verified executable .text caves (4,204 B total):
    #    - IMG6 [0x01d8_5600, 0x01d8_6000) 2,560 B zero (NEVER touch < 0x01d8_5600; M1B XPan hooks live there!)
    #    - IMG6 [0x0241_2dc0, 0x0241_3000)   576 B zero (within +-27 MB of all IMG7 sites)
    #    - IMG5 [0x013d_9f00, 0x013d_a000)   256 B zero
    #    - IMG5 [0x0127_3680, 0x0127_3874)   500 B dead SLOT6_UNPACK_VA body (0 ext branches/ptrs/PC-rel ldrs)
    #    - IMG5 [0x0127_38d0, 0x0127_3a08)   312 B dead SLOT7_SKIP_VA body (0 ext branches/ptrs)
    orig_img5, orig_img6 = origs[5], origs[6]
    img5 = bytearray(patched[5])
    img6 = bytearray(patched[6])
    gaps = [
        [0x01D8_5600, 0x01D8_6000, False],
        [0x0241_2DC0, 0x0241_3000, False],
        [0x013D_9F00, 0x013D_A000, False],
        [0x0127_3680, 0x0127_3874, True],
        [0x0127_38D0, 0x0127_3A08, True],
    ]
    objects: list[list] = []

    def alloc_stub(name: str, code: str, img5_only: bool = False) -> int:
        target_gaps = [gaps[2], gaps[3], gaps[4]] if img5_only else [gaps[0], gaps[1], gaps[3], gaps[4], gaps[2]]
        last_len = 0
        for gap in target_gaps:
            addr, end, is_dead = gap
            v = asm(code, addr)
            last_len = len(v)
            if addr + len(v) > end:
                continue
            arr, orig_arr, off = (img6, orig_img6, addr - B6) if addr >= B6 else (img5, orig_img5, addr - B5)
            assert len(v) % 4 == 0, (name, hex(addr))
            if is_dead:
                assert arr[off : off + len(v)] == orig_arr[off : off + len(v)], (name, hex(addr))
            else:
                assert arr[off : off + len(v)] == bytes(len(v)), (name, hex(addr))
            arr[off : off + len(v)] = v
            gap[0] += len(v)
            syms["isp_" + name] = addr
            objects.append([name, hex(addr), len(v)])
            return addr
        raise ValueError((name, last_len, gaps))

    def stub6(name: str, code: str) -> int:
        return alloc_stub(name, code, img5_only=False)

    def stub5(name: str, code: str) -> int:
        return alloc_stub(name, code, img5_only=True)

    def stub6_b(name: str, code: str) -> int:
        addr, end, _ = gaps[1]
        v = asm(code, addr)
        assert len(v) % 4 == 0 and addr + len(v) <= end, (name, len(v), end - addr)
        assert img6[addr - B6 : addr - B6 + len(v)] == bytes(len(v)), (name, hex(addr))
        img6[addr - B6 : addr - B6 + len(v)] = v
        gaps[1][0] += len(v)
        syms[name] = addr
        objects.append([name, hex(addr), len(v)])
        return addr

    # 2b. Allocate ALL IMG7-reachable hooks FIRST in IMG6_b (0x0241_2dc0..0x0241_3000)
    #     so every IMG7 b/bl fits within +-32 MB direct ARM branch range.
    img7_p = bytearray(patched[7])

    def hook7(addr: int, dest: int, name: str, before: str) -> None:
        off = addr - B7
        assert bytes(img7_p[off : off + 4]) == asm(before, addr), (name, hex(addr), before)
        cond_prefix = before.split()[0]
        mnem = cond_prefix if cond_prefix in ("bne", "beq", "bl") else "b"
        img7_p[off : off + 4] = asm(f"{mnem} {dest:#x}", addr)
        syms[name] = addr

    # (i) r8 INFO sample-photo hook (0x03ac_5d6c)
    db_addr = stub6_b("direct_banner_hook", """
        cmp   r7, #0
        bne   0x03ac5ec8
        cmp   r6, #25
        beq   0x03ac61c8
        cmp   r6, #26
        beq   0x03ac6160
        sub   ip, r6, #27
        cmp   ip, #9
        bls   0x03ac61ec
        b     0x03ac5ec8
    """)
    hook7(r7.DIRECT_BANNER_SITE_VA, db_addr, "hook_direct_banner", "bne 0x03ac5ec8")

    # (ii) r9 native multi-line string entry wrappers -> str_rec_lookup (IMG7 0x03dd_8fb0)
    lookup_va = meta["str_rec_lookup_va"]
    str_rec_stub = stub6_b("get_str_rec_hook", f"""
        push    {{r0, lr}}
        bl      {lookup_va:#x}
        cmp     r0, #0
        addne   sp, sp, #4
        popne   {{pc}}
        pop     {{r0, lr}}
        str     fp, [sp, #-4]!
        b       {r7.GET_STR_REC_VA + 4:#x}
    """)
    hook7(r7.GET_STR_REC_VA, str_rec_stub, "hook_get_str_rec", "str fp, [sp, #-4]!")

    line_cnt_stub = stub6_b("get_line_count_hook", f"""
        push    {{r0, lr}}
        bl      {lookup_va:#x}
        cmp     r0, #0
        ldrsbne r0, [r0, #2]
        addne   sp, sp, #4
        popne   {{pc}}
        pop     {{r0, lr}}
        str     fp, [sp, #-4]!
        b       {r7.GET_LINE_COUNT_VA + 4:#x}
    """)
    hook7(r7.GET_LINE_COUNT_VA, line_cnt_stub, "hook_get_line_count", "str fp, [sp, #-4]!")

    max_w_stub = stub6_b("get_max_width_hook", f"""
        push    {{r0, lr}}
        bl      {lookup_va:#x}
        cmp     r0, #0
        ldrshne r0, [r0, #0]
        addne   sp, sp, #4
        popne   {{pc}}
        pop     {{r0, lr}}
        str     fp, [sp, #-4]!
        b       {r7.GET_MAX_WIDTH_VA + 4:#x}
    """)
    hook7(r7.GET_MAX_WIDTH_VA, max_w_stub, "hook_get_max_width", "str fp, [sp, #-4]!")

    # (iii) r9 shared 350x68 Direct Menu colored film-box drawer + 3 cluster trampolines (cl0/cl3/cl5)
    #       Inputs: r0=key, r1=night_flag, r2=cluster_widgets_base, r3=x | (y << 16)
    dfd_va = stub6_b("direct_filmbox_draw", """
        cmp   r0, #25
        moveq ip, #0
        beq   dfd_hit
        cmp   r0, #26
        moveq ip, #2
        beq   dfd_hit
        sub   ip, r0, #27
        cmp   ip, #9
        movls ip, #4
        bxhi  lr
      dfd_hit:
        cmp   r1, #0
        addne ip, ip, #1
        mov   r1, #84
        mla   r0, r1, ip, r2
        strh  r3, [r0, #0x14]
        lsr   r3, r3, #16
        strh  r3, [r0, #0x16]
        push  {ip, lr}
        bl    0x03a55160
        pop   {ip, pc}
    """)

    bw = meta["banner_widgets"]
    cl_specs = [
        (
            "cl0_banner", 0x03BD_F018, bw["cl0"],
            "ldrd r0, r1, [fp, #-0x34]", "ldr r1, [fp, #-0x98]",
            "ldrd r2, r3, [fp, #-0x2c]; orrs r1, r2, r3",
            "uxth r3, sl; orr r3, r3, r8, lsl #16",
            [(0x03BE_007C, "bne"), (0x03BE_009C, "beq"), (0x03BE_00D0, "bne"), (0x03BE_00E4, "bne")],
        ),
        (
            "cl3_banner", 0x03BD_8084, bw["cl3"],
            "ldrd r0, r1, [fp, #-0x3c]", "ldr r1, [fp, #-0x10c]",
            "orrs r1, r8, sb",
            "uxth r3, r4; orr r3, r3, r5, lsl #16",
            [(0x03BD_93EC, "bne"), (0x03BD_9408, "beq"), (0x03BD_943C, "bne"), (0x03BD_9450, "bne")],
        ),
        (
            "cl5_banner", 0x03BE_9160, bw["cl5"],
            "ldrd r0, r1, [fp, #-0x2c]", "ldr r1, [fp, #-0xac]",
            "orrs r1, r8, sb",
            "uxth r3, r4; orr r3, r3, sl, lsl #16",
            [(0x03BE_A210, "bne"), (0x03BE_A22C, "beq"), (0x03BE_A260, "bne"), (0x03BE_A274, "bne")],
        ),
    ]
    for cname, exit_va, tbl_va, ld_key0, ld_arg1, ld_night, pack_xy, sites in cl_specs:
        c_va = stub6_b(cname, f"""
            movw  r3, #0x45a8
            movt  r3, #0x01af
            ldrb  r2, [r3, #0xb8d]
            cmp   r2, #0
            bne   chk1
            {ld_key0}
            cmp   r1, #0
            bne   {exit_va:#x}
            b     draw
          chk1:
            cmp   r2, #1
            bne   {exit_va:#x}
            {ld_arg1}
            movw  r0, #0x042d
            bl    0x03dd7f80
          draw:
            {ld_night}
            {load_imm('r2', tbl_va)}
            {pack_xy}
            bl    {dfd_va:#x}
            b     {exit_va:#x}
        """)
        for s_va, cond in sites:
            hook7(s_va, c_va, f"hook_{cname}_{s_va:x}", f"{cond} {exit_va:#x}")

    # (iv) Playback FilmMode decoder (IMG7 0x0417cbbc): maps EXIF FilmMode -> film index byte at
    #      [r0, #0x3a3]; stock returns 0xff for every unknown code, so our custom EXIF codes
    #      (0xA00 / 0xB00 / 0x901..0x90A) would show no film icon in playback.  Hook the default
    #      branch (0x0417ccdc `mvn r3, #0`) and store our virtual playback indices 16..27:
    #         NN (0xA00) -> 16              RA (0xB00) -> 17
    #         L1..L10 (0x901..0x90A) -> 18..27
    #      The playback film predicate (0x03a903e8) treats 16..27 as stock slot 14, and the GVFF
    #      lookup helper redirects the stock 36x36 film badge to our matching 36x36 OSD badge
    #      (0xff000ef2..0xff000efd: NN/RA/L1..L10), so playback shows our custom name badge.
    #      Stock codes / unknown codes keep stock behaviour.  r1 = FilmMode is still intact at the
    #      default branch; r2 = Saturation is scratch here (caller-saved).
    #      Stub lives at 0x03dd8fc0 (64 B cave freed by moving str_rec_lookup to SLOT_A);
    #      the last 12 B (0x03dd8ff4) host the predicate hook veneer.
    pb_film_va = r7.PB_FILM_CAVE_VA
    pb_film_code = asm(f"""
        sub   r2, r1, #0x900
        cmp   r2, #10
        addls r3, r2, #{r7.PB_CUSTOM_INDEX_BASE + 1:#x}
        bls   pb_store
        cmp   r2, #0x100
        moveq r3, #{r7.PB_CUSTOM_INDEX_BASE:#x}
        beq   pb_store
        cmp   r2, #0x200
        moveq r3, #{r7.PB_CUSTOM_INDEX_BASE + 1:#x}
        beq   pb_store
        mvn   r3, #0
      pb_store:
        strb  r3, [r0, #0x3a3]
        b     0x0417cc48
    """, pb_film_va)
    assert len(pb_film_code) == 52, len(pb_film_code)
    pb_off = pb_film_va - B7
    assert origs[7][pb_off : pb_off + len(pb_film_code)] == bytes(len(pb_film_code)), "IMG7 playback cave not zero"
    assert img7_p[pb_off : pb_off + len(pb_film_code)] == bytes(len(pb_film_code)), "IMG7 playback cave already used"
    img7_p[pb_off : pb_off + len(pb_film_code)] = pb_film_code
    syms["pb_film_hook"] = pb_film_va
    hook7(r7.PB_FILM_SITE_VA, pb_film_va, "hook_playback_filmmode", "mvn r3, #0")
    pb_pred_veneer = asm(f"""
        movw ip, #{pb_pred_va & 0xFFFF}
        movt ip, #{pb_pred_va >> 16}
        bx   ip
    """, r7.PB_PRED_CAVE_VA)
    assert len(pb_pred_veneer) == 12, len(pb_pred_veneer)
    pv_off = r7.PB_PRED_CAVE_VA - B7
    assert origs[7][pv_off : pv_off + 12] == bytes(12), "IMG7 predicate veneer cave not zero"
    assert img7_p[pv_off : pv_off + 12] == bytes(12), "IMG7 predicate veneer cave already used"
    img7_p[pv_off : pv_off + 12] = pb_pred_veneer
    syms["pb_pred_hook"] = pb_pred_va
    hook7(r7.PB_PRED_SITE_VA, r7.PB_PRED_CAVE_VA, "hook_playback_filmpred", "push {r4, r5, fp, lr}")

    patched[7] = bytes(img7_p)

    def hook5(addr: int, dest: int, name: str, before: str | None = None, link: bool = False) -> None:
        off = addr - B5
        if before is not None:
            assert bytes(img5[off : off + 4]) == asm(before, addr), (name, hex(addr))
        assert img5[off : off + 4] == orig_img5[off : off + 4]
        img5[off : off + 4] = asm(("bl " if link else "b ") + hex(dest), addr)
        syms[name] = addr

    def hook6(addr: int, dest: int, name: str, before: str | None = None, link: bool = False) -> None:
        off = addr - B6
        if before is not None:
            assert bytes(img6[off : off + 4]) == asm(before, addr), (name, hex(addr))
        assert img6[off : off + 4] == orig_img6[off : off + 4]
        img6[off : off + 4] = asm(("bl " if link else "b ") + hex(dest), addr)
        syms[name] = addr

    # 3. IMG5 hwlut_get_count (0x011bf598, 0x20 B) -> 4 + min(CUSTOM_LUT_COUNT, 10)
    # 3a. Setting availability hook: make film-bracket values 0x438/0x439/0x43a accept custom
    #     film keys 25..36.  Stock 0x1142e64 only knows stock values, which makes 0x116b6b8 fall
    #     back to "no default" and never refresh the UI cache 0x1a70598+k (menu mirror 0x1f3adc0).
    avail_438 = stub5("avail_438", """
        movw  ip, #0x438
        cmp   r1, ip
        beq   av_chk
        movw  ip, #0x439
        cmp   r1, ip
        beq   av_chk
        movw  ip, #0x43a
        cmp   r1, ip
        bne   av_stock
      av_chk:
        sub   ip, r2, #25
        cmp   ip, #11
        bhi   av_stock
        mov   r0, #1
        bx    lr
      av_stock:
        push  {fp, lr}
        add   fp, sp, #4
        bl    0x01142E64
        pop   {fp, pc}
    """)
    hook5(0x0102_55A8, avail_438, "hook_avail_438", "push {fp, lr}")
    get_count_code = pad_nop(asm(f"""
        {load_imm('r3', CUSTOM_LUT_COUNT_VA)}
        ldr   r0, [r3]
        cmp   r0, #10
        movhi r0, #10
        add   r0, r0, #4
        bx    lr
    """, sd.HWLUT_GET_COUNT_VA), 0x20)
    img5[sd.HWLUT_GET_COUNT_VA - B5 : sd.HWLUT_GET_COUNT_VA - B5 + 0x20] = get_count_code
    syms["hwlut_get_count"] = sd.HWLUT_GET_COUNT_VA

    # 4. IMG5 hwlut_get_ptr (0x011bf554, 0x44 B): inline fast path (IDs 0..3) + 44 B SD tail in IMG5 cave
    ptr_store_va = sd.HWLUT_GET_PTR_VA + 0x2C
    ptr_ret0_va = sd.HWLUT_GET_PTR_VA + 0x3C
    hwlut_get_ptr_va = stub5("hwlut_get_ptr_stub", f"""
        {load_imm('ip', CUSTOM_LUT_COUNT_VA)}
        ldr    ip, [ip]
        cmp    ip, #10
        movhi  ip, #10
        add    ip, ip, #4
        cmp    r1, ip
        bhs    {ptr_ret0_va:#x}
        sub    r1, r1, #4
        mov    r3, #{SD_LUT_POOL_VA:#x}
        b      {ptr_store_va:#x}
    """)
    syms["hwlut_get_ptr_stub"] = hwlut_get_ptr_va
    ptr_patch = asm(f"""
        cmp    r0, #0
        beq    ret0
        cmp    r1, #2
        movwlo r3, #{sd.STOCK_LUT0_VA & 0xFFFF}
        movtlo r3, #{sd.STOCK_LUT0_VA >> 16}
        blo    store
        cmp    r1, #4
        sublo  r1, r1, #2
        movwlo r3, #{SLOT_A_BASE & 0xFFFF}
        movtlo r3, #{SLOT_A_BASE >> 16}
        bhs    {hwlut_get_ptr_va:#x}
      store:
        add    r3, r3, r1, lsl #15
        str    r3, [r0]
        mov    r0, #1
        bx     lr
      ret0:
        mov    r0, #0
        bx     lr
    """, sd.HWLUT_GET_PTR_VA)
    assert len(ptr_patch) == 0x44, len(ptr_patch)
    img5[sd.HWLUT_GET_PTR_VA - B5 : sd.HWLUT_GET_PTR_VA - B5 + 0x44] = ptr_patch

    # 4b. Slot 3 PrFILE2 exFAT pure-RAM fixes (applied at boot by hyb2_verify_patch):
    #     - Force 2-sector contiguous scratch buffer (use_scratch=1) on both read-only count=2 exFAT
    #       directory readers (0x00e389d0 & 0x00e3af48) so entries straddling 512B cache-block
    #       boundaries are never truncated/dropped.
    #     - Preserve 3-char ASCII [0-9A-Za-z_-] prefix + '~' + 4 hex hash digits (e.g. 01_~7D62.ub~)
    #       in 0x00e35c90 for >8-char stems so numbered 01_..10_ LUTs keep strict sort order on exFAT.
    exfat_short_prefix_va = stub5("exfat_short_prefix_stub", f"""
        mov     r3, #2
        mov     ip, #6
      esp_l:
        ldrh    r0, [r7, ip]
        cmp     r0, #'_'
        cmpne   r0, #'-'
        beq     esp_n
        sub     r1, r0, #'0'
        cmp     r1, #9
        orrhi   r1, r0, #0x20
        subhi   r1, r1, #'a'
        cmphi   r1, #25
        movhi   r3, #0
      esp_n:
        subs    ip, ip, #2
        bne     esp_l
        mov     r0, #0x7e
        add     r1, sb, r3
        strb    r0, [r1, #1]
        add     r0, r1, #2
        sub     r1, fp, #0x2e
        add     r1, r1, r3
        rsb     r2, r3, #6
        bl      {r7.SLOT3_MEMCPY_VA:#x}
        b       {r7.SLOT3_EXFAT_SHORT_RESUME_VA:#x}
    """)
    syms["exfat_short_prefix_stub"] = exfat_short_prefix_va

    img3 = bytearray(patched[3])
    s3_scan_off = r7.SLOT3_EXFAT_SCAN_SCRATCH_VA - r7.B3
    assert bytes(img3[s3_scan_off : s3_scan_off + 4]) == asm(
        "ldr r3, [fp, #-0x8c]", r7.SLOT3_EXFAT_SCAN_SCRATCH_VA
    )
    img3[s3_scan_off : s3_scan_off + 4] = asm("mov r3, #1", r7.SLOT3_EXFAT_SCAN_SCRATCH_VA)
    syms["slot3_exfat_scan_scratch"] = r7.SLOT3_EXFAT_SCAN_SCRATCH_VA

    s3_attr_off = r7.SLOT3_EXFAT_ATTR_SCRATCH_VA - r7.B3
    assert bytes(img3[s3_attr_off : s3_attr_off + 4]) == asm(
        "mov r3, #0", r7.SLOT3_EXFAT_ATTR_SCRATCH_VA
    )
    img3[s3_attr_off : s3_attr_off + 4] = asm("mov r3, #1", r7.SLOT3_EXFAT_ATTR_SCRATCH_VA)
    syms["slot3_exfat_attr_scratch"] = r7.SLOT3_EXFAT_ATTR_SCRATCH_VA

    s3_hash_off = r7.SLOT3_EXFAT_SHORT_HASH_VA - r7.B3
    assert bytes(img3[s3_hash_off : s3_hash_off + 24]) == asm(f"""
        mov     r2, #6
        sub     r1, fp, #0x2e
        add     r0, sb, #2
        bl      {r7.SLOT3_MEMCPY_VA:#x}
        mov     r3, #0x7e
        strb    r3, [sb, #1]
    """, r7.SLOT3_EXFAT_SHORT_HASH_VA)
    img3[s3_hash_off : s3_hash_off + 4] = asm(
        f"b {exfat_short_prefix_va:#x}", r7.SLOT3_EXFAT_SHORT_HASH_VA
    )
    syms["slot3_exfat_short_hash"] = r7.SLOT3_EXFAT_SHORT_HASH_VA
    patched[3] = bytes(img3)

    # 5. IMG5 SEND_EVENT_VA (0x0114491c): event 0x31 -> Still (0x42d/0x42f) or Movie (0x430/0x433)
    #    Body lives in SLOT_A (see 1f) to keep the tiny IMG5 code caves free.
    hook5(sd.SEND_EVENT_VA, set_event_va, "hook_send_event", "push {r4, r5, r6, r7, fp, lr}")

    # 5b. Hook the stock custom-setting library copy routine (0x0113D9B4: src_lib=r0, dst_lib=r1)
    #     plus bank-switch (0x01FA7938) and IMG5 boot-restore (0x01169E18) sites so C1..C7 carry
    #     their custom LUT slot selection across save/apply/copy/reset/switch/reboot.
    hook5(0x0113D9B4, rec_sync_va, "hook_rec_sync", "push {r4, r5, r6, r7, r8, sb, sl, fp, lr}")
    hook6(0x01FA7938, lib_switch_sync_va, "hook_lib_switch_sync", "mov r1, #0", link=True)
    hook5(0x01169E18, boot_lib_sync_va, "hook_boot_lib_sync", "strb r0, [r6, #0x803]", link=True)

    # 5c. Aspect 0/4/5: runtime normalizers pass 0..5 through (was 1/2/3 only) and the two
    #     flash-image writers clamp the staged copies to 2 (16:9); see 1g.  The old RAM-shadow
    #     seal hooks (0x01278410 / 0x0127B62C entry) are intentionally NOT installed anymore.
    hook5(0x012785E8, norm219_va, "hook_norm219", "cmp r0, #2")
    hook5(0x0127B7A4, norm219_b_va, "hook_norm219_b", "cmp r0, #2")
    hook5(0x010B2E68, snap219_va, "hook_snap219", "str fp, [sp, #-4]!")
    hook5(0x0127B650, stage_clamp_va, "hook_stage_clamp", "mov r2, #0x32", link=True)
    hook5(0x01278358, base_img_clamp_va, "hook_base_img_clamp", "sub r4, r4, #4", link=True)

    # 6. Shared IMG6 helpers (get_active_slot, call_maybe_load_sd, subst_slot)
    #    Playback/RAW Conversion detection uses explicit IN_RAW_DEV_VA (0x00e8_7fe0),
    #    set by raw_dev_enter / raw_dev_set and cleared on Live View / Shoot menu events.
    get_active_slot = stub6("get_active_slot", f"""
        push   {{r0, r1}}
        {load_imm('r1', r7.CTRL_BASE_VA)}
        ldr    r0, [r1, #32]
        cmp    r0, #0
        ldrne  ip, [r1, #8]
        bne    gas_clamp
        {load_imm('r0', r7.MODE_FLAG_VA)}
        ldrb   r0, [r0]
        cmp    r0, #0x2d
        ldreq  ip, [r1, #4]
        ldrne  ip, [r1, #0]
      gas_clamp:
        ldr    r0, [r1, #12]
        cmp    r0, #10
        movhi  r0, #10
        add    r0, r0, #2
        cmp    ip, r0
        movhi  ip, #0
        pop    {{r0, r1}}
        bx     lr
    """)
    syms["get_active_slot"] = get_active_slot

    call_maybe_load_sd = stub6("call_maybe_load_sd", f"""
        {load_imm('ip', SD_LOAD_STATE_VA)}
        ldr    ip, [ip]
        cmp    ip, #0
        bxne   lr
        push   {{r0, r1, r2, r3, ip, lr}}
        {load_imm('ip', r7.SD_LOADER_CAVE_VA)}
        blx    ip
        pop    {{r0, r1, r2, r3, ip, pc}}
    """)
    syms["call_maybe_load_sd"] = call_maybe_load_sd

    subst_slot = stub6("subst_slot", f"""
        cmp    r0, r2
        bxne   lr
        push   {{r2}}
        ldr    ip, [r1]
        {load_imm('r2', CUSTOM_LUT_COUNT_VA)}
        ldr    r2, [r2]
        cmp    r2, #10
        movhi  r2, #10
        add    r2, r2, #1
        sub    ip, ip, #1
        cmp    ip, r2
        addls  r0, r3, ip
        addls  r0, r0, #1
        pop    {{r2}}
        bx     lr
    """)
    syms["subst_slot"] = subst_slot

    # 7. X-M5 donor B2 hooks
    b2_loader = stub6("b2_donor_curve", f"""
        cmp r2, #0
        bxeq lr
        cmp r1, #3
        movhi r1, #0
        cmp r0, #255
        movhi r0, #0
        {load_imm('ip', idx)}
        add ip, ip, r1, lsl #9
        add ip, ip, r0, lsl #1
        ldrh r3, [ip]
        add r3, r3, r3, lsl #2
        {load_imm('ip', bodies)}
        add ip, ip, r3, lsl #4
        mov r0, #40
      next:
        ldrh r3, [ip], #2
        strh r3, [r2], #2
        subs r0, r0, #1
        bne next
        sub r1, r2, #2
        bx lr
    """)
    b2_profile = stub6("b2_profile", f"""
        ldrb ip, [r1, #2]
        sub r3, ip, #35
        cmp r3, #7
        bls manual
        ldrb r3, [r1, #3]
        cmp r3, #3
        movhi r3, #0
        cmp r3, #0
        addne r3, r3, #1
        ldrb ip, [r0, #{B2_CTX_OFF}]
        cmp ip, #0
        beq selected
        cmp r3, #0
        moveq r3, #1
        addne r3, r3, #3
      selected:
        add r3, r3, r3, lsl #2
        lsl r3, r3, #1
        ldrb ip, [r0, #{ID_OFF}]
        cmp ip, #2
        addeq r3, r3, #5
        ldrb ip, [r1]
        add r3, r3, ip
        {load_imm('ip', table_addrs['profiles'])}
        ldrb r0, [ip, r3]
        strb r0, [r2]
        bx lr
      manual:
        sub ip, ip, #1
        ldrb r0, [r1]
        mov r3, #42
        mla r3, r0, r3, ip
        {load_imm('ip', table_addrs['manual_profiles'])}
        ldrb r0, [ip, r3]
        strb r0, [r2]
        bx lr
    """)
    b2_weight = stub6("b2_weights", f"""
        ldrb ip, [r1, #2]
        cmp ip, #0
        beq 0x1febda0
        push {{r4, lr}}
        sub ip, ip, #1
        ldrb r0, [r1]
        mov r4, #42
        mla r0, r4, r0, ip
        {load_imm('ip', table_addrs['manual_weights'])}
        ldrb r0, [ip, r0]
        {load_imm('ip', 0x24EB6FC)}
        and r4, r0, #15
        ldrb r4, [ip, r4]
        strb r4, [r2]
        lsr r0, r0, #4
        ldrb r0, [ip, r0]
        strb r0, [r3]
        pop {{r4, pc}}
    """)
    b2_subrow = stub6("b2_profile_subrows", f"""
        cmp r0, #0
        moveq r3, #0
        strbeq r3, [r2]
        strbeq r3, [r2, #1]
        bxeq lr
        mov r3, #2
        cmp r1, #16
        bhi col
        mov r3, #0
        cmp r1, #12
        movls r3, #1
        cmp r1, #8
        movls r3, #2
        cmp r1, #4
        movls r3, #3
      col:
        sub r0, r0, #1
        add r0, r3, r0, lsl #2
        {load_imm('ip', table_addrs['subrows'])}
        add ip, ip, r0
        ldrb r3, [ip]
        strb r3, [r2]
        ldrb r3, [ip, #100]
        strb r3, [r2, #1]
        bx lr
    """)
    b2_curve_id = stub6("b2_subrow_id", f"""
        cmp r0, #0
        strbeq r0, [r2]
        bxeq lr
        sub r0, r0, #1
        rsb r0, r0, r0, lsl #3
        add r0, r0, r1
        {load_imm('ip', table_addrs['primary'])}
        ldrb r0, [ip, r0]
        strb r0, [r2]
        bx lr
    """)
    b2_counts = stub6("b2_point_count", f"""
        cmp r0, #0
        strbeq r0, [r2]
        bxeq lr
        ldrb r3, [r1, #3]
        cmp r3, #3
        movhi r3, #0
        mov ip, #175
        mul r3, ip, r3
        sub r0, r0, #1
        rsb r0, r0, r0, lsl #3
        add r0, r0, r3
        ldrb r1, [r1, #1]
        add r0, r0, r1
        {load_imm('ip', table_addrs['counts'])}
        ldrb r0, [ip, r0]
        strb r0, [r2]
        bx lr
    """)

    def clone6(name: str, start: int, end: int, repl: dict[int, int]) -> int:
        lines = []
        for ins in cs.disasm(orig_img6[start - B6 : end - B6], start):
            if ins.mnemonic == "bl":
                tgt = int(ins.op_str.lstrip("#"), 0)
                lines.append(f"bl {repl.get(tgt, tgt):#x}")
            else:
                assert ins.mnemonic not in ("b", "ldr pc"), ins
                lines.append(f"{ins.mnemonic} {ins.op_str}")
        return stub6(name, "\n".join(lines))

    pair1 = clone6("b2_pair1", 0x1FEBECC, 0x1FEBEF8, {0x1FEBDE0: b2_subrow})
    pair2 = clone6("b2_pair2", 0x1FEBEF8, 0x1FEBF2C, {0x1FEB7F0: b2_curve_id})
    pair3 = clone6("b2_pair3", 0x1FEBF2C, 0x1FEBF60, {0x1FEB844: b2_loader})
    b2_main = clone6("b2_main", 0x1FEC144, 0x1FEC274, {
        0x1FEBC3C: b2_profile, 0x1FEBDA0: b2_weight,
        0x1FEBECC: pair1, 0x1FEBEF8: pair2, 0x1FEBF2C: pair3,
        0x1FEBF60: b2_counts,
    })
    b2_gate = stub6("b2_gate", f"""
        ldrb ip, [r0, #0x5a]
        cmp ip, #10
        bne stock
        ldrb ip, [r0, #{ID_OFF}]
        cmp ip, #1
        beq donor
        cmp ip, #2
        bne stock
      donor:
        ldrb ip, [r0, #{FLOG_OFF}]
        cmp ip, #0
        bne stock
        ldrb ip, [r0, #0x4a]
        cmp ip, #24
        bne {b2_main:#x}
      stock:
        push {{r4, r5, r6, r7, r8, fp, lr}}
        b 0x1fec148
    """)
    hook6(0x1FEC144, b2_gate, "hook_b2_gate", "push {r4-r8,fp,lr}")

    # 7b. Film Sim Bracketing film-value -> ISP context mapping (IMG6 0x01fffdcc)
    #     r0 = ctx+0x5a, r1 = film setting value.  Stock jump table maps 25..45 to class 0
    #     (no LUT path).  Custom film keys 25..36 (NN, RA, L1..L10) map directly to:
    #       25/26 -> class 10 (donor NN/RA) with ID_OFF 1/2
    #       27..36 -> class 6 (SD LUT)     with ID_OFF 3..12
    hook6(0x01FF_FDCC, ctx_film_va, "hook_ctx_film", "str fp,[sp,#-4]!")

    # 7b2. Playback INFO trampolines (4 B each in IMG6_a): IMG7 cannot branch to SLOT_A directly
    #      (>32 MB), so route through IMG6.
    res_tramp = stub6("pb_res_tramp", f"b {pb_res_prefix_va:#x}")
    syms["pb_res_tramp"] = res_tramp
    show_res_tramp = stub6("pb_show_res_tramp", f"b {pb_show_res_va:#x}")
    syms["pb_show_res_tramp"] = show_res_tramp
    pb7 = bytearray(patched[7])
    res_off = 0x03A91904 - B7
    assert bytes(pb7[res_off : res_off + 4]) == asm("movw r0, #0xec50", 0x03A91904)
    pb7[res_off : res_off + 4] = asm(f"b {res_tramp:#x}", 0x03A91904)
    # 1i2: force the WxH info line in the four playback-info-bar builders only, keeping the
    # stock still-photo & UI-mode guards from 0x03a919d0..0x03a91a3c.  Do NOT patch 0x03a919d0
    # itself: the two other callers (0x03c63394 / 0x03c65af0, playback touch-button bar) use the
    # same flag to gate the extra "Play" button.
    for site in (0x03AEC4E4, 0x03AF2160, 0x03AF7674, 0x03AFD374):
        off = site - B7
        assert bytes(pb7[off : off + 4]) == asm(f"bl {0x03A919D0:#x}", site), hex(site)
        pb7[off : off + 4] = asm(f"bl {show_res_tramp:#x}", site)
    # touch-button bar call sites must remain stock (Play button gating)
    for site in (0x03C63394, 0x03C65AF0):
        off = site - B7
        assert bytes(pb7[off : off + 4]) == asm(f"bl {0x03A919D0:#x}", site), hex(site)
    patched[7] = bytes(pb7)
    syms["hook_pb_res_prefix"] = 0x03A91904
    syms["hook_pb_show_res"] = 0x03AEC4E4

    # 8. Context initializer & mode-aware producer
    initializer = stub6("initialize", f"""
        strb r3, [r0, #{ID_OFF}]
        str  r3, [r0, #0x4c]
        b    0x1fff8f0
    """)
    hook6(0x1FFF8EC, initializer, "hook_initialize", "str r3,[r0,#0x4c]")

    producer = stub6("produce", f"""
        movw ip, #0x0310
        movt ip, #0x0200
        cmp  lr, ip
        bne  pr_chk
        {load_imm('ip', IN_RAW_DEV_VA)}
        mov  r1, #0
        str  r1, [ip]
        str  r1, [ip, #4]
      pr_chk:
        mov  ip, #0
        cmp  r3, #6
        bne  save
        push {{lr}}
        bl   {get_active_slot:#x}
        pop  {{lr}}
        cmp  ip, #1
        cmpne ip, #2
        moveq r3, #10
      save:
        strb ip, [r0, #{ID_OFF - 0x5A}]
        strb r3, [r0]
        b    0x1fffeb4
    """)
    hook6(0x1FFFEB0, producer, "hook_produce", "strb r3,[r0]")

    # 9. Sampled LUT slot selector (bypass sentinel = 0xFF, supports SD slots 3..2+N)
    choose = stub6("sampled_slot", f"""
        ldrb ip, [r4, #0x144]
        cmp  ip, #7
        beq  stock
        ldrb r0, [r4, #0x5a]
        ldrb ip, [r4, #{ID_OFF}]
        cmp  r0, #6
        bne  donor
        cmp  ip, #3
        blo  stock
        push {{r1}}
        {load_imm('r0', CUSTOM_LUT_COUNT_VA)}
        ldr  r0, [r0]
        cmp  r0, #10
        movhi r0, #10
        add  r0, r0, #2
        cmp  ip, r0
        pop  {{r1}}
        bhi  stock
        ldrb r0, [r4, #{FLOG_OFF}]
        cmp  r0, #0
        bne  stock
        ldrb r0, [r4, #0x59]
        cmp  r0, #0
        beq  stock
        bx   lr
      donor:
        cmp  r0, #10
        bne  stock
        cmp  ip, #1
        cmpne ip, #2
        bne  stock
        ldrb r0, [r4, #{FLOG_OFF}]
        cmp  r0, #0
        bne  stock
        ldrb r0, [r4, #0x59]
        cmp  r0, #0
        beq  bypass
        ldrb r0, [r4, #0x4a]
        cmp  r0, #24
        beq  bypass
        ldrb r0, [r4, #0x4b]
        cmp  r0, #0
        bxeq lr
      bypass:
        mov  ip, #0xFF
        bx   lr
      stock:
        mov  ip, #0
        bx   lr
    """)

    route = stub6("route", f"""
        cmp   r0, #0
        bne   keep
        push  {{r0, lr}}
        bl    {choose:#x}
        pop   {{r0, lr}}
        cmp   ip, #0
        addne r5, ip, #1
        cmp   ip, #0xFF
        moveq r5, #0
      keep:
        mov   r6, r5
        bx    lr
    """)
    hook6(sd.ISP_LUT_SITE_VA, route, "hook_lut_ctx", "mov r6,r5", True)

    lut_enable_va = stub6("lut_enable_stub", f"""
        push  {{r0, lr}}
        bl    {choose:#x}
        pop   {{r0, lr}}
        cmp   ip, #0
        movne r0, #1
        cmp   ip, #0xFF
        moveq r0, #0
        pop   {{r4, r5, fp, pc}}
    """)
    syms["lut_enable_stub"] = lut_enable_va
    hook6(sd.ISP_LUT_EN_RET_VA, lut_enable_va, "hook_lut_en", "pop {r4, r5, fp, pc}", False)

    for name, site_va, reg, flag, orig_ins in (
        ("force_lv_lut_en", sd.LV_LUT_EN_SITE_VA, "r3", 0x20, "ldrb r3, [r4, #0x20]"),
        ("force_still_lut_en", sd.STILL_LUT_EN_SITE_VA, "r2", 0x42, "ldrb r2, [r4, #0x42]"),
    ):
        va = stub6(name, f"""
            push  {{r0, lr}}
            bl    {choose:#x}
            pop   {{r0, lr}}
            ldrb  {reg}, [r4, #{flag}]
            cmp   ip, #0
            bxeq  lr
            mov   {reg}, #1
            cmp   ip, #0xFF
            moveq {reg}, #0
            strb  {reg}, [r4, #{flag}]
            bx    lr
        """)
        syms[name] = va
        hook6(site_va, va, "hook_" + name, orig_ins, True)

    # 10. X-M5 donor matrix / RGB / C / AB / NN_pair8 / RA_six_axes / RA_DR hooks
    active = stub6("film", f"""
        ldrb ip, [r0, #{FLOG_OFF}]
        cmp ip, #0
        ldrbeq ip, [r0, #0x5a]
        cmpeq ip, #10
        ldrbeq ip, [r0, #{ID_OFF}]
        movne ip, #3
        sub ip, ip, #1
        cmp ip, #1
        bx lr
    """)

    def check(reg: str) -> str:
        return f"""
        push {{r0, lr}}
        mov r0, {reg}
        bl {active:#x}
        pop {{r0, lr}}
        bhi stock
        """

    matrix = stub6("matrix", f"""
        {check("r5")}
        {load_imm('r0', mat)}
        cmp ip, #1
        addeq r0, r0, #72
        sub r1, fp, #0x64
        mov r2, #18
      copy:
        ldr r3, [r0], #4
        str r3, [r1], #4
        subs r2, r2, #1
        bne copy
        b 0x1ff36ac
      stock:
        ldrb r3, [r5, #{FLOG_OFF}]
        b 0x1ff34e8
    """)
    hook6(0x1FF34E4, matrix, "hook_matrix", "ldrb r3,[r5,#0x136]")

    curve = stub6("rgb_select", f"""
        {check("r4")}
        ldrb r3, [fp, #-0x15]
        sub r3, r3, #35
        cmp r3, #7
        bls stock
        ldrb r3, [r4, #0x4a]
        cmp r3, #24
        beq stock
        cmp ip, #1
        beq ra
        cmp r6, #5
        bhs stock
        mov r3, #22
        strb r3, [r5]
        mov r3, #23
        strb r3, [r5, #1]
        mov r3, #24
        strb r3, [r5, #2]
        b 0x1ff3bf8
      ra:
        mov r3, #1
        strb r3, [r5]
        strb r3, [r5, #1]
        strb r3, [r5, #2]
        b 0x1ff3bf8
      stock:
        ldrb r3, [r4, #{FLOG_OFF}]
        b 0x1ff3bc4
    """)
    hook6(0x1FF3BC0, curve, "hook_rgb_select", "ldrb r3,[r4,#0x136]")

    rgbout = stub6("rgb_out", f"""
        {check("r6")}
        cmp ip, #0
        bne stock
        ldrb ip, [r0]
        cmp ip, #22
        bne stock
        {load_imm("r1", rgb_addr)}
        mov r0, #196
      copy:
        ldrb r3, [r1], #1
        strb r3, [r2], #1
        subs r0, r0, #1
        bne copy
        bx lr
      stock:
        b 0x1ff31e4
    """)
    hook6(0x1FF4068, rgbout, "hook_rgb_out", "bl 0x1ff31e4", True)

    csel = stub6("c_selector", f"""
        {check("r4")}
        cmp ip, #0
        moveq r0, #10
        movne r0, #14
        strb r0, [r5]
        pop {{r4, r5, fp, pc}}
      stock:
        ldr r0, [r3, r2, lsl #2]
        b 0x1fed3e4
    """)
    hook6(0x1FED3E0, csel, "hook_c_select", "ldr r0,[r3,r2,lsl #2]")

    cout = stub6("c_coefficients", f"""
        {check("r5")}
        mov r2, #9
        add r2, r2, ip, lsl #2
        cmp r1, r2
        bne stock
        {load_imm('r1', c_data)}
        add r1, r1, ip, lsl #5
        mov r2, #32
        b 0x128c2cc
      stock:
        b 0x1fed3f0
    """)
    hook6(0x1FED564, cout, "hook_c_data", "bl 0x1fed3f0", True)

    cscale = stub6("c_scale", f"""
        {check("r5")}
        ldrb ip, [r5, #0x4a]
        cmp ip, #40
        bne stock
        mov ip, #64
        strb ip, [r0]
        bx lr
      stock:
        b 0x1fed4c8
    """)
    hook6(0x1FED904, cscale, "hook_c_scale", "bl 0x1fed4c8", True)

    ab = stub6("ab", f"""
        {check("r5")}
        {load_imm('r0', ab_data)}
        cmp ip, #0
        addne r0, r0, #24
        sub r1, fp, #0x2c
        mov r2, #6
      copy:
        ldr r3, [r0], #4
        str r3, [r1], #4
        subs r2, r2, #1
        bne copy
        b 0x1fedc88
      stock:
        ldr r0, [r3, r2, lsl #2]
        b 0x1fedc08
    """)
    hook6(0x1FEDC04, ab, "hook_ab", "ldr r0,[r3,r2,lsl #2]")

    nnp = stub6("nn_pair", f"""
        cmp r3, #10
        ldrbeq ip, [r5, #{ID_OFF}]
        cmpeq ip, #1
        ldrbeq ip, [r5, #{FLOG_OFF}]
        cmpeq ip, #0
        bne stock
        {load_imm('r0', nn_raw)}
        sub r1, fp, #0x58
        mov r2, #21
      words:
        ldrh r3, [r0], #2
        strh r3, [r1], #2
        subs r2, r2, #1
        bne words
        sub r1, fp, #0x2c
        mov r2, #6
      small:
        ldrb r3, [r0], #1
        strb r3, [r1], #1
        subs r2, r2, #1
        bne small
        mov r6, #1
        mov r7, #0
        b 0x1fede28
      stock:
        movw r2, #0xbadc
        b 0x1fee510
    """)
    hook6(0x1FEE50C, nnp, "hook_nn_pair", "movw r2,#0xbadc")

    valid = stub6("ra_color", f"""
        ldrb ip, [r4, #{ID_OFF}]
        cmp ip, #2
        ldrbeq ip, [r4, #0x5a]
        cmpeq ip, #10
        ldrbeq ip, [r4, #{FLOG_OFF}]
        cmpeq ip, #0
        ldrbeq ip, [r4, #0x59]
        cmpeq ip, #1
        bxne lr
        ldrb ip, [r4, #0x144]
        cmp ip, #7
        moveq ip, #1
        movne ip, #0
        cmp ip, #0
        bx lr
    """)

    desc = stub6("ra_descriptor", f"""
        push {{r4, lr}}
        mov r4, r0
        bl {valid:#x}
        pop {{r4, lr}}
        bne stock
        ldrb ip, [r0, #0x55]
        ldrb r2, [r0, #0x56]
        cmp ip, #2
        cmpls r2, #2
        bhi stock
        add ip, ip, ip, lsl #1
        add ip, ip, r2
        mov r3, #156
        {load_imm('r2', ra_data)}
        mla r0, ip, r3, r2
        mov r2, #155
      copy:
        ldrb r3, [r0, #1]!
        strb r3, [r1, #1]!
        subs r2, r2, #1
        bne copy
        bx lr
      stock:
        push {{r4, r5, fp, lr}}
        b 0x1ff3040
    """)
    hook6(0x1FF303C, desc, "hook_ra_descriptor", "push {r4,r5,fp,lr}")

    gate = stub6("ra_enable", f"""
        bl {valid:#x}
        moveq r0, #1
        ldrb r3, [r4, #0x144]
        b 0x1ff3144
    """)
    hook6(0x1FF3140, gate, "hook_ra_enable", "ldrb r3,[r4,#0x144]")

    for mode, va, flag, stores, next_pc in (
        ("lv", 0x1FE70D8, 0x21, "strb r3,[r5,#0x3dc]", 0x1FE70E4),
        ("still", 0x1FE73D0, 0x41, "mov r2,r3\nadd r3,r5,#0x1000\nstrb r2,[r3,#0x52e]\nmov r3,r2", 0x1FE73E0),
    ):
        site = stub6("ra_" + mode, f"""
            ldrb r3, [r4, #{flag}]
            cmp r3, #0
            bne keep
            push {{ip, lr}}
            bl {valid:#x}
            pop {{ip, lr}}
            moveq r3, #1
          keep:
            {stores}
            b {next_pc:#x}
        """)
        hook6(va, site, "hook_ra_" + mode, "ldrb " + ("r3" if mode == "lv" else "r2") + f",[r4,#{flag}]")

    tail = stub6("ra_dr_lookup", """
        cmpeq ip, #2
        cmpeq r1, #10
        moveq r1, #0
        b 0x1fec610
    """)
    for name, va, owner in (("lv", 0x1FEC71C, "r4"), ("still", 0x1FF0234, "r5")):
        entry = stub6("ra_dr_" + name, f"""
            ldrb ip, [{owner}, #{FLOG_OFF}]
            cmp ip, #0
            ldrbeq ip, [{owner}, #{ID_OFF}]
            b {tail:#x}
        """)
        hook6(va, entry, "hook_ra_dr_" + name, "bl 0x1fec610", True)

    # 11. Live View 3D LUT + mode-aware same-base refresh hooks
    lv_full_lut_bit = stub6("lv_full_lut_bit", """
        ldrb   r3, [r4, #0x42]
        cmp    r3, #1
        moveq  r3, #0
        ldrbne r3, [r4, #0x14c]
        bx     lr
    """)
    hook6(0x01FE741C, lv_full_lut_bit, "hook_lv_full_lut_bit", "ldrb r3,[r4,#0x14c]", True)

    lv_incr_lut = stub6("lv_incr_lut", f"""
        push  {{r4, r5, lr}}
        mov   r5, r0
        mov   r4, r1
        bl    0x1fff24c
        {load_imm('r2', LAST_LV_SLOT_VA)}
        mov   ip, #0
        str   ip, [r2, #4]
        str   ip, [r2, #8]
        bl    {get_active_slot:#x}
        str   ip, [r2]
        ldrb  r3, [r4, #0x17]
        cmp   r3, #1
        popne {{r4, r5, pc}}
        add   r4, r5, #0x150
        add   r4, r4, #0x384
        mov   r1, r4
        mov   r0, r5
        bl    0x1ff1f28
        mov   r1, r4
        mov   r0, r5
        bl    0x1ff1c58
        ldr   r3, [r5, #0x74]
        orr   r3, r3, #0x400
        str   r3, [r5, #0x74]
        pop   {{r4, r5, pc}}
    """)
    hook6(0x021C826C, lv_incr_lut, "hook_lv_incr_lut", "bl 0x1fff24c", True)

    lv_filmsim_dedup = stub6("lv_filmsim_dedup", f"""
        bne   0x21d35e4
        cmp   r2, #11
        bxne  lr
        push  {{lr}}
        bl    {get_active_slot:#x}
        pop   {{lr}}
        {load_imm('r3', LAST_LV_SLOT_VA)}
        ldr   r3, [r3]
        cmp   ip, r3
        bxeq  lr
        b     0x21d35e4
    """)
    hook6(0x021D35E0, lv_filmsim_dedup, "hook_lv_filmsim_dedup", "bxeq lr", False)

    lv_dirty_check = stub6("lv_dirty_check", f"""
        tst   r3, #4
        bne   0x21da5e0
        movw  r3, #0x559c
        movt  r3, #0x31a
        ldrb  r3, [r3, #0x88]
        cmp   r3, #11
        bxne  lr
        push  {{lr}}
        bl    {get_active_slot:#x}
        pop   {{lr}}
        {load_imm('r3', LAST_LV_SLOT_VA)}
        ldr   r3, [r3]
        cmp   ip, r3
        bxeq  lr
        b     0x21da5e0
    """)
    hook6(0x021DA5D8, lv_dirty_check, "hook_lv_dirty_check", "tst r3,#4", False)

    # 12. Menu legality, getter wrapper, mode-specific & RAW Conv (0x067d) hooks
    legality_core = stub6("legality_core", f"""
        push   {{r4, r5, r6, r7, r8, sb, sl, fp, lr}}
        movw   r2, #0x042d
        cmp    r0, r2
        movwne r2, #0x0430
        cmpne  r0, r2
        moveq  r3, #25
        moveq  ip, #12
        beq    lc_do
        movw   r2, #0x067d
        cmp    r0, r2
        bne    lc_cont
        mov    r3, #18
        mov    ip, #5
      lc_do:
        push   {{r3, ip}}
        bl     {call_maybe_load_sd:#x}
        pop    {{r3, ip}}
        {load_imm('r2', CUSTOM_LUT_COUNT_VA)}
        ldr    r2, [r2]
        cmp    r2, #10
        movhi  r2, #10
        add    r2, r2, #1
        sub    r3, r1, r3
        cmp    r3, r2
        movls  r1, ip
      lc_cont:
        b      {sd.SET_SET_INNER_VA + 4:#x}
    """)
    hook6(sd.SET_SET_INNER_VA, legality_core, "hook_legality_core", "push {r4-r8,sb,sl,fp,lr}")

    # Place getter_hook in SLOT_A (~15.6 MB from IMG6 0x01d98dcc, within +-32 MB ARM B range)
    # and clear PB_BADGE_ACTIVE_VA on 0x042d/0x0430 so Playback -> MENU/OK -> Film Sim menu
    # never leaves stale playback badge redirection active on stock menu icons.
    buf.extend(bytes((-len(buf)) % 8))
    getter_hook_va = SLOT_A_BASE + len(buf)
    getter_hook_code = asm(f"""
        push   {{r4, fp, lr}}
        add    fp, sp, #8
        mov    r4, r0
        movw   r3, #0x042d
        cmp    r0, r3
        movwne r3, #0x0430
        cmpne  r0, r3
        bne    gh_chk_67d
        {load_imm('r2', PB_BADGE_ACTIVE_VA)}
        mov    r3, #0
        str    r3, [r2]
        b      gh_load_sd
      gh_chk_67d:
        movw   r3, #0x067d
        cmp    r0, r3
        bne    gh_inner
      gh_load_sd:
        bl     {call_maybe_load_sd:#x}
      gh_inner:
        bl     {sd.SET_GET_INNER_VA:#x}
        {load_imm('r1', r7.CTRL_BASE_VA)}
        movw   r3, #0x042d
        cmp    r4, r3
        beq    gh_cmn
        movw   r3, #0x0430
        cmp    r4, r3
        addeq  r1, r1, #4
        beq    gh_cmn
        movw   r3, #0x067d
        cmp    r4, r3
        bne    gh_ret
        add    r1, r1, #8
        mov    r2, #5
        mov    r3, #17
        b      gh_sub
      gh_cmn:
        mov    r2, #12
        mov    r3, #24
      gh_sub:
        bl     {subst_slot:#x}
      gh_ret:
        mov    r1, #0
        pop    {{r4, fp, pc}}
    """, getter_hook_va)
    buf.extend(getter_hook_code)
    buf.extend(bytes((-len(buf)) % 64))
    assert SLOT_A_BASE + len(buf) <= r7.SLOT_A_STATIC_CEIL, hex(SLOT_A_BASE + len(buf))
    assert len(buf) <= r7.SLOT_A_MAX
    syms["isp_getter_hook"] = getter_hook_va
    objects.append(["getter_hook", hex(getter_hook_va), len(getter_hook_code)])
    hook6(sd.SET_GET_WRAP_VA, getter_hook_va, "hook_getter_wrap", "push {fp, lr}")

    get_42d_inact = stub6("get_42d_inact", f"""
        {load_imm('r1', ACTIVE_STILL_SLOT_VA)}
        mov  r2, #12
        mov  r3, #24
        bl   {subst_slot:#x}
        str  r0, [fp, #-0x28]
        b    {sd.GET_INNER_EXIT_VA:#x}
    """)
    hook6(r7.GET_42D_INACT_VA, get_42d_inact, "hook_get_42d_inact", "str r0, [fp, #-0x28]")

    get_430_inact = stub6("get_430_inact", f"""
        {load_imm('r1', ACTIVE_MOVIE_SLOT_VA)}
        b    {get_42d_inact + 8:#x}
    """)
    hook6(r7.GET_430_INACT_VA, get_430_inact, "hook_get_430_inact", "str r0, [fp, #-0x28]")

    get_act_ret = stub6("get_act_ret", f"""
        movw   r3, #0x042d
        cmp    r4, r3
        beq    {get_42d_inact:#x}
        movw   r3, #0x0430
        cmp    r4, r3
        beq    {get_430_inact:#x}
        str    r0, [fp, #-0x28]
        b      {sd.GET_INNER_EXIT_VA:#x}
    """)
    hook6(r7.GET_ACT_RET_VA, get_act_ret, "hook_get_act_ret", "str r0, [fp, #-0x28]")

    hook6(r7.GET_42F_STILL_RET_VA, get_42d_inact, "hook_get_42f_ret", "str r0, [fp, #-0x28]")

    get_67d_pns = stub6("get_67d_pns", f"""
        cmp   r3, #6
        bne   0x01fca040
        {load_imm('r1', ACTIVE_RAW_SLOT_VA)}
        ldr   r3, [r1]
        ldr   r2, [r1, #4]
        cmp   r2, #10
        movhi r2, #10
        add   r2, r2, #1
        sub   ip, r3, #1
        cmp   ip, r2
        addls r3, r3, #17
        movhi r3, #5
        str   r3, [fp, #-0x28]
        b     {sd.GET_INNER_EXIT_VA:#x}
    """)
    hook6(r7.GET_67D_PNS_VA, get_67d_pns, "hook_get_67d_pns", "cmp r3, #6")

    ui_get_42d = stub6("ui_get_42d_stub", f"""
        {load_imm('r1', ACTIVE_STILL_SLOT_VA)}
        mov  r2, #12
        mov  r3, #24
        bl   {subst_slot:#x}
        b    {sd.UI_GET_42D_EXIT_VA:#x}
    """)
    syms["ui_get_42d_stub"] = ui_get_42d
    hook6(sd.UI_GET_42D_RET_VA, ui_get_42d, "hook_ui_get_42d", f"b {sd.UI_GET_42D_EXIT_VA:#x}")

    ui_get_generic = stub6("ui_get_generic", f"""
        movw r3, #0x0430
        cmp  r4, r3
        beq  ug_430
        movw r3, #0x067d
        cmp  r4, r3
        bne  {sd.UI_GET_42D_EXIT_VA:#x}
        {load_imm('r1', ACTIVE_RAW_SLOT_VA)}
        mov  r2, #5
        mov  r3, #17
        b    ug_sub
      ug_430:
        {load_imm('r1', ACTIVE_MOVIE_SLOT_VA)}
        mov  r2, #12
        mov  r3, #24
      ug_sub:
        bl   {subst_slot:#x}
        b    {sd.UI_GET_42D_EXIT_VA:#x}
    """)
    hook6(r7.UI_GET_GENERIC_VA, ui_get_generic, "hook_ui_get_generic", f"b {sd.UI_GET_42D_EXIT_VA:#x}")

    raw_dev_set = stub6("raw_dev_set", f"""
        push  {{r2, r3}}
        {load_imm('r3', ACTIVE_RAW_SLOT_VA)}
        mov   ip, #1
        str   ip, [r3, #24]
        ldr   r2, [r3, #4]
        cmp   r2, #10
        movhi r2, #10
        add   r2, r2, #2
        sub   ip, r5, #18
        cmp   ip, r2
        addlo ip, ip, #1
        movhs ip, #0
        str   ip, [r3]
        pop   {{r2, r3}}
        blo   {r7.RAW_DEV_SET_PNS_VA:#x}
        cmp   r5, #0xd
        b     {r7.RAW_DEV_SET_67D_VA + 4:#x}
    """)
    hook6(r7.RAW_DEV_SET_67D_VA, raw_dev_set, "hook_raw_dev_set", "cmp r5, #0xd")

    raw_dev_enter = stub6("raw_dev_enter", f"""
        mov  ip, #0
        {load_imm('r0', ACTIVE_RAW_SLOT_VA)}
        str  ip, [r0]
        mov  ip, #1
        str  ip, [r0, #24]
        mov  r0, #0x9e
        bx   lr
    """)
    for i, site_va in enumerate(r7.RAW_DEV_ENTER_SITES):
        hook6(site_va, raw_dev_enter, f"hook_raw_dev_enter_{i}", "mov r0, #0x9e", True)

    # 13. EXIF FilmMode (0x1401) getter hook: 0x02167ff8 `mov r0, #0x500` -> SLOT_A stub directly
    #     (IMG6 0x2167ff8 -> SLOT_A 0xebb680 is ~19.6 MB, inside ARM B +-32 MB range; the old
    #     12-byte IMG6_b veneer is no longer needed and its space stays free).
    syms["exif_film_hook"] = exif_film_va
    hook6(0x02167FF8, exif_film_va, "hook_exif_filmmode", "mov r0, #0x500")
    # Film Simulation Bracket frames carry the custom film index 27..38 in ctx[0x5c4]; hook the
    # getter entry to report the same custom EXIF FilmMode codes as the single-shot slot path.
    hook6(0x02167EBC, exif_film_bracket_va, "hook_exif_filmmode_bracket", "push {r4, r5, fp, lr}")
    syms["exif_film_bracket_hook"] = exif_film_bracket_va

    # Safety assertions: preserve IMG5 stock 0x012ac220..0x012ac248 & M1B XPan 0x013d9e60..0x013d9efb
    assert img5[0x012A_C220 - B5 : 0x012A_C248 - B5] == orig_img5[0x012A_C220 - B5 : 0x012A_C248 - B5]
    assert img5[0x013D_9E60 - B5 : 0x013D_9EFB - B5] == patched[5][0x013D_9E60 - B5 : 0x013D_9EFB - B5]

    patched[5], patched[6] = bytes(img5), bytes(img6)
    free_bytes = [end - start for start, end, _ in gaps]
    print(f"Code space remaining (IMG6_a, IMG6_b, IMG5_zero, IMG5_dead6, IMG5_dead7): {free_bytes}")
    layout = {
        "data": parts,
        "code": objects,
        "free_code_bytes": free_bytes,
        "donor_base": hex(donor_base),
        "donor_curve_records": 705,
        "unique_donor_curve_bodies": len(pool),
        "sd_loader": sd_info,
    }
    return syms, layout
