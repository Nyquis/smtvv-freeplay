# Reverse-engineering notes

Findings behind the executable patches: hook maps, offsets, design history and
measured budgets. Interface and install instructions live in `README.md` and
`INSTALL.md`; the development workflow lives in `DEVELOPMENT.md`. This file is
the record of *why* the implementations look the way they do.

Addresses are VAs for `SMT5V-Win64-Shipping.exe` as analysed at v5.33.0. Every
one is re-resolved at install time through `signatures.py` or an AOB guard, so a
game update fails the guard instead of patching the wrong code.

## Item manager and Stockpile

### ItemTable

`Project/Content/.../ItemTable` (data pak `pakchunk0`, section 0). 100-byte
rows, row `N-1` holds item `N`.

| Offset | Field |
| --- | --- |
| `+0x00` | item ID (`i32`) |
| `+0x3A` | carry limit (`u8`) |
| `+0x3D` | nonzero when usable in battle (`u8`) |

`stockpile.battle_item_limits()` reads these rows at install time and keeps
every battle-usable item whose limit is below 99. On the analysed build that is
61 items out of use items 1-135.

### Item helpers

| VA | Function |
| --- | --- |
| `0x140ACE9A0` | `ItemGet(id, count)` — adds |
| `0x140ACF220` | `ItemGetMaxNum(id)` — carry limit |
| `0x140ACF4F0` | `ItemGetNum(id)` — current count |
| `0x140ACF6F0` | `ItemIsGotten(id)` — count > 0 |
| `0x140ACF7C0` | `ItemIsUseBattle(id)` |
| `0x140ACE740` | `ItemErase` entry thunk |
| `0x140B253B0` | `GetItemManager()` — returns the inventory manager |

Each of the first five is a 5-byte `E9` thunk into the protected body, so a
hook can read the original target as `site + 5 + rel32`.

### Inventory manager layout

The manager returned by `0x140B253B0` holds the real counts:

| Offset | Field |
| --- | --- |
| `+0x188` | pointer to `u8` counts, indexed by item ID |
| `+0x198` | pointer to `u8` flags, indexed by item ID |

Setting a flag byte's bit `2` marks the item as obtained. Counts are clamped to
99. `stockpile._bulk_restore()` writes both arrays directly, which is why
returning stock does not go through `ItemGet`.

### ItemGetMaxNum hooks

Three entry points exist for the same function, and all three need the override
or the battle menu and the battle logic disagree:

| Site | Kind | Handling |
| --- | --- | --- |
| `0x140ACF220` | native body thunk | 5-byte jump to a cave hook |
| `0x140CCBA60` | Blueprint exec thunk | 5-byte jump to a cave hook |
| `0x140CCA910` | other registered copy | **code bytes must stay**; its slot in the native function table at `0x143279EB0` is repointed at the hook instead |

Patching the code bytes of `0x140CCA910` makes the game exit during startup,
which is why the third one is redirected through the function table.

The body hook also records `ECX` in `STOCK_LAST_ID`, because the Blueprint thunk
does not receive the item ID in a register the body hook can see. The menu code
that fills item list rows lives at `0x147A95A40..0x147A95C00` in unpacked
memory; the body hook compares its caller's return address against that range
and returns the table limit unchanged for those rows, so the camp menu shows
`11/10` while the game's own carry checks see 99.

### Design history

| Step | Commit | Outcome |
| --- | --- | --- |
| Virtual count cap | `336b916`, `23dd0b8` | Failed — see below |
| Physical stash + `ItemGet` restore | v5.33.0 | Correct, but the end-of-battle restore lagged the menu |
| Physical stash + direct bulk writes | `f037cc4` | Shipped behaviour |

The virtual cap reported `ItemGetNum() - excess` and made `ItemIsGotten` false
when the visible count reached zero, leaving the real stack untouched. It was
abandoned because the battle item menu recomputes availability through paths
other than those two functions: rows greyed out inconsistently and count
overrides leaked outside the battle. No small hook set covers every availability
query, so the stock has to be physically absent from the manager during battle.

### Current flow

1. `SetNextStep` is hooked once and dispatches, in order,
   `refill -> stockpile -> magatsuhi -> refresh -> autosave`.
2. `stockpile` at `E_BTL_STEP_PRE` (3) first restores anything a previous battle
   left behind, then for each stocked item reads the real count, records
   `count - limit` in `STOCK_HIDDEN[]`, and calls `ItemErase(id, excess)`.
3. At `>= E_BTL_STEP_END_EVENT` (24) `_bulk_restore()` adds every hidden count
   back in one loop, clamps to 99, sets flag bit 2, clears `STOCK_HIDDEN[]` and
   clears `STOCK_ACTIVE`.
4. `STOCK_ACTIVE` gates only the Blueprint thunk's in-battle limit override.

Leftovers from an interrupted battle are restored at the next PRE, so the loop
is idempotent: a second PRE with an empty `STOCK_HIDDEN[]` costs one pass over
136 zero bytes.

### Open performance item

The battle item menu still hitches while scrolling with Stockpile on. Isolated
by test: Stockpile on with Magatsuhi on is slow; Stockpile off with Magatsuhi on
is smooth. Cave size is not the cause. The remaining suspect is the per-row
`ItemGetMaxNum` work — in particular the trailer that saves `rbx`, calls the
original and re-checks `STOCK_LAST_ID` for every row. A direct-return variant was
tried and reverted: it left 16 bytes in the cave and the Newborn patch no longer
fit.

## Post-Battle Refresh

`PartyAllCure` at `0x140AB94B0` (`PARTY_ALL_CURE_VA`, guarded by
`PARTY_ALL_CURE_ORIG`) walks the party manager, touches party/BST/skill-source
state and resets additional party fields. It is a field routine, not a small
HP/MP setter.

| Revision | Site | Result |
| --- | --- | --- |
| v5.33.0 | direct call at `FINISH_WAIT` (31) inside `SetNextStep` | Worked; full party routine runs during battle teardown |
| `2beeda2` | arm a flag at `FINISH_WAIT`, cure on the first field tick | Froze at the results screen |
| `beab048` | same, but a 120-update countdown and a different pending byte | Works |

Why the first field tick froze: the battle had not finished writing its results
back, and `PartyAllCure` ran against a half-torn-down party. Autosave already
waits for the same reason.

Current implementation:

- `REFRESH_PENDING = 0x1549A9904`, one byte in the Stockpile scratch page.
- `FINISH_WAIT` stores `REFRESH_DELAY` (120) there.
- The movement-tick hook at `autosave.FIELD_TICK_SITE` decrements it, and on
  zero preserves the tick arguments, calls `PartyAllCure`, restores them and
  then calls the previous tick target.
- Calling the previous target last means Autosave (if enabled) saves the healed
  state. Both land on the same frame when both are on; offset the delays
  (cure 100, save 120) if that hitch is visible.

The countdown is a conservative safety delay copied from Autosave, not a
game-state check. A real "results gone, field control active" flag would allow
an immediate cure; it has not been found.

## Code caves

- Main cave: 1487 bytes of `CC` padding found in `.rdata` at `0x140522031`,
  executable, not writable. All feature code shares it, aligned to 16.
- Side caves: up to three further `CC` runs of at least 96 bytes are used for
  the `ItemGetMaxNum` hooks.
- Slack: zero padding in `.rodata`, `.xtext`, `.ecode`, `.xpdata` fills whatever
  the side caves cannot, currently 80 bytes free.
- A candidate cave is rejected if a live rel32 branch or an 8-byte image pointer
  references its first 64 bytes, and placement keeps 16 bytes clear after any
  reference.

Budget with every executable feature enabled:

| Feature | Bytes |
| --- | --- |
| jump | 608 |
| stockpile | 352 |
| miracles | 96 |
| intro | 80 |
| essences | 32 |
| heal | 32 |
| leylines | 32 |
| newborn | 32 |
| magatsuhi, autosave, refresh, shop, masakado, estoma, mimans, compendium | 0 (their code lands in slack/side caves or inside the shared `SetNextStep` dispatcher, and is charged there) |
| **free** | **223 of 1487** |

The shared dispatcher and the refresh field-tick hook are placed with
`put_code`, which prefers the tightest cave that fits, so they may occupy slack
rather than the main cave. `slack free 80` is reported separately for the same
reason.

Space was recovered without runtime cost by using short branches in the
Stockpile step, bulk-restore and refresh-pending paths (`beab048`, 48 bytes).

### Writable scratch

Zeroed bytes in a writable section, checked at install time not to collide with
anything referenced:

| VA | Symbol | Size |
| --- | --- | --- |
| `0x1549A9800` | `REFOCUS_DONE` | 1 |
| `0x1549A9900` | `STOCK_ACTIVE` | 1 |
| `0x1549A9904` | `REFRESH_PENDING` | 1 |
| `0x1549A9908` | `STOCK_LAST_ID` | 4 |
| `0x1549A9910` | `STOCK_HIDDEN` (indexed by item ID) | 136 |
| `0x1549A99A0` | `MAGATSUHI_ACTOR` | 8 |
| `0x1549A99A8` | `MAGATSUHI_ARRAY` | 8 |
| `0x1549A9A08` | `AUTOSAVE_PENDING` | 4 |
| `0x1549A9A0C` | `AUTOSAVE_COUNT` | 4 |
| `0x1549A9A10` | `AUTOSAVE_RESULT` | 1 |
| `0x1549A9A14` | `AUTOSAVE_BUSY` | 1 |
| `0x1549A9A18` | `AUTOSAVE_LOCATION` | 4 |
| `0x1549A9A1C` | `AUTOSAVE_LOCATION_VALID` | 1 |
| `0x1549A9A1D` | `AUTOSAVE_RETRY` | 1 |

`patch_smtvv_freeplay._scratch_regions()` is the authoritative list; `--check`
rejects an install when any of these overlaps a live reference.

## Superjump

`PlayerMovementComponent` hooks:

| Site | Instruction | Hook |
| --- | --- | --- |
| `0x140A6869C` | `Jump()`: `call [rax+570h]` grounded check | mid-air take-off |
| `0x140A6C8C6` | rising arc: `movss xmm3,[rdi+254h]` | hold the arc time |
| `0x140A6BC00` | airborne max speed: `movss xmm0,[rcx+160h]` | `x1.5` |
| `0x140A6A985` | `movss xmm0,[rdi+1BCh]` (InputInterpSpeed) | `x8` in air |
| `0x140A6ADEA` | `mulss xmm0,[rdi+16Ch]` (rotation rate) | `x8` in air |

Component offsets: `+0x1C8` on-ground, `+0x250` jumping, `+0x251` take-off,
`+0x254` jump time, `+0x24C` air time, `+0x241..0x243` `bEnableJump*`,
`+0x258/+0x25C/+0x260` jump base height.

`HOLD_ARC_TIME` is 0.12 s. The rising branch computes the frame's height delta
from `m_JumpTime`, the take-off velocity at `+0x248` and a gravity term at
`+0x244`, then advances `m_JumpTime` by the frame delta. Pinning the time at
0.12 s therefore pins the climb rate instead of letting the arc fall back to
earth.

Input polling reads `GetForegroundWindow`, compares its thread's PID with
`GetCurrentProcessId`, then checks `GetAsyncKeyState(VK_SPACE)` and
`XInputGetState(0).wButtons & (A|B)`. It runs on every arc tick, which is the
main cost.

### Constraints and open quirks

Verified against the analysed build:

- The jump site is `call [rax+570h]` inside `TryJump` (`0x140A68690`). The cave
  replays the call, and on the mid-air path returns `al = 0`, so the original
  code takes its `jz` epilogue (`0x140A6870C`) and leaves the hook's state
  intact. On the ground path it returns the virtual call's own `al = 1`, so the
  original take-off runs unchanged.
- The arc site is only reached when `m_IsJumping` and `m_bTakeoff` are both
  nonzero, and it computes the height delta from `m_JumpTime`. The hook sets
  both flags for a mid-air take-off so that this branch runs.
- `m_bTakeoff` is normally raised by a small helper at `0x140A68720`
  (`if (jumping && !takeoff) { takeoff = 1; jumpTime = 0; }`) once the ground
  take-off becomes airborne. The hook skips it because the character is
  already airborne.
- Stack alignment holds. `TryJump` is `mov rax,rsp; push rbp; push rdi;
  sub rsp,378h` (RSP 0 mod 16 in the body), and the arc function is entered by
  JMP, so the cave's 7 pushes + `sub rsp,0A8h` also leaves RSP 0 mod 16 for its
  IAT calls.
- The arc hook saves ambient `xmm0-5`; `xmm6-15` are nonvolatile across the
  IAT calls.

Known quirks rather than corrections:

- Only `XInputGetState(0)` is queried, and both A and B count as jump, so a
  controller on another index is not seen and holding B keeps the climb going.
- The hook answers the mid-air case itself instead of asking the owner's
  virtual `CanJump` (`[rax+570h]`), so any state that the virtual would refuse
  (scripted sequences, non-standard movement modes) is not consulted.
- The clamp resets `m_AirTime` on every held frame, which keeps the character
  "just took off" for anything that reads air time.

The clamp test runs before the input poll, so only frames whose time can
actually change pay for the four IAT calls. `tests/test_jump.py` pins the
replayed instructions, the two return paths, the airborne gate and the jump
back past each patched site.

## Verification

```pwsh
pixi run test
pixi run patch --game-dir "<install>" --check --stockpile --no-refill `
  --leylines --autosave-slot 1 --magatsuhi-chain --refresh
```

The patcher prints the per-feature cave budget and the signature audit; the
check pass writes nothing. Installer behaviour is covered by
`tests/test_install_e2e.py` against a synthetic PE.
