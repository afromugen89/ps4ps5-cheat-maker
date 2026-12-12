# Console tests (need the real PS5)

Everything else is covered by the automated tests on the fake PS5. These checks
prove the app against the real console. Run them in order; each says what to send back.

Setup on the PC: install as in the README, then `python -m cheatmaker`.
Setup on the PS5: fw 13.60, load **PS5Debug-NG 1.3.2+**. For C1-C3 have one **PS5 game (PPSA)**
and one **PS4 game (CUSA)** ready. Back up your saves first.

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C1 (spike S1) | Connect and detect | Start a PS5 game. Type the PS5's IP, press Connect. Repeat with a PS4 game (press Refresh after switching). | "Connected" within 5 s; the top line shows the right title, `PPSA…`/`CUSA…`, version, and "PS4 game" for the PS4 one. | The whole top line for both games. Then run `python tools/record_dump.py <PS5 IP> dumps\ps5game --max-mb 16` (and `dumps\ps4game`) and send the two `manifest.json` files (no .bin files needed). |
| C2 | Not reachable | Close PS5Debug-NG (or type a wrong IP), press Connect. | Within 10 s: "Can't reach the PS5. Load PS5Debug-NG…". | Nothing if it passes. |
| C3 (spike S2) | Find, set, freeze | In each game: type your gold/ammo, press Search; spend some, type the new number, Search again, until ≤10 rows. Set it to 99999. Then Freeze ammo and shoot. | First search under 60 s; value changes in the game; frozen value doesn't drop. | How long the first search took in each game, and the match counts after each search. |
| C4 (spike S3) | Lock it | Make "Infinite Health" from a found health value. My cheats → select it → Lock it → Start → take damage within 30 s. Pick Option 1 → Test it → take damage. Allow the Windows Firewall prompt (port 755) if it appears. | One or more options appear; with Test it on, health stops dropping and the game keeps running. | Which option worked, and whether enemies also stopped taking damage. |
| C5 (spike S4) | Save and CheatRunner | Keep it → Save… → Save to PC. Load **ftpsrv**, press Send to PS5. Open CheatRunner (`http://<PS5 IP>:9999`). Restart the game and turn the cheat on in CheatRunner. Do it for the PS5 game and the PS4 game. | CheatRunner lists the file and cheat by name; it works after the restart. | The file name the app made (it uses the version the PS5 reports) and whether CheatRunner picked it up. |
| C6 | Lost connection | Freeze a value, then turn off the PS5's network (or pull the cable). | Within 5 s: "Lost connection to the PS5", every cheat unticked, app still running. | Nothing if it passes. |

If anything fails: press **Copy log** and paste it into the thread.

## Known gaps until these pass

- **"I don't know the number"** works on the fake PS5 only. On the real PS5 it says it isn't ready yet: the
  first unknown-value search must run on the console (architecture Q3), and the wire format for that
  mode needs C3 data first. See `docs/implementation-notes.md`.
- The **game version** comes from PS5Debug-NG's foreground-app command. If 1.3.2 doesn't have it, the app
  falls back to the process list and shows version "unknown"; C1 tells us which.
- The main module is found by the map name `eboot.bin`; otherwise the lowest executable map is used and logged. C1's
  `manifest.json` confirms the real names for PS5 and PS4 games.
- **Bring them over** (notes to a new game version) is checked on the fake PS5 only until
  C21 passes: how long the code read and the class collect take on Returnal (C21a, C21b),
  and whether a real update keeps the hooked instruction findable (C21c).

## C7 Pointer scan (added 2026-11-01)

1. Find health (Float). With its row selected, press **Pointer scan**, keep Levels 3 and
   Max offset 0x1000, press **Find pointers**. Note the time and count (log:
   `action=pointer_level`, `action=pointer_pass`, `action=pointer_scan`).
2. Restart the game, find health again, select its row, open **Pointer scan**, press
   **Re-check with this address**. Expect a smaller list that still leads to health.
3. Repeat the restart + re-check once more, then **Use this pointer**: the row should
   show live health, and Set / Freeze should work.
4. After the next restart, open **Pointer scan** with no row selected and **Use this
   pointer** straight away: health should show without searching.

Pass: at least one pointer survives two restarts. Pointer cheats are live only; they
can't be saved into GoldHEN / CheatRunner files (those hold fixed byte patches).

## C8 Lock it, player only (added 2026-11-01)

1. Find health, make a cheat, Lock it -> Start, take a hit. Tick Advanced to see the
   instructions; for Returnal 03.000.005 the one to pick is `vmovss [r12+2ACh],xmm1`
   (offset 0x277B43F, see Celogamez's file).
2. Pick it, press **Player only...**, then **Collect** and fight for 20 s: get hit and hit
   enemies. Expect a field list with `+0x8: you 0x40048` near the top.
3. Keep the value (e.g. 999), **Test it**, take hits: health stays, enemies still die.
4. **Keep it**, Save, load in CheatRunner after a restart.

Log lines: `action=player_only_collect` (hook, cave, table addresses, objects count).
While collecting, the app briefly hooks the instruction and uses the last 512 bytes of
the game's data area as a table (only if they are zero; cleared afterwards). The small
collecting routine stays in the spare code bytes after unhooking (nothing jumps there
any more; a thread still inside it must not find garbage).

## C9 Cheats that survive a game update (v2, added 2026-11-01)

Part A, any time (reads only, writes nothing to the PS5):

1. Run Returnal 03.000.005, connect, **Open cheat file...** and pick Celogamez's
   `PPSA01285_03.000.005.json` (or any of your own saved files for this version).
2. The app learns a signature for each code line in the background. Check the log for
   `action=learn_signature offset=0x277b43f sig=C4 C1 7A 11 8C 24 AC 02 00 00 ...` and the
   file `%APPDATA%\CheatMaker\signatures\PPSA01285_03.000.005.json`.

Part B, after the next Returnal update (or with any game where you have an older file):

1. Run the new version, open the old file. The warning says "made for version ...", and
   an **Update for this version** button appears.
2. Press it. Expect "Updated N of M cheats for version ...". Cheats it couldn't move are
   listed with the reason.
3. Tick each moved cheat and test it in game, then **Save**. The file is named for the new
   version.

Log lines: `action=read_code`, `action=update_version from=... to=... moved=... failed=...`.
Without Part A's signatures, the app tries each line's original bytes alone (6+ bytes)
and lists those cheats as "found from their original bytes only (test them)".

## C10 Find it again (v3, added 2026-11-02)

Run C4, C7 and C8 first if you can; C10 does not depend on them, but their results
tell us which method to trust first. Use Returnal 03.000.005 (or any game whose value
moves after a restart). Allow the Windows Firewall prompt for port 755.

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C10a | Watch with registers (spike, no UI) | Find health (Decimal), note its address (shown in the Address column). Run `python tools/watch_regs.py <PS5 IP> <address> --seconds 10 --out c10a.json` and play (take a hit). | At least one **reader** is listed, and a line says `r12+offset == address: yes` (or another register). | `c10a.json` and the printed list. |
| C10b | Spare memory stays free | My cheats -> select health -> **Find it next time** -> Start, then keep playing for the whole check, including loading a new biome. For the long version: run it once more with `PROVE_SECONDS` set to 600 (ask in the thread). | "Ready: ... found by the game's code". Log: `action=slot_prove ... writes=0 zero=True`. | The `action=slot_prove` and `action=hook_plan` log lines. |
| C10c | Found again after a restart | After C10b, close the game, start it again, connect. | Within 10 s the status line says "... found again by the game's code"; tick the cheat, press Yes, health changes. No number typed. | The status line and `action=refind` log lines. |
| C10d | Hook loaded by CheatRunner | Save with **Also put the find-it-again hook in the file** ticked, Send to PS5, restart the game, turn the hook on in CheatRunner, then connect. | Found again as in C10c; log says `action=hook_install ... already in the game` (nothing patched twice). | Those log lines. |
| C10e | Fallback: memory search | After a restart and connect, in My cheats tick **Advanced: show details**, then **Find again without the game's code**, and press **Find it again**. | "found again by a memory search" in 3 min or less; time in `action=refind ... seconds=`. | The `action=vtable_scan` and `action=refind` lines. |
| C10f | Freeze across a biome and a death | Tick health (frozen), change biome, die once. | The freeze pauses (log `paused: target not verified`), then resumes within 5 s on the new character (`resumed`); no crash, no wrong value anywhere. | The `action=freeze` and `action=tracker` lines. |
| C10g | A PS4 game (CUSA) | Find a value that moves in a PS4 game, Find it next time, restart, connect. Also note the module base on the top line / log (`base=`). | Found again as in C10c. If the base isn't 0x400000, say so: the class check then uses the longer form (scratch register). | The `action=detect_game` and `action=hook_plan` lines. |
| C10 (AC-14.1) | Full proof | Health (Decimal) and Obolites (8-byte whole number): Find it next time for both, then 3 restarts, 2 biome changes, 1 death. | Both re-found every time; no wrong write. | Copy log. |

What is still unverified on the console (all behind fake-PS5 tests):
- Read-write watchpoints (breaktype 3) and the register block in the 0x4A0 trap
  packet (only RIP was confirmed in C4). C10a checks both.
- Writing the capture routine into the game's code and the 16 bytes into its spare
  data (same path as Lock it / Player only, C4/C8 not passed yet).
- That the end of the game's last data area is really unused (C10b).
- How long the memory search for the object's class takes on Returnal (expect about
  150 s, like the 8-byte search in C3).
- The 5-byte jump over the hooked instruction is written in one PS5Debug-NG write but
  not atomically: a game thread reaching that instruction in the same instant could
  run half-old, half-new bytes. Same risk as Lock it / Player only; watch for crashes
  right when the hook goes in (connect, Find it next time, ticking a cheat).
- That the game's module sits at a fixed base for PS4 (CUSA) games too, and that object
  classes (vtables) are in the module there (C10g).

## C11 Finding hard values (added 2026-11-03)

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C11a | Went up by / Went down by on the console | Find: **I don't know the number** (any game, Decimal). Take a hit you can read the size of (or spend a known amount). Type it in **How much** and press **Went down by**; then gain some and press **Went up by**. | The count drops each time and the real value is still in the list. Log `action=resident_next cmp=decreased by`. If the count goes to 0 every time, the PS5 may compare floats exactly: say so. | The `action=resident_next` lines. |
| C11b | Typed decimals and fraction of max | Pick a value that is a bar. Advanced > **Game stores it as: a fraction (0 to 1) of max**, max 100, type the percent you see, Search. Then type a decimal you see somewhere (e.g. 1.5) with Advanced off. | Both searches finish (the first takes about as long as an unknown search) and keep fewer matches than the same number without decimals. | The `action=scan_first` and `action=scan_next` lines. |
| C11c | Test the hits | Search a number until 2 to 500 matches are left (Returnal health or Obolites found several copies in C3). Save your game. Press **Test the hits**, Write it, answer each question. | It ends with one address; Set on that row changes the game. All other values look normal after the test (no copy left at the test value). | Copy log (`action=test_hits` lines). |

## C12 Scan files (added 2026-11-06)

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C12a | Files after an exact search | Any game. Search a number you see, then **Search again** with the new number after it changes. Press **Scan files**. | The folder has `scan-001.txt` and `scan-002.txt`; each lists hex addresses with the number you searched for. | The two files (or their first lines). |
| C12b | Files after an unknown search | **I don't know the number**, then **Went down**, then **Same**. Note the live list's values. | Three files. The first lists 100,000 addresses and says how many there were in all. In the last file the values match the live list (not the value before the change). The extra time per scan is small (log `action=scan_results n=... secs=...`). | The `action=scan_results` lines; say if any file shows the old value. |

## C13 Faster scanner (added 2026-11-07)

New speed settings in `settings.json` (app data folder): `scan_connections` (default 4:
connections that scan at once; 1 = the old single connection) and `fast_scan` (default
true: ask PS5Debug-NG to read the game's memory in place, `TS_USE_ALIASING` /
`TS_RESCAN_ALIASING`). Reconnect after changing them. C3 baseline: Returnal exact 4-byte
search 101.7 s (2,842 requests), 8-byte search 152.9 s.

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C13a | First search speed | Returnal (or any big game), same spot as C3. Search a 4-byte number, then an 8-byte number. | Both finish with about the same match counts as C3, faster than 101.7 s and 152.9 s. The game keeps running smoothly while it scans. | The `action=scan_stats` lines (requests, seconds, flags, connections). |
| C13b | Settings compared | Close the app, set `"fast_scan": false`, search the same 4-byte number. Then `"scan_connections": 1` (fast_scan back to true), search again. | All three runs find the same count. | The three `action=scan_stats` lines, so we keep the fastest default. |
| C13c | Next search with many matches | Search a common number (thousands of matches), change it in game, search the new number. Then press **Went down** on a list of a few thousand. | The next search takes seconds, not a full re-scan. Went down works on lists up to ~4,000 nearby groups instead of saying "too many". | The `action=scan_stats` / `action=scan_next` lines. |
| C13d | Unknown search narrowing | **I don't know the number**, then **Went down** and **Same** a few times. | Each narrowing is faster than before (compare with an old log if you have one). Counts behave as in C11a. | The `action=resident_next` lines with times. |
| C13e | No crash, no stuck connection | Do C13a twice in a row, cancel one search half way, then use Set and Freeze. | Nothing hangs; PS5Debug-NG doesn't need a restart. | Say if anything stopped answering. |

## C14 Unknown search over decimals and whole numbers (added 2026-11-07)

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C14a | Both kinds at once | Any game. **I don't know the number** with Advanced off. | The count shows decimals and whole numbers. Log `action=multi_type_snapshot counts={'FLOAT': ..., 'INT32': ...}`. Takes up to about twice an old unknown search. The whole-number snapshot is stored in full (no float filter), so it needs more room on the PS5; if it doesn't fit, the log says `action=multi_type_skip` and the search carries on with decimals only. | The `action=multi_type_snapshot` and `action=snapshot` lines. |
| C14b | Narrow to a whole number | Spend some of a whole-number value (gold, ammo). **Went down**, then type the new number and Search. | Only whole numbers are left, the real value is in the list, and Set changes it in game. | The `action=scan_next ... types=` lines. |
| C14c | Narrow to a bar | Start again; take damage on a health bar; **Went down**, **Same**, **Went down**. | The bar is still found (decimals), as before this change. | The `action=scan_next` lines. |

## C15 Percent search and groups (added 2026-11-07)

Spec: docs/spec-health-finding.md. Save your game first. Copy the log after each test.

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C15a | Percent from a full bar (Returnal) | Full health. Press **It's full now**. Take a hit, open the pause screen, type the health % it shows (`65%`), **Search**. Repeat with a second hit. Time it from the first press. | Health is listed as one row marked **likely real** (`0x...B0` health or `0x...A0` its fraction) in 4 scans or fewer and under 3 minutes (baseline: 12 scans, 59 matches, no groups). | Number of scans, minutes, the `action=scan_percent_pc` and `action=groups` lines, and the scan files' **Stored as** column. |
| C15b | Typed percent first | **Start over**. Type the pause-screen percent (`40%`) with Advanced off and press **Search**, then type the next percent after a hit. | Both finish; the log shows one `action=scan_part` line per way (percent, fraction, x10 for decimals; percent and x10 for whole numbers). Say how long the first search took and how many `INT32:x10` matches it kept: if that part is slow it can be dropped. | The `action=scan_percent` and `action=scan_part` lines. |
| C15c | Not out of 100, and the PC limit | Any game with a value whose max isn't 100 (shield 1,700, health 250). **It's full now**, lower it, type the % it shows or press **About 50%**. Note when the hint says "Too many to check by percent yet". | The value is found. Also tells us how long the PC check takes: log `action=scan_percent_pc ... checked=N` and its time, so we can set the `percent_pc_limit` default (now 20,000). | Those log lines with times, and whether a PC check over ~10,000 matches took more than 10 s. |
| C15d | Snapshot rows are last-scan values (C12b) | During C15a after a **Went down**, compare a scan file's values with the live list. | The file's values are the values when the scan ran (not the value before the change). The Full chain depends on this. | Say if any value is the old one. |
| C15e | A noted percent keeps everything on the PS5 | **Start over**, press **It's full now** (many matches), then type `100%` without changing anything. | The hint says the % was noted and the match count is the same as before (a range compare from -inf to inf keeps every decimal but NaN). | The count before and after, and the `action=resident_next` and `action=scan_percent_noted` lines. |

## C16 Groups show as soon as the list does (added 2026-11-10)

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C16a | Health groups at once (Returnal) | Set **Show up to** to 100. **It's full now**, then take hits and press **Went down** (or type the pause-screen %) until the list shows (about 30 to 70 matches). | The first time the list shows, health is already folded into a group (health / 100, its fraction, the percent and the raw value together), with no extra Same / Went down scans. Baseline: scans 56 to 60 showed 73 rows, no groups. | Number of scans, and the `action=scan_results n=... secs=...` and `action=groups` lines. |
| C16b | When it can't group yet | **Start over**, search a typed number that finds 11 to 100 matches at once. | The hint says how many more changes it needs (not "Found it!"); **Same** doesn't lower that; after that many changes and searches the groups show. | Say if the hint and the list ever disagree. |

## C17 Check which is real (added 2026-11-11)

Spec: docs/spec-real-check.md. Save your game first. Keep playing (not paused) while it runs.

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C17a | Real health in a group (Returnal) | Find health as in C16a until it's grouped. Press **Check which is real** and keep still for ~10 s. | A health address (`health / 100` or the fraction, not a HUD copy like `...5C10`) is marked **checked: real** at the top, with copies that followed it. Health on screen dips for a moment, then is back where it was. Freeze on that row keeps health up. | The hint text, the `action=check_real_start` and `action=real_check` lines, and which rows got which mark. |
| C17b | Nothing breaks | Run C17a twice, then press **Cancel** half way through a third run. | The game doesn't crash or freeze; health is back to its own value each time; Cancel stops within a couple of seconds. | Say if health ever stayed at the test value (about 3/4 of what it was). |
| C17c | A plain value (any game) | Gold or ammo: search the number until 2 to 10 rows are listed (before groups show). Press **Check which is real**. | The row the game really uses is marked **checked: real** or **kept the test value**; HUD copies are marked **copy**. Gold is back to what it was. | The marks per row and the log lines. |
| C17d | Settle time | If C17a marks the real one as **copy**, or a HUD copy as **kept**: tell us. | | The log lines; we may need a longer wait than 1 s for that game. |

## C18 Make it work (added 2026-11-11)

Spec: docs/spec-cheat-builder.md, design: docs/architecture-cheat-builder.md. Save your
game first: a fix that doesn't work may make the game restart. After each test, send the
log lines starting `action=build_` (start, writer, try, judge, try_result, rollback,
result, crash_mark) and `action=build_alive` if there are any.

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C18a | Alive checks (Returnal and one simple game) | In each game: make a session cheat on a value, **Make it work...**, **Never goes down**, Start, take a hit. During the 20 s test: (1) play normally; (2) on a second run, pause the game for 10 s; (3) on a third run, press the PS button and open the home screen for 5 s. | (1) never logs `action=build_alive`; (2) pausing doesn't count as "stopped responding"; (3) leaving the game is caught within 2 s ("The game stopped responding with fix N. Put back."), the jump is put back, and the game runs on when you go back to it. | Answers to two open design questions: **A1** whether a read of the game's memory ever takes over 2 s while the game is fine (the `slow_read=` lines), and whether an access watchpoint on the value would be a better third check (say if the game ever froze without the reads failing); **A2** whether reading faster (every 100 ms instead of 250 ms) would be OK: say whether the game stutters during a test, and send the `samples=` number from the `action=build_judge` lines (about 80 for a 20 s test means the reads keep up; much fewer means they are already slower than 250 ms). Also whether `foreground_app` worked or the process list was used (`game_not_in_front` / `game_gone` lines). |
| C18b | Returnal health, Never goes down + Only me | Find health until it's grouped. **Make it work...** on the health row, **Never goes down**, tick **Only me**, Start. Take a hit within 30 s. During Collect, get hit *and* hit enemies. Keep playing through the tests. | Passes within 6 fixes; enemies still die; no crash; health stays up. Note whether the health *fraction* (the second value) also held: if not, that's the "second address" case not built yet. Restart the game, load the saved file in CheatRunner: health still holds; say whether **Works after restart?** said Yes or Check after restart. | The `action=build_` lines, how many fixes it tried, the Advanced list (skipped writers and reasons), and the restart result. |
| C18c | A simple game, money | Any game where money is one plain value. **Make it work...** on it, **Never goes down**, Start, spend money. | One test, then Done, within 60 s from Start. Spending no longer lowers money; picking up money still raises it. | Time from Start to Done, and the log lines. |
| C18d | Always full, whole number | A whole-number value (ammo, lives). Fill it up, **Make it work...**, **Always full**, check the Full box shows the full number, Start, use some. Then change the value in **My cheats** and use some again. | The value jumps back to Full after every use, and to the new number after editing it in My cheats. | The log lines and the value you typed in My cheats. |
| C18e | Half damage, decimal | A decimal health (or a bar). **Make it work...**, **Half damage**, Start, take several hits of the same kind. | Each hit takes about half of what it took before (note two hits before and two after). The test passes. | The four health readings, and the `action=build_judge` lines. |

If a fix crashes the game: restart the game, Connect again, and send the hint the app
shows ("Fix N crashed the game last time...") and the log. That fix is never tried again
for that game version; run the same test again to see the next fix.

## C19 Combined cheats found again after a restart (added 2026-11-11)

Spec: docs/spec-restart-combined.md, design: docs/architecture-restart-combined.md. Game:
Returnal (PPSA01285 03.000.005), health as two parts. Save your game first.

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C19a | Learn both parts | Find health (`health / 100`, 3.00 at max 300) and the health fraction (1.00 when full); make a cheat for each. Ctrl-click both, **Combine**. Select the combined cheat, **Find it next time**, **Start**; play and take hits until the hint says Ready. | The hint goes "Part 1 of 2", then "Part 2 of 2", then "Ready: health will be ...; fraction will be ...". **Works after restart?** says **Found again each run**. About 70 s per part. | The `action=learn` lines (they show whether both parts are in one object: user guide 7.2 says they sit side by side), the `action=hook_plan` lines, and the Ready hint. |
| C19b | Three restarts | Close the game, start it again, **Connect**. Tick the combined cheat, answer the question, take hits. Do this 3 times. | Each run: one row comes back (not two); both parts are found within 20 s of Connect; one "Is this your ...?" question; health stays full through hits; no crash; no wrong write. | The status line, the `action=refind` lines and the time from Connect to Ready. |
| C19c | Biome change and death | With the cheat on, go to the next biome; then die once. | Freeze pauses while the parts are rebuilt and resumes on its own (within 5 s); health is full again after each; no crash, no wrong write. If a "moved" question names a part, say which. | The `action=freeze` lines (`part=... paused` / `resumed`) and the `action=tracker` lines. |
| C19d | Cancel | On a fresh pair of session cheats, Combine, **Find it next time**, **Start**, then **Cancel** during part 2. | Stops within 2 s; the hint says "Couldn't learn ... (part 2 of 2): you pressed Cancel. Nothing was changed."; the cheat still says **This session only**; the game is unchanged. | The hint and any `action=hook_remove` lines. |

## C20 Find the real one behind it (added 2026-11-11)

Spec: docs/spec-trace.md, design: docs/architecture-trace.md. Save your game first: a
trace writes test values and briefly pauses the game. The button is under **Advanced** as
**Find the real one behind it (being tested)** until C20a passes. After each test, send
the log lines starting `action=trace_` (start, hop, watch, writer, path, source, check,
test, result, stop) and say how long it took.

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C20a | Registers are right | Any game; find a value's screen copy; Advanced on; Find the real one behind it; change the number. | Advanced shows the writer and a source worked out "from the registers" that passes the memory check. If it never does, C10a registers are wrong. | `action=trace_*` lines incl. the raw packet. |
| C20b | Returnal health from a screen copy | Search health as shown (whole number, 4 bytes) until a few copies; Check which is real marks copies; Find the real one behind it; take hits when asked. | Ends with a Decimal row marked checked: real/kept, Stored as shows the factor; Freeze on it holds health in game. No crash. | Log, the result row, hops count, total time. |
| C20c | Returnal Obolites | Search Obolites as 4-byte whole number (the 4 copies of C3); Find the real one behind it; pick some up. | Ends at an 8-byte whole number (compare with C3's 0x...f34 style address); Set 1000 holds after a pickup. | Log, addresses. |
| C20d | Execute breakpoint (setting on) | Set `trace_exec_breakpoint: true`; repeat C20b. | The log shows method=exec with hits that differ; the game keeps running; no "repeats" line. If it repeats or hangs, say so (we keep it off). | `trace_source` lines. |
| C20e | Already real | Simple game; find money's real value (Set holds); Find the real one behind it. | "This is already the value the game uses." No row added. | Log. |
| C20f | Cancel and recovery | Start a trace, Cancel during the watch; then run Lock it on the same row. | Cancel within 2 s; game runs; Lock it attaches normally (debugger was detached); no value left at a test value. | Log. |
| C20g | PS4 game | A CUSA game, a value with a screen copy; trace it. | Same as C20b, or a clear AC-T8 message. | Log. |
| C20h | Misaligned 8-byte watch | On C20c's real INT64 (4-aligned), run a trace or Lock it watch. | Writes are caught (hits > 0) when the count changes. | `trace_watch` lines. |
| C20i | Timing | During C20b/C20c note times. | Each hop no more than 15 s plus the player's change; whole trace no more than 4 min. | Times. |

Facts the app assumes but hasn't seen on a console yet, each logged when it is used:
the registers in a watch hit (C20a, logged with the raw packet); that a `rep movs` write
reports the RIP of the `rep movs` itself (`rep_at_rip=True (UNVERIFIED...)`, C20a/C20b);
and that an execute breakpoint doesn't fire again on the same instruction (C20d: a line
saying "the breakpoint repeats" means it does, and the setting stays off).

## C21 Bring notes to a new game version (added 2026-11-11)

Spec: docs/spec-game-update.md. Needs C10 (and C19 for combined cheats) to pass first.
Save your game first. `tools/make_old_notes.py` copies the notes and fingerprints
of the running version as if they were from an older version (it sets the real ones
aside as `.keep` and puts them back with `--undo`), so C21b to C21g can run before a real
update. Close Cheat Maker before you run it, both ways. `--undo` needs the same title and
versions as the dry run (it refuses otherwise, changing nothing); the copies it made are
kept as `.carried`.

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C21a | Fingerprints, old version (reads only) | Returnal with notes from C10 or C19 (health found by the game's code). Connect and keep playing for 3 min. | Log `action=learn_signatures source=notes saved=N` within 3 min; each hook has a fingerprint; no write other than today's hook. | The `action=learn_signature*` and `action=read_code` lines. |
| C21b | Dry run, Returnal | Close the app, run `python tools/make_old_notes.py PPSA01285 03.000.005 03.000.004`, start the app, Connect. Press **Bring them over**, keep playing, take hits when asked. Tick health, answer Yes, take hits. Then restart the game and connect. | The offer names 03.000.004. Summary "Brought over N of N". Field shift 0 and class the same as before in the log. One question per cheat. Health holds. After the restart, health is found again by the game's code. The 03.000.004 file is unchanged. | The summary, `action=carry_*` lines, time from the press to the summary. Run `--undo` afterwards. |
| C21c | A real update | Any game with notes: run C21a before updating. Update, Connect, **Bring them over**. Check each cheat. | Each brought-over cheat works after a Yes; each cheat that didn't come over has a plain reason; no crash, no wrong write. | Summary, `action=carry_*` lines, which cheats worked. |
| C21d | A simple game | A game whose value doesn't move (static) or has a proven memory path. Dry run as C21b with its title ID and version. | Done within 30 s plus the question; no hook, no slot check in the log. | `action=carry_*` lines. |
| C21e | Cancel | Dry run as C21b, press **Cancel** during "Checking the spare memory". | Stops within 2 s. No hook was put in yet at this step, so no `action=hook_install` line after the press; the game's code is as before; no new notes file; offer shows again on the next connect. | The hint and log lines. |
| C21f | Cheat file with the hook | After C21b, open your saved file that has the find-it-again hook (made for the old version), press **Update for this version**, Save, Send to PS5, restart, turn the hook on in CheatRunner, Connect. | Hook lines rebuilt (not "can't follow"); log `action=hook_install ... already in the game`. | Those log lines and the summary. |
| C21g | Combined cheat with a fixed part | A combined cheat with a learned part and a Make it work part (C18 + C19). Dry run. | Comes back as one row: "Brought over: test it"; one question; both parts work. | `action=carry_part` lines. |

## C22 Linked values in Make it work (added 2026-11-12)

Spec: docs/spec-linked-values.md, design: docs/architecture-linked-values.md. Save your
game first. Start from a Find row that is in a group (search until groups show), or from a
My cheats row made from one. After each test, send the log lines starting `action=build_`
(including `build_pool`, `build_linked_check`, `build_linked_pick`, `build_linked_reads`,
`build_linked_result` and `build_result`) and the **Advanced** list.

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C22a | Returnal health, Never goes down | Returnal health, Never goes down, no Only me. | Two places fixed, the percent value and the copies not touched; 10 hits, no death; restart, load the file in CheatRunner, health still holds. | `action=build_` lines, the Advanced list. |
| C22b | Returnal health, Only me | Returnal health, Never goes down + Only me. | As C22a, and enemies still die. | `action=build_` lines, the Advanced list. Say whether Collect ran twice. |
| C22c | Returnal, Always full | Returnal, Always full. | Health jumps back to full after each hit; the fraction's Full is 1.0 (within 0.5%). | `action=build_` lines, the Advanced list. |
| C22d | A simple game | A simple game (money, one place). | One test, Done within 60 s, `linked=none`. | `action=build_` lines, time from Start to Done. |
| C22e | A HUD copy only | A value with a HUD copy only (any game). | No linked step; the copy is marked copy or kept up. | `action=build_` lines, the Advanced list. |
| C22f | Cancel during place 2 | Cancel during place 2's test. | Within 2 s both fixes are put back; health goes down again on the next hit. | `action=build_rollback` lines, the hint. |
| C22g | Returnal, Half damage | Returnal, Half damage. | Both places lose about half per hit. | `action=build_` lines, two health readings before and two after. |
| C22h | A PS4 game | A PS4 game with a decimal health and a fraction, any of the above. | As the test you ran. | `action=build_` lines, the Advanced list, which test you ran. |

The `action=build_linked_reads` line of each test says how fast the console reads the
group (`avg_ms`, `late`): if `late` is above 0, say so (design risk 1).

## C23 Lock it keeps the value (added 2026-11-17)

Bug fix: after Lock it > Keep it, the cheat's value was empty and couldn't be typed. Use
any game; Returnal health or Obolites is fine.

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C23a | Value shows after Keep it | Find a value, press **Make a cheat**, type a number in its Value (e.g. 300), then **Lock it**: Start, change the value in the game, pick an option, **Test it**, take a hit, **Keep it**. | My cheats shows the number you typed in Value, and the game's value goes back to it straight away. Taking hits doesn't change it. | The `action=lock_test` and `action=write` log lines. |
| C23b | Edit the locked value | Type a new number (e.g. 500) in that cheat's Value. | The game shows 500 and keeps it. | The `action=write` lines. |
| C23c | Off and on again | Untick the cheat, take a hit (value goes down), tick it again. | Off: the game changes the value again. On: it goes back to the number in Value and stays. | The `action=write` lines. |
| C23d | After a game restart | Restart the game, Connect again. | The lock cheat is still there, Value is empty with a tooltip saying to find the value again and press **Set**; ticking it still stops the value from changing. | Nothing, unless it fails. |

## C24 The window stays usable during a search (added 2026-11-21)

Bug fix: an "I don't know the number" search on a big game hung the window for minutes
and frozen cheats stopped working. Searches now run on their own connection to the PS5.

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C24a | Search with a cheat frozen | A big game (e.g. Returnal). Turn on an **Infinite Health** cheat (frozen). On Find, add an address so a live value shows. Press **I don't know the number**. While it runs, take a hit, switch tabs, scroll My cheats. | The window stays usable the whole time; health stays full; the live value keeps updating; the search finishes with a count as before. | The `action=scan_link`, `action=snapshot` and `action=freeze`/`action=write` log lines from during the snapshot (freezer writes must appear while it runs). |
| C24b | Start over during the snapshot | Start a search as in C24a, then press **Start over** while the snapshot runs (also try it during a Went down scan). | The button answers at once; no freeze of the window; a new search can start right after. | The `action=scan_link_discard` line if any, and the time from press to the window answering. |
| C24c | Connection count | With **Scan connections** at 8 in settings, run a number search, then an unknown search. | Both work; no "slots are full" errors. | Any `action=scan_pool` or `action=scan_link` warning lines. |

## C-P Cheat Maker Pro (added 2026-11-22)

Pro features (docs/spec-pro.md, docs/architecture-pro.md). Each C-P test names the step
that makes it runnable in the app.

### C-P1 Pro window (step 11)

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C-P1a | Same game, no new connection (AC-1.1) | Connect and start a game. Press **Pro**. Look at each tab. | The top line shows the same title, title ID, version and PID as the main window; the safety notice shows once for this game (not again after closing and reopening Pro). The log has no new `action=connect` and no `action=pro_debug_attach` lines. | The two top lines. |
| C-P1b | Game closed (AC-1.2) | With Pro open (and a watch running, once step 17 is in), close the game on the PS5. | Within 5 s every tab says "Game not running"; a running watch ends with "Nothing was written"; the app stays connected. | The `action=pro_game_alive` line and its time. |

### C-P2 Pro scanner codes (runnable once the Pro Scanner tab ships, step 15)

The guided screens never send these, so nothing the app does today depends on them.
The values below come from the ps4debug order and are **UNVERIFIED** on PS5Debug-NG:
value types uint8 0, uint16 2, uint32 4, uint64 6; the `TURBOSCAN_GET` request's first
field as a row offset; and 3-value rows (header bit 31: value now, previous, first).
Greater / less than never send BiggerThan / SmallerThan: every scan turns them into a
proven ValueBetween range.

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C-P2a | Unsigned types | Pro > Scanner. Pick a value you know (gold). Type **Unsigned 4 bytes**, exact, your gold. | The same match count as the guided search for that number; the address you know is listed. | The two counts and the `action=scan_stats` lines. |
| C-P2b | Greater / less than as a first scan | Exact **greater than** (your gold − 1), 4-byte whole number. | Your gold is listed; every listed value is greater. Log shows a ValueBetween scan (no BiggerThan). | The count and `action=scan_stats` lines. |
| C-P2c | Greater / less than on the console | **Unknown first value** (4-byte whole number). Spend gold, then **less than** (old gold), then gain some, **greater than** (the amount before gaining). | The count drops each time and your gold stays listed. Log shows `cmp=between` (no BiggerThan / SmallerThan). | The `action=resident_next` lines. |
| C-P2d | Paging and three values | After C-P2c (repeat once with **Keep previous** ticked), page to the second 1,000 rows (needs > 1,000 matches: stop after the first compare), and look at Previous / First. | Page 2 shows other addresses than page 1 (not the same rows again). **First** shows the value at the unknown scan (`TS_SNAPSHOT_KEEP_FIRST`); **Previous** holds the prior-scan value when **Keep previous** (`TS_SNAPSHOT_KEEP_PREVIOUS`) was ticked before starting. | Whether page 2 repeated page 1, and one row's Value / Previous / First. |

### C-P3 Pro debugger session (runnable once the Watch tab ships, step 17)

The Pro debugger (`console/debugger.py`) has its own connection and owns port 755. Its
behaviour follows ReaperPy and our reading of PROTOCOL.md and is **UNVERIFIED** on
PS5Debug-NG: that the PS5 dials back as soon as it attaches, the "already debugged"
answer, `VERSION` as a keep-alive on the debugger connection, the four watch slots, and DR6
in the stop packet. These are spikes S-P1/S-P2. Until they pass, the Watch tab marks
registers "unverified" (AC-3.3).

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C-P3a | Attach and the back channel | Pro > Watch. Type your health's address, **Writes**, **Start**. Take a hit, then **Stop**. | The status line says the watch runs within 2 s of Start. The log shows `action=pro_debug_attach` and `action=pro_debug_back_channel`. After Stop the game runs on. | Both log lines and their `took_ms`. |
| C-P3a3 | Wired and Wi-Fi | Only on a PS5 with both a cable and Wi-Fi connected: connect Cheat Maker to one of its addresses, then do C-P3a. | The watch starts. If the PS5 dials back from its other address, Cheat Maker refuses it (`action=pro_debug_back_channel peer=... result=not_the_console`) and says the firewall message after 10 s. | Which address the PS5 dialled back from, the `pro_debug_back_channel` lines, and what the status line said. |
| C-P3a2 | A second watch right away (Windows TIME_WAIT) | Right after C-P3a's Stop, press **Start** again at once, then **Stop**; repeat three times. | Every Start runs within 2 s; never "Port 755 is in use" (port 755 is bound with `SO_EXCLUSIVEADDRUSE` and the last connection may still be in TIME_WAIT). | Any "in use" message, and the `action=pro_debug_listen` lines if there are any. |
| C-P3b | Firewall message | Block TCP port 755 in Windows Firewall (inbound rule), then repeat C-P3a. Remove the rule afterwards. | Within 10 s of Start (the attach reply and the dial-back share one 10 s deadline): "The PS5 didn't connect back on TCP port 755..."; the game runs on (Cheat Maker sends `DEBUG_DETACH` on a fresh connection); a second Start after removing the rule works. | The message and the `action=pro_debug_attach result=no_back_channel` line. |
| C-P3c | Already debugged | Start a watch, then end Cheat Maker from Task Manager while it runs. Start Cheat Maker, connect, and start the watch again. | The watch starts (the log shows `result=already_debugged retry=1`), or the message names what the PS5 answered. | The `action=pro_debug_attach` lines. |
| C-P3d | Four slots and DR6 | Pro > Watch: add health (**Writes**) and ammo (**Accesses**) to the watch list (slots 0 and 1), **Start**. Take a hit, then fire. | Each row's Watch column names its own address; the log's `action=pro_watch_hit` lines show `slot=0` for the health writer and `slot=1` for the ammo instructions. | The `action=pro_watch_hit` lines, and the raw stop status from the `action=pro_debug_stop ... status=0x...` lines (expected `0x57f`: stopped by SIGTRAP; Cheat Maker treats 0 as a hit too until this is known). |
| C-P3e | Keep-alive and detach | Start a watch on a value nothing changes and leave it for the full 60 s. Then start one and pull the PC's network cable for 10 s. | The first ends by time with no "stopped answering" message and the game runs on. The second ends within 10 s with "The debugger's connection stopped answering"; the main window stays connected once the cable is back (or says it lost the PS5, as C6). | The `action=pro_debug_keepalive` and `action=pro_debug_lost` lines. |

### C-P4 Watch tab (runnable with step 17; spikes S-P1/S-P2)

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C-P4a | Find what writes (AC-3.1, AC-3.2) | Find your health in Pro > Scanner, add it to the address list, press **Find what writes**. Take 3 hits, then **Stop**. | Within 1 s of each hit the writer's count goes up; it ends at ≥ 3; its instruction is a write to memory (the one *before* the reported RIP). After Stop the game runs on and the list stays. | A screenshot of the list and the `action=pro_watch_*` lines. |
| C-P4b | Registers (S-P1, AC-3.3) | In C-P4a's row, read First hit: the base register of the instruction (e.g. `r12` for `[r12+0x2ac]`) plus the displacement. | base + displacement equals the health address on 3 hits. When it does, tell us: the "(unverified)" mark can go. | The First hit text and the health address. |
| C-P4c | Find what accesses (S-P2) | Same address, **Find what accesses**. Open the inventory or HUD, take a hit. | Readers are listed as well as the writer. | The list. |
| C-P4d | Limits | A value the game reads every frame (e.g. your position). **Find what accesses**, Start. | It ends at 500 hits (or 60 s) by itself, the game stutters only while it runs, and the game runs on afterwards. | How long it took to reach 500 and how bad the stutter was. |

### C-P5 What does this instruction access (runnable with step 18)

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C-P5a | Sampler (AC-3.4) | Find the health writer with C-P4a. Pick its row, press **What does it access?**, and fight 2-3 enemies for the 20 s. | The game never pauses; the player's and the enemies' health addresses are listed (base + offset), each with a Seen count. Afterwards the game runs normally and Pro > Code at the writer shows the game's own bytes again. | The list and the `action=pro_sample` lines. |
| C-P5b | No room (AC-3.5) | Only if a game has no spare code at its end: set `"trace_exec_breakpoint": true` in settings.json, then run C-P5a there. | "No room for the sampler..." with the offer to watch instead (without the setting: the message only); Yes lists addresses from an instruction watch, and the game runs on after it. | The message and the `action=pro_sample result=no_room` line. |

### C-P6 to C-P14 the rest of Pro (step 19 build)

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C-P6 | Code view (AC-6.1, AC-6.2) | Pro > Code, type the writer from C-P4a (`eboot.bin+0x...`), **Go**. Then turn on a Pro cheat hooked there and tick **Show original**. | The page shows within 1 s with that instruction selected; with the cheat on, the line shows the cheat's name, and Show original shows the game's own instruction. | The time to load and a screenshot. |
| C-P7 | Memory view (AC-7.1) | Pro > Memory, type an address at the end of a memory map (from the address list: a heap value, then Next page until the end). | `??` where the game has no memory; no disconnect. | A screenshot. |
| C-P8a | Cave editor (AC-8.1, AC-8.2) | Make a cave entry at the writer, type `original` and `jmp return`, then a typo on a new line. | Bytes show within 0.5 s of stopping typing; the typo shows its line number and NASM's message; **Build** places it and shows "Cave: N bytes · room for M". | The `action=pro_asm` and `action=pro_build` lines. |
| C-P8b | On and off (AC-8.4, AC-8.5, AC-8.6, AC-8.8) | Turn the cheat on, take damage, turn it off, take damage. Then make a second cheat with a NOP entry at the same writer and turn both on. | On: the cave is written before the jump (log order), the game runs with the cheat. Off: the jump goes back first, the cave is zeroed half a second later. The second cheat is refused naming the first (AC-8.8). Any `action=pro_write_ff` line shows a warning once. | The `action=pro_enable`, `action=pro_disable` and `action=pro_write` lines. |
| C-P8c | Live variable (AC-8.7) | Add a float variable `mult` = 2.0 used by the cave (`mulss xmm1, [mult]`), Build, turn on, change it to 5.0. | Only the variable's 4 bytes are written (one `action=pro_write` of len=4) and the game uses the new value at once. | The write line. |
| C-P9 | Reference points (AC-9.1, AC-9.2) | After a game update: open the old version's Pro cheats with **Bring them over**. | Each Pro entry is found again by its fingerprint, or listed as "can't find". | The `action=pro_carry` lines. |
| C-P10 | Import (AC-14.1) | Import a `.mc4` made by ReaperPy (or another tool) and a `.json`; press **Convert to assembly** on a cave. | Bytes entries per line; the converted cave re-assembles to the same bytes (or names the instruction it can't express); a section ≠ 0 mod is refused with a message. | The `action=pro_import` lines. |
| C-P11 | Windows build (step 19) | On a PC without Python, unzip the build and run `CheatMaker.exe --self-check`, then start it normally, open Pro and type a cave. | `--self-check` exits 0 (run it from PowerShell: `Start-Process ... -Wait -PassThru`); the cave editor assembles (no "Assembler not found"); Windows Firewall asks about port 755 on the first watch. | Anything the antivirus said about `nasm.exe`. |
| C-P12 | Export runs in CheatRunner (AC-12.3) | Export the project as `.json`, `.shn` and `.mc4` (one at a time), send each to the PS5, restart the game, turn each cheat on in CheatRunner with the PC off. | Each cheat works with the PC off, in every format. | Which formats loaded, and any cheat that didn't work. |
| C-P13 | mc4 names (AC-12.4, S-P8) | A game whose title has `&` (e.g. Ratchet & Clank) and a cheat named `A & B <x> "y"`; export `.shn` and `.mc4` and load both in CheatRunner. | The `.shn` shows the name as typed; the `.mc4` shows `A + B (x) 'y'`; both load. | How CheatRunner shows both names. |
| C-P14 | Log audit (spec §7) | After C-P4a, C-P5a, C-P8b and C-P12, press **Copy log**. | Every Pro write, attach, watch and export has its `action=pro_*` line (`pro_write`, `pro_debug_attach`, `pro_watch_start` / `pro_watch_end`, `pro_sample`, `pro_export`). | The copied log. |

### C-P15 to C-P19 Pro R2 and R3 additions

| # | Test | Steps | Pass when | Send back |
|---|---|---|---|---|
| C-P15 | Safe patching & Patch log undo (AC-13.1) | Pro > Code at a writer. Select a `Risky` or `Dangerous` row and test **Test NOP**, then **Patch...** (**Test live** / **Restore live**). Open **Patch log**, apply 3 writes, then **Undo all active**. | Safety confirmation prompts on `Risky`/`Dangerous`; **Undo all active** restores all 3 sites in reverse order with read-back passing (`0` active entries left). | The `action=pro_write` lines and Patch log text. |
| C-P16 | Memory edit & Follow pointer (PR-7 R2) | Pro > Memory on a known player struct. Follow an 8-byte pointer (**Follow pointer**, then **Back**/**Forward**). Edit a float field in the inspector (Enter) and revert with **Undo last write**. | In-game value changes right away and returns to original after Undo; `??` bytes remain non-editable. | Before/after screenshots or log lines. |
| C-P17 | Watch & Sampler filters + Compare objects (PR-4/PR-5/PR-10 R2) | Watch health with a filter `[r12+0x8] == <player>` (AC-4.1); run **What does it access?** with a filter, then open **Compare objects...** and press **Use as condition**, then insert a template (**Insert template...**) and Build. | Non-matching hits count separately in Watch; Compare objects lists player-unique fields first and inserted cave assembles and builds cleanly. | Watch screenshot and `action=pro_watch_*` / `action=pro_build` lines. |
| C-P18 | Writable cave variables (PR-8 R2) | Create a cave cheat with a **Writable** variable `hits: int32 = 0`, write to `[rel hits]` in the cave, Build, turn **On**, trigger the hooked code, then edit `hits` live and turn **Off**. | Cave runs without crashing, `hits` updates from game writes, live edits take effect immediately, and turning **Off** restores the hook and zeroes the data slot. | `action=pro_build`, `action=pro_enable`, `action=pro_disable` lines. |
| C-P19 | Kernel log & Interactive debugger (PR-13/PR-11 R3; S-P4 to S-P7) | Open **Kernel log** (port `3232`) and connect. Open **Debugger** (**Code** right-click **Debug / Breakpoint here...**), hit breakpoint, inspect registers + `XMM0–15` + 16 stack entries + threads, step (**Step over** / **Step in**), edit a scratch GPR, **Continue**, then **Detach**. | Klog streams live lines with **Faults / crashes only** filter; stop view populates GPRs, `XMM0–15`, stack, and threads while freezing/scans stay paused; Detach clears all breakpoints/watchpoints and game resumes cleanly. | `action=pro_klog_*` and `action=pro_debug_*` log lines and XMM confirmation. |

