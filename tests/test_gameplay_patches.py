# SPDX-FileCopyrightText: 2026 Nyquis
# SPDX-License-Identifier: Apache-2.0

"""Change-scoped tests for gameplay_patches' emitter and AOB guards."""

from __future__ import annotations

import struct

import pytest

import gameplay_patches as gp


def test_asm_jmp_to_next_label_is_zero_displacement():
    a = gp.Asm(0x1000)
    a.raw("90").jmp("end").label("end").raw("C3")
    assert a.build() == b"\x90\xe9\x00\x00\x00\x00\xc3"


def test_asm_call_uses_absolute_va():
    a = gp.Asm(0x1000)
    a.call(0x2000)
    code = a.build()
    assert code[0] == 0xE8
    rel = struct.unpack_from("<i", code, 1)[0]
    assert 0x1000 + 5 + rel == 0x2000


def test_place_writes_code_and_aligns_to_16():
    data = bytearray(b"\xcc" * 32)
    nxt = gp._place(data, 0, 32, b"\x01\x02\x03")
    assert data[:3] == b"\x01\x02\x03"
    assert data[3] == 0xCC
    assert nxt == 16


def test_place_rejects_a_small_cave():
    with pytest.raises(RuntimeError, match="cave too small"):
        gp._place(bytearray(b"\xcc" * 4), 0, 4, b"\x01" * 8)


def test_place_requires_cc_padding():
    with pytest.raises(AssertionError):
        gp._place(bytearray(8), 0, 8, b"\x01")


def test_jmp_site_writes_relative_jump_and_nops():
    data = bytearray(32)
    site = gp.RDATA_VA - gp.RDATA_RAW  # off(site) == 0
    gp._jmp_site(data, site, 0x140002000, 8)
    assert data[0] == 0xE9
    rel = struct.unpack_from("<i", data, 1)[0]
    assert site + 5 + rel == 0x140002000
    assert data[5:8] == b"\x90\x90\x90"


def test_magatsuhi_guard_refuses_unknown_layout():
    data = bytearray(0xC30000)
    assert gp.patch_magatsuhi(data, [[0, 0]]) is False


def _magatsuhi_blob():
    data = bytearray(0xC30000)
    thunk = gp.off(gp.SETNEXTSTEP_THUNKS[0])
    data[thunk : thunk + 5] = gp.SETNEXTSTEP_ORIG
    data[:0x800] = b"\xcc" * 0x800
    caves = [[0, 0x800, gp.RDATA_VA - gp.RDATA_RAW]]
    return data, caves, gp.va(0)


def test_magatsuhi_chain_mode_stores_the_actor_and_gauge_array():
    data, caves, base = _magatsuhi_blob()
    assert gp.patch_magatsuhi(data, caves, chain=True) is True
    code = bytes(data[:0x800])
    targets = set()
    for pos in range(len(code) - 7):
        for lead in (
            b"\x48\x39\x1d",
            b"\x48\x39\x15",
            b"\x48\x89\x1d",
            b"\x48\x89\x15",
        ):
            if code.startswith(lead, pos):
                disp = struct.unpack_from("<i", code, pos + 3)[0]
                targets.add(base + pos + 7 + disp)
    assert targets == {gp.MAGATSUHI_ACTOR, gp.MAGATSUHI_ARRAY}


def test_magatsuhi_battle_mode_has_no_chain_check():
    data, caves, _base = _magatsuhi_blob()
    assert gp.patch_magatsuhi(data, caves) is True
    code = bytes(data[:0x800])
    assert not any(lead in code for lead in (b"\x48\x39\x1d", b"\x48\x89\x1d"))


def test_refill_guard_refuses_unknown_layout():
    data = bytearray(0xC30000)
    assert gp.patch_refill(data, 0, 0) is None


def test_party_refresh_arms_the_pending_flag(monkeypatch):
    monkeypatch.setattr(gp, "REFRESH_PENDING", 0x90)
    data = bytearray(b"\xcc" * 0x100)
    gp.set_cave_references([])
    try:
        gp.patch_party_refresh(data, [[0, 0x100, 0]])
    finally:
        gp.set_cave_references([])
    assert bytes.fromhex("b078") in data[:64]  # mov al, REFRESH_DELAY
    assert bytes.fromhex("83f81f") in data[:64]  # cmp eax, FINISH_WAIT


def test_refresh_field_tick_chains_the_original_and_calls_cure(monkeypatch):
    import autosave

    monkeypatch.setattr(gp, "REFRESH_PENDING", 0x90)
    import code_caves

    data = bytearray(b"\xcc" * 0x100)
    data[0x20] = 0xE8
    struct.pack_into("<i", data, 0x21, 0x30 - (0x20 + 5))  # prev = 0x30
    monkeypatch.setattr(gp, "off", lambda value: value)
    monkeypatch.setattr(code_caves, "off", lambda value: value)
    monkeypatch.setattr(autosave, "FIELD_TICK_SITE", 0x20)
    gp.set_cave_references([])
    try:
        dest = gp.patch_refresh_field_tick(data, [[0x40, 0x100, 0]], 0x80)
    finally:
        gp.set_cave_references([])
    assert data[0x20] == 0xE8
    assert 0x20 + 5 + struct.unpack_from("<i", data, 0x21)[0] == dest
    code = bytes(data[0x40 : dest + 64])
    targets = {
        0x40 + i + 5 + struct.unpack_from("<i", code, i + 1)[0]
        for i in range(len(code) - 4)
        if code[i] == 0xE8
    }
    assert 0x30 in targets
    assert 0x80 in targets


def test_refill_precomputed_ids_skip_the_usebattle_scan():
    base = 0x140002000
    code = gp._refill_step(None, False, 0x140001000)(gp.Asm(base)).build()
    targets = set()
    for index in range(len(code) - 4):
        if code[index] == 0xE8:
            target = base + index + 5 + struct.unpack_from("<i", code, index + 1)[0]
            targets.add(target)
    assert gp.ITEM_IS_USEBATTLE not in targets
    assert gp.ITEM_IS_GOTTEN in targets
    assert gp.ITEM_GET_MAX in targets
    assert gp.ITEM_GET_NUM in targets
    assert gp.ITEM_GET in targets
    assert bytes.fromhex("0fb633") in code  # movzx esi, byte [rbx]


def test_jump_guard_refuses_unknown_layout():
    data = bytearray(0xB00000)
    assert gp.patch_jump(data, 0, 0) is None
