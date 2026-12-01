# SPDX-FileCopyrightText: 2026 Nyquis
# SPDX-License-Identifier: Apache-2.0

"""Change-scoped tests for Stockpile's side-cave allocation."""

from __future__ import annotations

import struct

import pytest

import gameplay_patches as gp
import stockpile


def _call_targets(code: bytes, base: int) -> set[int]:
    targets = set()
    for i in range(len(code) - 4):
        if code[i] == 0xE8:
            targets.add(base + i + 5 + struct.unpack_from("<i", code, i + 1)[0])
    return targets


def test_step_hook_records_excess_at_pre():
    base = 0x140100000
    code = stockpile._step_code(
        base,
        0x140200000,  # original SetNextStep
        0x140300000,  # limits table
        0x140500000,  # active flag
        0x140400000,  # excess table
        81,  # last battle item ID
        0x140700000,  # original ItemGetNum
        0x140900000,  # restore-flags helper
    )
    calls = _call_targets(code, base)
    assert 0x140200000 in calls
    assert 0x140700000 in calls
    assert 0x140900000 in calls
    assert 0x140600000 not in calls  # ItemGet is no longer called
    assert 0x140800000 not in calls  # ItemErase is no longer called
    assert bytes.fromhex("81fe51000000") in code  # cmp esi, 81
    assert bytes.fromhex("0fb63c30") in code  # movzx edi, [rax+rsi]
    assert bytes.fromhex("83f818") in code  # cmp eax, END_EVENT


def test_restore_flags_clears_the_marker_bit():
    base = 0x140100000
    code = stockpile._restore_flags(base, 0x140400000, 81, 0x140a00000)
    assert 0x140a00000 in _call_targets(code, base)
    assert bytes.fromhex("f6043280") in code  # test byte [rdx+rsi], 0x80
    assert bytes.fromhex("8024327f") in code  # and byte [rdx+rsi], 0x7F


def test_getnum_hook_subtracts_excess():
    base = 0x140100000
    code = stockpile._getnum_hook(
        base,
        0x140500000,  # active flag
        0x140300000,  # limits table
        0x140400000,  # excess table
        81,
        0x140700000,  # original ItemGetNum
        0x140a00000,  # item manager getter
    )
    calls = _call_targets(code, base)
    assert 0x140700000 in calls
    assert 0x140a00000 in calls
    assert bytes.fromhex("81fb51000000") in code  # cmp ebx, 81
    assert bytes.fromhex("0fb60c1a") in code  # movzx ecx, [rdx+rbx]
    assert bytes.fromhex("83e17f") in code  # and ecx, 0x7F
    assert bytes.fromhex("800c1a80") in code  # or byte [rdx+rbx], 0x80
    assert bytes.fromhex("31c0") in code  # return zero after clearing


def test_cave_va_for_two_element_entry():
    assert stockpile._cave_va([0x503308, 0x5033C4]) == 0x140503D08


def test_cave_va_for_slack_entry():
    entry = [0x1400FC20, 0x1400FDC0, 0x140997400]
    assert stockpile._cave_va(entry) == 0x1549A7020


def test_failed_trial_restores_side_offsets(monkeypatch):
    side = [[0x100, 0x200], [0x300, 0x400, 0x140000000]]

    def fail(data, cave_off, cave_end, orig, side):
        side[0][0] += 16
        side[1][0] += 16
        raise RuntimeError("boom")

    monkeypatch.setattr(stockpile, "_patch_stockpile", fail)
    with pytest.raises(RuntimeError, match="boom"):
        stockpile.patch_stockpile(bytearray(), 0, 0, {}, side)
    assert side[0][0] == 0x100
    assert side[1][0] == 0x300


def test_none_trial_restores_side_offsets(monkeypatch):
    side = [[0x100, 0x200]]

    def none(data, cave_off, cave_end, orig, side):
        side[0][0] += 16

    monkeypatch.setattr(stockpile, "_patch_stockpile", none)
    assert stockpile.patch_stockpile(bytearray(), 0, 0, {}, side) is None
    assert side[0][0] == 0x100


def test_successful_trial_keeps_advanced_offsets(monkeypatch):
    side = [[0x100, 0x200]]

    def ok(data, cave_off, cave_end, orig, side):
        side[0][0] += 16
        return 16

    monkeypatch.setattr(stockpile, "_patch_stockpile", ok)
    assert stockpile.patch_stockpile(bytearray(), 0, 0, {}, side) == 16
    assert side[0][0] == 0x110


def test_put_code_uses_va_delta():
    data = bytearray(b"\xcc" * 0x100)
    caves = [[0, 0x100, 0x140001000]]
    gp.set_cave_references([])
    try:
        dest = gp.put_code(data, caves, lambda a: a.raw("C3"))
    finally:
        gp.set_cave_references([])
    assert dest == 0x140001000
    assert caves[0][0] == 16
    assert data[0] == 0xC3
