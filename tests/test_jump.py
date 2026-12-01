# SPDX-FileCopyrightText: 2026 Nyquis
# SPDX-License-Identifier: Apache-2.0

"""Code-shape tests for the Superjump hooks.

The hooks are hand-written machine code, so these check the properties that
would silently break the feature: replayed original instructions, the two
return paths, the airborne gate, and the jump back past the patched bytes.
"""

from __future__ import annotations

import struct

import gameplay_patches as gp


def test_midair_takeoff_replays_the_ground_check_and_returns_zero():
    code = gp._midair_takeoff(0x140A6869C, 0x140522000)
    # sub rsp,28h; call [rax+570h]; add rsp,28h; test al,al
    assert code.startswith(bytes.fromhex("4883ec28ff90700500004883c42884c0"))
    assert code.endswith(bytes.fromhex("31c0c3"))  # fail: xor eax,eax; ret


def test_midair_takeoff_requires_every_jump_flag():
    code = gp._midair_takeoff(0x140A6869C, 0x140522000)
    for flag in gp.JUMP_ENABLE_FLAGS:
        assert bytes.fromhex("80bb" + gp._u32(flag) + "00") in code


def test_midair_takeoff_writes_the_state_a_take_off_needs():
    code = gp._midair_takeoff(0x140A6869C, 0x140522000)
    assert bytes.fromhex("c683" + gp._u32(gp.PM_JUMPING) + "01") in code
    assert bytes.fromhex("c683" + gp._u32(gp.PM_TAKEOFF) + "01") in code
    assert struct.pack("<f", gp.HOLD_ARC_TIME) in code
    for offset in gp.PM_JUMP_BASE:
        assert bytes.fromhex("f30f1183" + gp._u32(offset)) in code


def test_hold_arc_checks_the_clamp_before_polling_input():
    code = gp._hold_arc(0x140A6C8C6, 0x1405220A0)
    load = bytes.fromhex("f30f1087" + gp._u32(gp.PM_JUMP_TIME))
    assert load in code
    # The time test must come first, or every rising frame pays for four IAT
    # calls it cannot use.
    assert code.index(load) < code.index(b"\xff\x15")
    assert bytes.fromhex("0f2f05") in code  # comiss xmm0,[rip+t]


def test_hold_arc_returns_to_the_instruction_after_the_site():
    site = 0x140A6C8C6
    base = 0x1405220A0
    code = gp._hold_arc(site, base)
    at = code.index(gp.ARC_ORIG)
    jmp = at + len(gp.ARC_ORIG)
    assert code[jmp] == 0xE9
    rel = struct.unpack_from("<i", code, jmp + 1)[0]
    assert base + jmp + 5 + rel == site + 8
    assert struct.pack("<f", gp.HOLD_ARC_TIME) in code


def test_hold_arc_restores_every_saved_register():
    code = gp._hold_arc(0x140A6C8C6, 0x1405220A0)
    assert code.startswith(bytes.fromhex("5051524150415141524153"))
    assert bytes.fromhex("4881eca8000000") in code  # sub rsp,0A8h
    assert bytes.fromhex("4881c4a8000000") in code  # add rsp,0A8h
    assert bytes.fromhex("415b415a415941585a5958") in code


def test_air_speed_replays_the_original_then_jumps_past_it():
    site = 0x140A6BC00
    base = 0x140522000
    code = gp._air_speed(site, base)
    assert code.startswith(gp.AIRSPEED_ORIG)
    at = code.index(b"\xe9")
    assert code[at] == 0xE9
    rel = struct.unpack_from("<i", code, at + 1)[0]
    assert base + at + 5 + rel == site + 8


def test_air_control_only_scales_while_airborne():
    for site, original, multiplier in (
        (gp.INTERP_SITE, gp.INTERP_ORIG, gp.AIR_INTERP_MUL),
        (gp.TURN_SITE, gp.TURN_ORIG, gp.AIR_TURN_MUL),
    ):
        code = gp._air_control(site, 0x140522000, original, multiplier)
        assert code.startswith(original)
        # cmp byte [rdi+on-ground], 0; jnz back
        gate = bytes.fromhex("80bf" + gp._u32(gp.PM_ON_GROUND) + "00" + "0f85")
        assert gate in code
        assert struct.pack("<f", multiplier) in code


def _jump_image() -> bytearray:
    data = bytearray(0xC30000)
    for site, original in gp.JUMP_SITES:
        at = gp.off(site)
        data[at : at + len(original)] = original
    data[:0x800] = b"\xcc" * 0x800
    return data


def test_patch_jump_installs_every_hook_and_returns_the_next_offset():
    data = _jump_image()
    gp.set_cave_references([])
    try:
        end = gp.patch_jump(data, 0x100, 0x800)
    finally:
        gp.set_cave_references([])
    assert end is not None
    assert end > 0x100  # next free cave offset, not a VA

    first = gp.va(0x100)
    for site, _original in gp.JUMP_SITES:
        at = gp.off(site)
        expected = 0xE8 if site == gp.JUMP_VCALL_SITE else 0xE9
        assert data[at] == expected
        target = site + 5 + struct.unpack_from("<i", data, at + 1)[0]
        assert first <= target < gp.va(0x800)
        if expected == 0xE8:
            assert target == first
        if expected == 0xE9:
            assert data[at + 5 : at + 8] == b"\x90\x90\x90"


def test_patch_jump_refuses_when_one_site_is_missing():
    data = _jump_image()
    site = gp.JUMP_SITES[-1][0]
    at = gp.off(site)
    data[at : at + 8] = b"\x00" * 8
    assert gp.patch_jump(data, 0x100, 0x800) is None
