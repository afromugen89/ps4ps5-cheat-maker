"""Pro window strings (spec-pro). The guided screens keep theirs in ``ui/hints.py``."""

WINDOW_TITLE = "Cheat Maker Pro"
OPEN_BUTTON = "Pro"
OPEN_BUTTON_TIP = "Open the Pro window: scanner, code and memory views, cheat editor."

# -- game header and liveness (AC-1.1, AC-1.2) ------------------------------------------
NOT_CONNECTED = "Not connected. Connect in the main window first."
NO_GAME = "No game. Start a game on the PS5, then press Refresh in the main window."
GAME_NOT_RUNNING = "Game not running. Start it again, then press Refresh in the main window."
GAME = "{title} · {title_id} · version {version} · PID {pid}"

# -- safety notice, once per game (spec "Safety text") -------------------------------------
NOTICE_TITLE = "Before you use Pro on this game"
NOTICE = (
    "Pro changes the game's memory and code directly.\n\n"
    "Use it only in single-player games played offline.\n\n"
    "Back up your save first: a wrong change can crash the game or damage the save."
)

TAB_SCANNER = "Scanner"
TAB_ADDRESSES = "Address list"
TAB_CODE = "Code"
TAB_MEMORY = "Memory"
TAB_WATCH = "Watch"
TAB_CHEATS = "Cheats"

# -- Watch (PR-3) -----------------------------------------------------------------------------
WATCH = (
    "Add up to 4 addresses, pick Writes or Accesses, then Start and play until the value "
    "changes. Each instruction that touched it is listed with how often. The game pauses "
    "briefly at every hit."
)
WATCH_OWNER = "Pro's Watch tab"
WATCH_KINDS = {"write": "Writes", "access": "Accesses", "execute": "Runs"}
WATCH_FULL = "Watch at most 4 addresses at a time. Remove one first."
WATCH_NONE = "Add an address to watch first."
WATCH_BUSY = "A watch is running. Stop it first."
WATCH_STARTING = "Starting the watch (the PS5 connects back on port 755)..."
WATCH_RUNNING = "Watching: {hits} hit(s) · {left} s left"
WATCH_ENDED = {
    "time": "Time's up: {hits} hit(s).",
    "hits": "Stopped at {hits} hits (the limit).",
    "stopped": "Stopped: {hits} hit(s).",
    "lost": "The watch ended: {reason} The list shows the hits so far.",
    "failed": "The watch couldn't go on: {reason}",
    "repeats": "{reason}",
}
WATCH_GAME_GONE = "The game isn't running, so the watch ended. Nothing was written."
WATCH_PICK_ROW = "Pick an instruction in the list first."
WATCH_NOT_MODULE = "That instruction isn't in the game's own code, so no cheat can patch it."
REGS_UNVERIFIED = " (unverified)"
REGS_UNVERIFIED_TIP = (
    "Registers other than RIP aren't proven on PS5Debug-NG yet (console test S-P1). Check "
    "them before you rely on them."
)
SHOW_CODE = "Show in Code"
ACCESS = (
    "What does an instruction access? Type where it is (e.g. eboot.bin+0x1234) and press "
    "Run: for {seconds} s every address it reads or writes is listed. The game keeps "
    "running."
)
ACCESS_BUTTON = "What does it access?"
ACCESS_RUNNING = "Sampling: {n} address(es) so far..."
ACCESS_DONE = "{n} address(es) seen in {polls} look(s)."
ACCESS_STOPPED = "Stopped: {n} address(es) seen."
ACCESS_SITE_CHANGED = (
    "The instruction was changed by another cheat while sampling, so it was left as "
    "it is; the sampler's jump may remain until the game restarts."
)
ACCESS_WATCH_TITLE = "No room for the sampler"
ACCESS_WATCH_ASK = (
    "{reason}\n\nWatch the instruction instead? The game pauses briefly each time it runs."
)
ACCESS_WATCHED = (
    "{n} address(es) from {hits} pass(es), worked out from the registers (unverified until "
    "console test S-P1)."
)
ACCESS_ADD = "Add to address list"
ACCESS_BUSY = "A sample is running. Stop it first."
WATCH_SIZE_TIP = "How many bytes to watch: the value's size."

# -- Cheats tab and cave editor (PR-8) ------------------------------------------------------
CHEATS = "Pick a cheat. Guided cheats open read-only: press Edit in Pro to change them."
CHEATS_EMPTY = "No cheats yet. Press New cheat, or Import a cheat file."
GUIDED = "{name} (guided)"
GUIDED_PREVIEW = "Made in the guided screens. Press Edit in Pro to change it here."
ASSEMBLER_MISSING = (
    "Assembler not found: caves can't be assembled. Reinstall Cheat Maker, or set "
    "nasm_path in settings.json to your nasm.exe."
)
NEW_CHEAT_TITLE = "New cheat"
NEW_CHEAT_NAME = "Name of the cheat:"
HOOK_PROMPT = "Where to hook (e.g. eboot.bin+0x1234):"
NOP_PROMPT = "Which instruction to NOP out (e.g. eboot.bin+0x1234):"
NEW_CHEAT_NAME_DEFAULT = "New cheat"
TURN_OFF_FIRST = "Turn the cheat off first: its bytes are in the game right now."
LAST_ENTRY = "A cheat needs at least one entry. Delete the cheat in My cheats instead."
EDITED_IN_PRO = (
    "“{name}” was edited in Pro, so the guided screens can't change it. Open the Pro "
    "window to change it."
)
CAVE_SIZE = "Cave: {size} bytes · room for {room}"
CAVE_SIZE_UNKNOWN = "Cave: {size} bytes"
CAVE_TOO_BIG = "The cave needs {size} bytes, {room} free."
ASM_ERROR = "Line {line}: {message}"
ASSEMBLING = "Assembling..."
BUILT = "Built {name}: {size} bytes at {place}."
VAR_SAVED = "{name} is now {value}. It goes into the game when the cheat is turned on."
VAR_WRITTEN = "{name} is now {value} in the game."
VAR_NEEDS_BUILD = "{name} changed. Press Build to put it in the cave."
VAR_NEW = "value"
STALE = "A cave needs Build again before this cheat can be turned on."

# -- export and import (PR-12, PR-14) ---------------------------------------------------------
EXPORT_TITLE = "Export for CheatRunner"
EXPORT_COUNT = "{n} cheat(s) go in the file."
EXPORT_LEFT_OUT = "These need Cheat Maker running, so they are left out:"
EXPORT_NONE_LEFT_OUT = "Every cheat goes in the file."
MAKE_CAVE = "Make a cave at its writer"
MAKE_CAVE_TIP = (
    "Watch what writes this value, then pick the writer and press Make cave entry here: a "
    "cave at the writer works in CheatRunner."
)
MAKE_CAVE_CANT = "Cheat Maker can't tell where this value is right now, so it can't be watched."
EXPORT_SAVED = "Saved to {path}."
IMPORT_TITLE = "Import a cheat file"
IMPORT_REFUSED = "Not imported:"
IMPORT_NOTHING = "Nothing in this file can be imported."
CONVERT = "Convert to assembly"
CONVERTED = "{name}: {n} cave(s) are now assembly."
NO_CAVE = "{name} has no cave to convert."
IMPORT_ADD = "Add to my cheats"
IMPORTED = "Imported {n} cheat(s)."

# -- Code view (PR-6) ---------------------------------------------------------------------------
CODE = "Type an address (e.g. eboot.bin+0x1234) and press Go. Double-click a jump to follow it."
SHOW_ORIGINAL = "Show original"
SHOW_ORIGINAL_TIP = "Show the game's own bytes where cheats that are on changed them."
AOB_COPIED = "Copied: {aob}"
CODE_MAKE_NOP = "Make NOP entry"
CODE_MAKE_CAVE = "Make cave entry"
MAKE_ENTRY_TIP = "Add it to the Pro cheat picked in the Cheats tab, or make a new cheat."

# -- Memory view (PR-7) ---------------------------------------------------------------------------
MEMORY = (
    "Type an address and press Go. ?? marks memory the game doesn't have. Double-click a hex byte "
    "or type in the inspector and press Enter to write."
)
MEMORY_SELECTED = "At {place}:"
MEMORY_WROTE = "Wrote {n} byte(s) at {place}."
MEMORY_EDIT_BYTES = "Edit hex bytes..."
MEMORY_EDIT_BYTES_PROMPT = "Hex bytes to write at {place}:"
MEMORY_FOLLOW_PTR = "Follow pointer"
MEMORY_FOLLOWED = "Followed pointer to {place}."
MEMORY_NO_POINTER = "No readable non-zero 8-byte pointer here."
MEMORY_INSPECT_TIP = "Edit this value and press Enter to write it to game memory."

# -- Cave editor templates & snippets (PR-10 R2) ------------------------------------------------
CAVE_TEMPLATES_BTN = "Insert template..."
COPY_SOURCE = "Copy asm"
CAVE_TEMPLATE_INSERTED = "Inserted template: {name}."

# -- Object comparator (PR-5 R2) ----------------------------------------------------------------
COMPARE_BUTTON = "Compare objects..."
COMPARE_TITLE = "Compare objects"
COMPARE_HINT = (
    "Pick your object, then pick a field that tells it apart from the others (best candidates are "
    "listed first). Use as condition adds a check to your active cave."
)
COMPARE_PLAYER = "Player object:"
COMPARE_REG = "Base register:"
COMPARE_REREAD = "Re-read"
COMPARE_UNIQUE_ONLY = "Only fields unique to player"
COMPARE_HIDE_SAME = "Hide fields with identical values"
COMPARE_COPY = "Copy condition"
COMPARE_USE = "Use as condition"
COMPARE_INSERTED = "Added player-only condition to the active cave."
COMPARE_NO_CAVE = (
    "Copied condition to clipboard. Open an editable cave in Cheats to insert it directly."
)
COMPARE_SUMMARY = "Comparing {player} against {n} other object(s) over {size:#x} bytes."
COMPARE_NONE = (
    "No fields match the current filters. Untick the filter boxes to see all non-zero fields."
)

# -- Scanner and address list (PR-2) -----------------------------------------------------------
SCANNER = (
    "Pick where to look and the number type, then First scan. Change the value in the game "
    "and Next scan until few are left. Double-click a result to add it to the address list."
)
SCAN_COUNT = "{n:,} found"
SCAN_PAGE = "Page {page} of {pages}"
SCAN_PROGRESS = "{pct}% · {left}"
SCAN_CANCELLED = "Search cancelled."
AOB_FOUND = "{n} place(s) match in the game's code."
AOB_TIP = "Bytes as hex pairs, ?? for any byte, e.g. C4 C1 7A 11 ?? 24"
SCAN_KEEP_PREV = "Keep previous"
SCAN_KEEP_PREV_TIP = (
    "For Unknown first value scans: keep prior-scan values on the PS5 (rewrites a spill "
    "file each Next scan, so early scans can be slower on large games)."
)
ADDRESSES = "Addresses you keep. Type in Value to set it once; tick Freeze to keep it there."
ADD_ADDRESS = "Where (e.g. 0x20000040 or eboot.bin+0x4010):"
ADDED = "Added {n} address(es) to the address list."
POINTER_FOUND = "Pointer path for {place}: {chain}"
FIND_WRITES = "Find what writes"
FIND_ACCESSES = "Find what accesses"
ADDR_MAKE_CHEAT = "Make cheat"
ADDR_MADE_ONE = "Added “{name}” to My cheats."
ADDR_MADE_MANY = "Added {n} cheats to My cheats."
ADDR_SAVE_LIST = "Save list..."
ADDR_LOAD_LIST = "Load list..."
ADDR_SAVE_TITLE = "Save address list"
ADDR_LOAD_TITLE = "Load address list"
ADDR_SAVED_LIST = "Saved {n} address(es) to {path}."
ADDR_LOADED_LIST = "Loaded {n} address(es) from {path}."

# -- messages (the Pro window's status line) -------------------------------------------------
WRITE_FAILED = "The PS5 didn't take the new bytes ({reason}). Check the game is running."
SITE_CHANGED_TITLE = "The game's code isn't what the cheat expects"
SITE_CHANGED = "Nothing was written. These places hold other bytes than recorded:"
SITE_ROW = "{place}\n    expected: {expected}\n    found:    {found}"
CLOSE_FROZEN_TITLE = "Stop the freezes?"
CLOSE_FROZEN = "Closing Pro stops the {n} frozen address(es) in the address list. Close it?"
GUIDED_BUSY = "The main window is busy (a search or a read is running). Try again when it's done."
CONVERT_FAILED = "{name} can't be converted: the assembler failed ({reason})."
TURNED_ON_MEANWHILE = (
    "{name} was turned on meanwhile, so the result wasn't kept. Turn it off, then try again."
)
ALREADY_ON = "{name} was already on in the game."
FREEZE_NOT_IN_PRO = (
    "A freeze cheat can't be edited in Pro. Use Lock it or Make it work on it first."
)

# -- Clipboard, context menus, and live refresh -------------------------------------------------
COPIED = "Copied to clipboard."
COPIED_LINES = "Copied {n} line(s) to clipboard."
COPIED_NOTHING = "Select at least one row to copy."
COPY_DISASSEMBLY = "Copy disassembly"
COPY_INSTRUCTIONS = "Copy instructions only"
COPY_ADDRESS = "Copy address"
COPY_ADDRESSES = "Copy addresses"
COPY_BYTES = "Copy bytes"
COPY_ROWS = "Copy rows"
COPY_TABLE = "Copy whole table"
COPY_REGISTERS = "Copy registers"
COMPARE_COPY_TABLE = "Copy table"
FIND_PLACEHOLDER = "Find on this page (Ctrl+F): mnemonic, operand, address or bytes"
FIND_TIP = (
    "Searches the 256 instructions shown. Spaces and case don't matter: "
    "rbx+0x8644 finds vmovss [rbx+0x8644], xmm0. Enter/F3 = next, Shift+F3 = previous, "
    "Esc = close."
)
FIND_NEXT = "Next"
FIND_PREV = "Previous"
FIND_COUNT = "{i} of {n}"
FIND_NONE = "No match on this page"
SHOW_MEMORY = "Show in Memory"
AUTO_REFRESH = "Auto-refresh"
AUTO_REFRESH_TIP = "Refresh live values every second."
PRO_RECEIVED_ADDRESS = "Added {n} address(es) from guided mode."
PRO_OPENED_CHEAT = "Opened “{name}” in Pro."

# -- Safety analysis, inline patch dialog, and quick test ---------------------------------------
SAFETY_LABELS = {"safe": "Safe", "risky": "Risky", "dangerous": "Dangerous"}
UNSAFE_NOP_TITLE = "This patch might crash or misbehave"
UNSAFE_NOP_BODY = "{detail}\n\n{question}"
UNSAFE_NOP_ADD = "Add this NOP entry anyway?"
UNSAFE_NOP_TEST = "Test this NOP in the live game anyway?"
UNSAFE_PATCH_ASK = "Apply this patch anyway?"
CODE_PATCH = "Patch..."
CODE_TEST_NOP = "Test NOP"
CODE_RESTORE_TEST = "Restore test"
CODE_KEEP_TEST = "Keep test as cheat"
CODE_TEST_ACTIVE = "Testing NOP at {place} ({n} bytes). Click Restore test to undo."
CODE_TEST_RESTORED = "Restored original bytes at {place}."
CODE_TEST_NOT_CONTIGUOUS = "Select one instruction or one contiguous block of instructions."
CODE_PICK_BYTES = "Select an instruction row first."
CODE_PATCH_ADDED = "Added patch at {place}."
PATCH_TITLE = "Patch instruction"
PATCH_AT = "At {place} ({n} byte(s) selected)"
PATCH_ORIG = "Original: {text}  [{raw}]"
PATCH_MODE_ASM = "Assembly"
PATCH_MODE_HEX = "Hex bytes"
PATCH_FILL_NOPS = "Fill with NOPs"
PATCH_INVERT_BRANCH = "Invert branch"
PATCH_FORCE_JUMP = "Force jump"
PATCH_TEST_LIVE = "Test live"
PATCH_RESTORE_LIVE = "Restore live"
PATCH_KEEP_CHEAT = "Keep as cheat"
PATCH_SAVE_ENTRY = "Save patch"
PATCH_TOO_BIG = "Too many bytes ({used} > {avail}). Select more instructions or use a cave."
PATCH_PREVIEW_OK = "Preview ({n} byte(s), {pad} NOP pad): {text}"
PATCH_LIVE_ON = "Live test written to {place}. Restore before closing to leave the game clean."
PATCH_LIVE_OFF = "Restored original bytes at {place}."
PATCH_LIVE_OVERLAP = "Another active cheat touches {place}. Turn it off before live-testing."
ADD_PATCH_BTN = "Add patch..."
PATCH_PROMPT = "Where to patch (e.g. eboot.bin+0x1234):"
PATCH_ENTRY_TITLE = "{kind} at {place}"
PATCH_ENTRY_ORIGINAL = "Original"
PATCH_ENTRY_PATCHED = "Patched"
PATCH_ENTRY_EDIT = "Edit patch..."
PATCH_ENTRY_COPY = "Copy patch"

# -- Write journal and undo ---------------------------------------------------------------------
JOURNAL_BTN = "Patch log"
JOURNAL_BTN_COUNT = "Patch log ({n})"
UNDO_BTN = "Undo last write"
UNDO_DONE = "Undid {source} at {place}."
UNDO_EMPTY = "Nothing to undo."
JOURNAL_TITLE = "Write log"
JOURNAL_EMPTY = "No memory writes recorded in this session."
JOURNAL_UNDO_ONE = "Undo selected"
JOURNAL_UNDO_ALL = "Undo all active"
JOURNAL_COPY = "Copy log"
JOURNAL_RESTORED_ALL = "Undid {n} active write(s)."
JOURNAL_CONFLICT_TITLE = "Memory changed since this write"
JOURNAL_CONFLICT_ASK = "{reason}\n\nOverwrite with the old bytes anyway?"

# -- Filters (PR-4 R2) --------------------------------------------------------------------------
FILTER_PLACEHOLDER = "[r12+0x8] == 0x40048, r12 == 0x20000100, or r12 in 0x20000100, 0x20000800"
FILTER_TIP = (
    "Optional hit filter. Examples: [r12+0x8] == 0x40048 · qword [r12] == 0x405100 · "
    "rcx > 0 · in 0x400100, 0x400200"
)
SAMPLER_FILTER_PLACEHOLDER = "[r12+0x8] == 0x40048 or qword [r12] == 0x405100"
FILTER_COUNT = "{n} non-matching hit(s) filtered out"

# -- Kernel log viewer (PR-13 R2) ---------------------------------------------------------------
KLOG_BTN = "Kernel log"
KLOG_TITLE = "Kernel log (port 3232)"
KLOG_FAULTS_ONLY = "Faults / crashes only"
KLOG_CONNECT = "Connect"
KLOG_DISCONNECT = "Disconnect"
KLOG_FAULTS_BADGE = "{total} line(s) · {faults} fault(s)"
KLOG_CONNECTING = "Connecting to {host}:{port}..."

# -- Interactive Debugger (PR-11 R3) ------------------------------------------------------------
DEBUG_BTN = "Debugger"
DEBUG_TITLE = "Debugger"
DEBUG_ATTACH = "Attach"
DEBUG_DETACH = "Detach"
DEBUG_HALT = "Halt"
DEBUG_CONTINUE = "Continue"
DEBUG_STEP_IN = "Step in"
DEBUG_STEP_OVER = "Step over"
DEBUG_STEP_OUT = "Step out"
DEBUG_RUN_TO = "Run to..."
DEBUG_RUN_TO_PROMPT = "Run until address (e.g. eboot.bin+0x1234):"
DEBUG_ADD_BP_PROMPT = "Breakpoint address (e.g. eboot.bin+0x1234):"
DEBUG_ADD_WATCH_PROMPT = "Watch address (e.g. 0x20000100 or eboot.bin+0x1234):"
DEBUG_FREEZER_PAUSED = "Paused: freezer writes and scans are held while stopped."
DEBUG_ATTACHED = "Attached (running)."
DEBUG_DETACHED = "Detached."
DEBUG_STOPPED_AT = "Stopped at {place} (thread {thread}, signal {signal}). {paused}"
DEBUG_BP_AT = "At {place} ({n} instruction(s))"
DEBUG_MENU_HERE = "Debug / Breakpoint here..."
