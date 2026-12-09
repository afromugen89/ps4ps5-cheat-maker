# Cheat Maker

A Windows PC app that helps you make cheats for offline, single-player games on a
jailbroken PS5 (PS5 games and PS4 games running on the PS5), test them live, and
save them as `.json` / `.shn` files that [CheatRunner](https://github.com/notmaj0r/CheatRunner) loads.

New here? Read the **[getting-started guide](docs/user-guide.md)**: a step-by-step workflow for players, with Returnal as a worked example.

Licence: GPL-3.0 (see `LICENSE`). Third-party credits and licences: `NOTICE` and `licenses/`.

## What you need

- A jailbroken PS5 (tested target: firmware 13.60) running **PS5Debug-NG 1.3.2 or newer** (port 744).
- Optional: the **ftpsrv** payload (port 2121) for "Send to PS5". Without it, save to the PC and copy the file yourself.
- CheatRunner on the PS5 to run the saved cheats.

## Run from source (Windows)

```
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
python -m cheatmaker
```

Settings and logs live in `%APPDATA%\CheatMaker` (`logs\cheatmaker.log`, plus `logs\crash.log` for native crashes). Saved cheats go to `Documents\CheatMaker\cheats` by default.

## How it works

1. **Connect**: type the PS5's IP. The app shows the running game, its title ID, version and whether it's a PS4 or PS5 game.
2. **Find a value**: type the number you see (gold, ammo), change it in the game, type the new number, until a few matches are left. Or press "I don't know the number" and use Went up / Went down.
3. **Set / Freeze** a match, or **Make a cheat** from a template (Infinite Health, Infinite Money, Infinite Ammo, Max Skill Points, Set to a Number).
4. **My cheats**: tick to test live. Cheats marked "This session only" live in memory that moves every time the game starts; **Lock it** finds the game code that changes the value and switches it off, which makes a cheat that works after a restart.
5. **Save** as `{titleid}_{version}.json` (`.shn` / `.mc4` also supported in Pro), then **Send to PS5** (uploads to `/data/cheatrunner/cheats/json/`).
6. **Find it next time** (v3): for a value that moves every restart or new area, the app learns how the game keeps it. Next time you connect it finds the value again by itself (by the game's code, a memory path, or a memory search), checks it, and asks once "Is this your health?" before changing anything. Notes live in `%APPDATA%\CheatMaker\projects`.
7. **Pro mode**: manual scanner & address list, disassembly with safety checks, live inline patching & Test NOP, editable memory view, NASM cave editor (templates, constant & writable `.data` variables), filtered Watch & Object Comparator, write-journal undo, kernel log (`port 3232`), interactive debugger, `.mc4`/`.shn`/`.json` export/import, and seamless hand-offs from guided mode. See [Section 10 of the user guide](docs/user-guide.md#10-pro-mode-for-experienced-users).

## Development

```
pytest -q            # 3,600+ tests, no console needed (FakeConsole)
ruff check src tests tools && ruff format --check src tests tools
```

- `src/cheatmaker/console/`: `ConsoleClient` interface, `FakeConsole`, `Ps5DebugNgClient`, `DebugSession` (watch/R3 debugger), `KlogStream` (port 3232), uploader.
- `src/cheatmaker/core/`: session, scanner, freezer (with debugger pause guard), Lock it, cheat model, templates, `refind`, `anchor_hook`, `vtable_find`, `project` (`.cmproj`), plus `core/pro/` (NASM cave compiler, writable `.data` variables, static safety & inline patching, write journal undo, object comparator, watch/sampler filters, debugger controller).
- `src/cheatmaker/formats/`: GoldHEN `.json`, `.shn`, and `.mc4` (AES-256-CBC), tested against real files in `tests/fixtures/golden/`.
- `src/cheatmaker/ui/`: PySide6 screens (`copying.py`, guided views with Pro hand-off, and `ui/pro/` Pro window/dialogs). No protocol code here.
- `tools/record_dump.py`: record a real game's memory for `FakeConsole.from_dump()`.
- `tools/watch_regs.py`: console test C10a, which instructions touch a value and their registers.
- `tools/fetch_nasm.py`: downloads the pinned NASM (SHA-256 checked) into `vendor/nasm/` for the Pro cave editor; tests marked `needs_nasm` skip without it.
- `cheatmaker.spec`: the Windows build (PyInstaller folder build with NASM in `nasm/` and the notices). Run `python tools/fetch_nasm.py`, then `pyinstaller --noconfirm cheatmaker.spec`; check it with `dist\CheatMaker\CheatMaker.exe --self-check` (exit code 0: every module loads and the bundled assembler is there; the report is also written to `self-check.txt` next to the exe and to the log).
- `docs/console-tests.md`: checks that need a real PS5.
- `.claude/agents/`: the five workflow agents (requirements-challenger, architect, feature-implementor, pr-reviewer, qa-engineer).

The PS5Debug-NG wire format follows PS5Debug-NG's PROTOCOL.md and was cross-checked
against the GPL-3.0 `ps5dbg` package.
