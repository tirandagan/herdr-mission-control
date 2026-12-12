#!/usr/bin/env python3
"""MONITOR: a mission-control style, clickable live board for Herdr agents.

Part of the herdr-mission-control skill. Normally started by `mc.py setup`.

Run inside a Herdr pane:
    python3 monitor.py [--state state.json] [--interval 3] [--all]

Without --state it reads the mission state that `mc.py` keeps for this workspace:
    ~/.local/state/herdr-mission-control/<workspace id>/state.json

Every agent in this pane's workspace is a "station". The board shows a flight
status banner, counters, the mission phase, a GO / NO-GO strip, one console
card per station (task, telemetry, progress, what it is doing, what it last
said) and a COMM LOOP log of the stations' latest replies.

Click a station (card or GO / NO-GO chip), or press its number, to switch
focus to that agent. Press q to quit.

Plain meaning of the states:
    ACTIVE   = working            HOLD     = waiting for your approval
    COMPLETE = finished its task  STANDBY  = idle

Read-only except for focus: it calls `herdr agent list`, `herdr workspace list`,
`herdr pane read` and, on a click or number key, `herdr agent focus`.

State file, re-read every refresh (all keys optional):
    {"title": "...", "now": "...", "mission_start": 1765480000,
     "orchestrator_pane": "w1:p1",
     "stages": [{"name": "Research", "state": "done|active|todo"}],
     "labels": {"agent-name": "what this agent is doing"},
     "progress": {"agent-name": {"done": 3, "total": 5, "unit": "notes"}},
     "token_globs": ["~/.claude/projects/<folder>/**/*.jsonl"]}
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

try:
    import termios
    import tty
except ImportError:
    termios = tty = None

E = "\033["
RST, BOLD = E + "0m", E + "1m"


def fg(n: int) -> str:
    return f"{E}38;5;{n}m"


def bg(n: int) -> str:
    return f"{E}48;5;{n}m"


GREEN, AMBER, RED, CYAN, GREY, WHITE, DIMG = 46, 214, 196, 51, 244, 231, 238
FRAME = 30  # console frame colour (teal)
# state -> (colour, word, chip word, light)
STATE = {
    "blocked": (RED, "HOLD", "HOLD", "■"),
    "working": (GREEN, "ACTIVE", "GO", "●"),
    "done": (CYAN, "COMPLETE", "DONE", "✔"),
    "idle": (GREY, "STANDBY", "STBY", "○"),
    "unknown": (171, "NO DATA", "????", "?"),
}
ORDER = ["blocked", "working", "done", "idle", "unknown"]
SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
SWEEP = ["▰▱▱▱▱▱▱▱", "▰▰▱▱▱▱▱▱", "▰▰▰▱▱▱▱▱", "▱▰▰▰▱▱▱▱", "▱▱▰▰▰▱▱▱", "▱▱▱▰▰▰▱▱", "▱▱▱▱▰▰▰▱", "▱▱▱▱▱▰▰▰", "▱▱▱▱▱▱▰▰", "▱▱▱▱▱▱▱▰"]
CHROME = re.compile(r"accept edits on|esc to interrupt|Advising using|\? for shortcuts|Visual Studio Code switched|/ide to switch back|shift\+tab to cycle|ctrl\+[a-z] to|⏵⏵|^\s*[─━╌]{6,}|^\s*❯|^\s*>\s*$|/effort|tab to amend")
SPINNER = re.compile(r"^\s*[^\w\s●❯│\[\(] ?(\w[\w -]*…)\s*(\(.*\))?\s*$")
TOOLCALL = re.compile(r"^●\s+[A-Z][A-Za-z_ ]*\(|^●\s+(Read|Reading|Search|Searching|Searched|Fetch|Fetching|Wrote|Write|Writing|Update|Updated|Listed|Listing|Ran|Running|Web Search|Globbing|Explored)\b")
ANSI = re.compile(r"\033\[[0-9;?]*[A-Za-z]")
MOUSE = re.compile(rb"\033\[<(\d+);(\d+);(\d+)([Mm])")


def sh(*args: str, timeout: float = 6.0) -> str:
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ""


def jget(*args: str):
    try:
        return json.loads(sh(*args))["result"]
    except Exception:
        return None


def clean(text: str) -> str:
    """Make agent-supplied text safe for fixed-width panels: one cell per character."""
    out = []
    for ch in text:
        if ch in "\t\r\n":
            ch = " "
        cat = unicodedata.category(ch)
        if cat[0] in ("C", "M"):
            continue
        if ord(ch) > 0xFFFF or unicodedata.east_asian_width(ch) in ("W", "F"):
            ch = "?"
        out.append(ch)
    return re.sub(r" +", " ", "".join(out)).strip()


def clip(text: str, width: int) -> str:
    text = clean(text)
    if width <= 0:
        return ""
    return text if len(text) <= width else text[: max(0, width - 1)] + "…"


def vis_len(s: str) -> int:
    return len(ANSI.sub("", s))


def clock(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 3600:02d}:{(seconds % 3600) // 60:02d}:{seconds % 60:02d}"


def short(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m{seconds % 60:02d}s"
    return f"{seconds // 3600}h{(seconds % 3600) // 60:02d}m"


def parse_screen(text: str) -> dict:
    """Pull the activity line, the latest reply and any approval prompt out of an agent's visible screen."""
    lines = [l.rstrip() for l in text.splitlines()]
    info = {"activity": "", "elapsed": "", "tokens": "", "reply": "", "doing": "", "prompt": "", "from_agent": False}
    for i, line in enumerate(lines):
        if "Do you want to proceed?" in line or "trust this folder" in line or "Yes, add it" in line:
            ctx = [l.strip(" │") for l in lines[max(0, i - 6): i] if l.strip(" │╌─")]
            info["prompt"] = " ".join(ctx[-3:]) or line.strip()
    for line in lines:
        m = SPINNER.match(line)
        if m and "…" in line:
            info["activity"] = m.group(1).rstrip("…")
            extra = m.group(2) or ""
            t = re.search(r"((?:\d+h )?(?:\d+m )?\d+s)", extra)
            k = re.search(r"↓ ?([\d.]+k?) tokens", extra)
            info["elapsed"] = t.group(1) if t else ""
            info["tokens"] = k.group(1) if k else ""
    prompt_rows = [i for i, l in enumerate(lines) if l.strip().startswith("❯")]
    body_lines = lines[: prompt_rows[-1]] if prompt_rows and prompt_rows[-1] >= len(lines) - 12 else lines
    blocks, cur = [], None
    for line in body_lines:
        s = line.strip()
        if s.startswith("●"):
            cur = [s]
            blocks.append(cur)
        elif cur is not None and line.startswith(("  ", "\t")) and s and not CHROME.search(line) and not SPINNER.match(line):
            cur.append(s)
        elif s and cur is not None:
            cur = None
    for b in blocks:
        joined = " ".join(b)
        if TOOLCALL.match(b[0]) or "⎿" in joined:
            info["doing"] = joined[1:].split("⎿")[0].strip()
        else:
            info["reply"] = joined[1:].strip()
            info["from_agent"] = True  # a real assistant message, not screen text such as the echoed prompt
    if not info["reply"] and not blocks:
        body = [l.strip() for l in body_lines if l.strip() and not CHROME.search(l) and not SPINNER.match(l) and not l.strip().startswith(("⎿", "Tip:", "│", "╌"))]
        info["reply"] = " ".join(body[-2:]) if body else ""
    return info


KIND_LABEL = {"claude": "Claude", "agy": "AGY", "codex": "Codex", "gemini": "Gemini", "cursor": "Cursor"}


def harness_label(kind: str, model: str) -> str:
    """'Claude/opus-5-5': the harness the station runs, then the model, shortened."""
    label = KIND_LABEL.get(kind, kind.upper()) if kind else ""
    short = re.sub(r"^claude-", "", model or "")
    return f"{label}/{short}" if label and short else (label or short)


def file_progress(cwd: str, expected: dict, declared: dict | None = None) -> str:
    """Coloured progress marks: a bar the orchestrator declared in the state file, then files the worker wrote."""
    p = Path(cwd)
    parts = []
    if declared and declared.get("total"):
        total = max(1, int(declared["total"]))
        done = max(0, min(total, int(declared.get("done", 0))))
        width = min(total, 12)
        filled = round(width * done / total)
        parts.append(fg(GREEN) + "█" * (2 * filled) + fg(DIMG) + "█" * (2 * (width - filled)) + RST + fg(250) + f" {done}/{total} {str(declared.get('unit', 'done')).upper()}" + RST)
    if not (p / "BRIEF.md").is_file():
        return "  ".join(parts)
    draft = p / "draft.md"
    if draft.is_file() and not parts:
        try:
            n = len(re.findall(r"^@@@@", draft.read_text(encoding="utf-8", errors="replace"), flags=re.M))
        except OSError:
            n = 0
        total = expected.get(p.name)
        if total:
            n = min(n, total)
            parts.append(fg(GREEN) + "█" * (2 * n) + fg(DIMG) + "█" * (2 * (total - n)) + RST + fg(250) + f" {n}/{total} WRITTEN" + RST)
        else:
            parts.append(fg(250) + f"{n} NOTES WRITTEN" + RST)
    known = {"BRIEF.md", "draft.md"}
    try:
        outputs = sorted(f for f in p.iterdir() if f.is_file() and f.name not in known and not f.name.startswith("."))
    except OSError:
        outputs = []
    for f in outputs[:4]:  # each deliverable the worker has written so far
        parts.append(fg(GREEN) + "✓" + fg(250) + f.stem.upper()[:12] + RST)
    if len(outputs) > 4:
        parts.append(fg(250) + f"+{len(outputs) - 4}" + RST)
    caps = p / "captures"
    if caps.is_dir():
        try:
            n_src = sum(1 for _ in caps.iterdir())
        except OSError:
            n_src = 0
        if n_src:
            parts.append(fg(250) + f"{n_src} SOURCES" + RST)
    return "  ".join(parts)


def human(n: float) -> str:
    """12345 -> 12.3k, 1234567 -> 1.23M."""
    n = float(n)
    if n >= 1e9:
        return f"{n / 1e9:.2f}B"
    if n >= 1e7:
        return f"{n / 1e6:.1f}M"
    if n >= 1e6:
        return f"{n / 1e6:.2f}M"
    if n >= 1e4:
        return f"{n / 1e3:.0f}k"
    if n >= 1e3:
        return f"{n / 1e3:.1f}k"
    return str(int(n))


class TokenMeter:
    """Sums token usage from Claude Code session transcripts (JSONL), reading only what was appended."""

    def __init__(self):
        self.files: dict[str, dict] = {}

    def _read(self, path: str) -> None:
        st = self.files.setdefault(path, {"pos": 0, "buf": b"", "msgs": {}})
        try:
            size = os.path.getsize(path)
            if size < st["pos"]:
                st.update(pos=0, buf=b"", msgs={})
            if size == st["pos"]:
                return
            with open(path, "rb") as f:
                f.seek(st["pos"])
                data = st["buf"] + f.read()
                st["pos"] = f.tell()
        except OSError:
            return
        lines = data.split(b"\n")
        st["buf"] = lines.pop()  # keep a partial last line for the next read
        for raw in lines:
            if b'"usage"' not in raw:
                continue
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            m = d.get("message")
            u = m.get("usage") if isinstance(m, dict) else None
            if not isinstance(u, dict):
                continue
            mid = m.get("id") or d.get("uuid")
            if isinstance(m.get("model"), str) and m["model"] and "/subagents/" not in path:
                st["model"] = m["model"]  # the latest model the session answered with
            tup = (int(u.get("input_tokens") or 0), int(u.get("cache_creation_input_tokens") or 0),
                   int(u.get("cache_read_input_tokens") or 0), int(u.get("output_tokens") or 0))
            old = st["msgs"].get(mid)  # one message is written once per content block: count it once
            if old is None or tup[3] >= old[3]:
                st["msgs"][mid] = tup

    def scan(self, paths) -> None:
        for p in paths:
            self._read(p)

    def model(self, paths) -> str:
        """The model named in the session's own transcript (not its subagents'), or an empty string."""
        for p in paths:
            if "/subagents/" not in p and self.files.get(p, {}).get("model"):
                return self.files[p]["model"]
        return ""

    def total(self, paths) -> tuple[int, int, int, int]:
        tot = [0, 0, 0, 0]
        for p in paths:
            for tup in self.files.get(p, {}).get("msgs", {}).values():
                for i in range(4):
                    tot[i] += tup[i]
        return tuple(tot)


class Monitor:
    def __init__(self, args):
        self.args = args
        self.me = os.environ.get("HERDR_PANE_ID", "")
        self.since: dict[str, tuple[str, float]] = {}
        self.started = time.time()
        self.tick = 0
        self.regions: list[tuple[int, int, int, int, str, str]] = []  # row1,row2,x1,x2,pane,name
        self.keys: dict[str, tuple[str, str]] = {}
        self.toast = ("", 0.0)
        self.comm: list[tuple[float, str, str, int]] = []  # time, station, text, colour
        self.last_reply: dict[str, str] = {}
        self.last_state: dict[str, str] = {}
        self.meter = TokenMeter()
        self.tok_scanned = 0.0
        self.tok_paths: set[str] = set()
        self.tok_agent: dict[str, list[str]] = {}
        self.tok_sessions = 0
        self.expected = {}
        if args.roster and Path(args.roster).is_file():
            try:
                self.expected = {k: len(v) for k, v in json.loads(Path(args.roster).read_text())["groups"].items()}
            except Exception:
                self.expected = {}

    def state_file(self) -> dict:
        if self.args.state and Path(self.args.state).is_file():
            try:
                return json.loads(Path(self.args.state).read_text())
            except Exception:
                return {}
        return {}

    def refresh_tokens(self, st: dict, mine: list) -> None:
        """Every few seconds, read new transcript lines for the mission's sessions and the live agents."""
        if time.time() - self.tok_scanned < 8:
            return
        base = os.path.expanduser("~/.claude/projects")
        paths: set[str] = set()
        for g in st.get("token_globs", []):
            paths.update(glob.glob(os.path.expanduser(g), recursive=True))
        per: dict[str, list[str]] = {}
        for a in mine:
            sid = (a.get("agent_session") or {}).get("value")
            if sid and re.fullmatch(r"[0-9a-fA-F-]{8,}", sid):
                files = glob.glob(f"{base}/*/{sid}.jsonl") + glob.glob(f"{base}/*/{sid}/**/*.jsonl", recursive=True)
                per[a["pane_id"]] = files
                paths.update(files)
        self.meter.scan(paths)
        self.tok_paths, self.tok_agent = paths, per
        self.tok_sessions = sum(1 for p in paths if "/subagents/" not in p)
        self.tok_scanned = time.time()

    def focus(self, pane: str, name: str) -> None:
        sh("herdr", "agent", "focus", pane)
        self.toast = (f"SWITCHED TO {name.upper()}", time.time() + 4)

    # ---------------------------------------------------------------- frame
    def frame(self) -> str:
        cols, rows = shutil.get_terminal_size((100, 40))
        cols = max(56, cols)
        inner = cols - 2
        st = self.state_file()
        labels = st.get("labels", {})
        progress = st.get("progress", {})
        agents = (jget("herdr", "agent", "list") or {}).get("agents", [])
        wslabel = {w["workspace_id"]: (w.get("label") or w["workspace_id"]) for w in (jget("herdr", "workspace", "list") or {}).get("workspaces", [])}
        now = time.time()
        mine = [a for a in agents if (self.args.all or a["workspace_id"] == self.args.workspace) and a["pane_id"] != self.me]
        others = [a for a in agents if a not in mine and a["pane_id"] != self.me]
        with ThreadPoolExecutor(max_workers=8) as pool:
            screens = dict(zip([a["pane_id"] for a in mine], pool.map(lambda a: parse_screen(sh("herdr", "pane", "read", a["pane_id"], "--source", "visible")), mine)))
        for a in mine:
            s = a.get("agent_status", "unknown")
            scr0 = screens[a["pane_id"]]
            said = scr0["from_agent"] or a.get("agent") != "claude"  # only the agent's own words count
            if s == "idle" and said and re.search(r"(^|\s)DONE\s+\S+", scr0["reply"]):
                s = "done"
            a["_state"] = s if s in STATE else "unknown"
            orch = st.get("orchestrator_pane")
            is_orch = (a["pane_id"] == orch) if orch else (not a.get("name") and a["workspace_id"] == self.args.workspace)
            a["_name"] = a.get("name") or ("orchestrator" if is_orch else (a.get("terminal_title_stripped") or a["pane_id"]))
            pane = a["pane_id"]
            if pane not in self.since or self.since[pane][0] != a["_state"]:
                self.since[pane] = (a["_state"], now)
            # comm loop: log new replies and state changes
            reply = clean(screens[pane]["reply"]) if (screens[pane]["from_agent"] or a.get("agent") != "claude") else ""
            if reply and reply != self.last_reply.get(pane) and a["_name"] != "orchestrator":
                if pane in self.last_reply or a["_state"] in ("done", "blocked"):
                    self.comm.append((now, a["_name"], reply, STATE[a["_state"]][0]))
                self.last_reply[pane] = reply
            if pane in self.last_state and self.last_state[pane] != a["_state"]:
                self.comm.append((now, a["_name"], f"status changed to {STATE[a['_state']][1]}", STATE[a["_state"]][0]))
            self.last_state[pane] = a["_state"]
        self.comm = self.comm[-200:]
        self.refresh_tokens(st, mine)
        counts = {k: sum(1 for a in mine if a["_state"] == k) for k in STATE}
        mine.sort(key=lambda a: (ORDER.index(a["_state"]), a["_name"] == "orchestrator", a["_name"]))

        rowsout: list[tuple[str, list]] = []  # (line, [(x1, x2, pane, name)])
        frame_c = fg(FRAME)

        def put(line: str = "", regions: list | None = None) -> None:
            rowsout.append((line, regions or []))

        def boxed(content: str = "", pane: str = "", name: str = "", left: str = "│", right: str = "│") -> None:
            body = content + " " * max(0, inner - vis_len(content))
            put(frame_c + left + RST + body + frame_c + right + RST, [(1, cols, pane, name)] if pane else [])

        def rule(lc: str, title: str, rc: str, fill: str = "─") -> None:
            t = f" {title} " if title else ""
            put(frame_c + lc + fill * 2 + RST + (BOLD + fg(CYAN) + t + RST if t else "") + frame_c + fill * max(0, inner - 2 - len(t)) + rc + RST)

        # ============ header
        ws_name = "ALL WORKSPACES" if self.args.all else clip(wslabel.get(self.args.workspace, self.args.workspace), 20).upper()
        put(frame_c + "╔" + "═" * inner + "╗" + RST)
        left = f" {BOLD}{fg(WHITE)}◢◤ MISSION CONTROL ◥◣{RST}  {fg(CYAN)}{ws_name}{RST}"
        live = fg(GREEN) + ("●" if self.tick % 2 == 0 else "○") + " LIVE" + RST
        right = f"{fg(250)}LOCAL {time.strftime('%H:%M:%S')}{RST}  {live} "
        boxed(left + " " * max(1, inner - vis_len(left) - vis_len(right)) + right, left="║", right="║")
        start = st.get("mission_start") or self.started
        left = f" {fg(GREY)}MISSION{RST}  {BOLD}{fg(229)}{clip(st.get('title', 'AGENT OPERATIONS'), inner - 40).upper()}{RST}"
        right = f"{fg(GREY)}MISSION CLOCK{RST} {BOLD}{fg(AMBER)}T+{clock(now - start)}{RST} "
        boxed(left + " " * max(1, inner - vis_len(left) - vis_len(right)) + right, left="║", right="║")
        if self.tok_paths:
            t_in, t_cw, t_cr, t_out = self.meter.total(self.tok_paths)
            total = t_in + t_cw + t_cr + t_out
            big = bg(AMBER) + fg(16) + BOLD + f"  {human(total)}  " + RST
            parts = f"{fg(WHITE)}{human(t_out)}{RST}{fg(GREY)} output · {RST}{fg(WHITE)}{human(t_in + t_cw)}{RST}{fg(GREY)} input · {RST}{fg(WHITE)}{human(t_cr)}{RST}{fg(GREY)} cached re-reads · {RST}{fg(WHITE)}{self.tok_sessions}{RST}{fg(GREY)} sessions{RST}"
            line = f" {fg(GREY)}TOKENS USED{RST} {big}  {parts}"
            if vis_len(line) > inner:
                line = f" {fg(GREY)}TOKENS USED{RST} {big}  {fg(WHITE)}{human(t_out)}{RST}{fg(GREY)} out · {RST}{fg(WHITE)}{human(t_in + t_cw)}{RST}{fg(GREY)} in · {RST}{fg(WHITE)}{human(t_cr)}{RST}{fg(GREY)} cached{RST}"
            boxed(line, left="║", right="║")
        else:
            boxed(f" {fg(GREY)}TOKENS USED{RST}  {fg(240)}calculating…{RST}", left="║", right="║")
        put(frame_c + "╠" + "═" * inner + "╣" + RST)
        # flight status banner
        if counts["blocked"]:
            lamp = bg(RED) + fg(WHITE) + BOLD + "   HOLD   " + RST
            msg = fg(RED) + BOLD + f"{counts['blocked']} STATION{'S' if counts['blocked'] > 1 else ''} WAITING FOR YOUR APPROVAL" + RST
        elif counts["working"]:
            lamp = bg(28) + fg(WHITE) + BOLD + "    GO    " + RST
            msg = fg(GREEN) + f"{counts['working']} STATION{'S' if counts['working'] > 1 else ''} ACTIVE, ALL NOMINAL" + RST
        elif mine:
            lamp = bg(24) + fg(WHITE) + BOLD + " STANDBY  " + RST
            msg = fg(CYAN) + "NO STATION ACTIVE" + RST
        else:
            lamp = bg(DIMG) + fg(WHITE) + BOLD + " NO DATA  " + RST
            msg = fg(GREY) + "NO STATIONS IN THIS WORKSPACE" + RST
        boxed(f" {fg(GREY)}FLIGHT STATUS{RST}  {lamp}  {msg}", left="║", right="║")
        boxed(left="║", right="║")
        # counter gauges
        gauges = [("ACTIVE", counts["working"], GREEN, 22), ("HOLD", counts["blocked"], RED, 88), ("COMPLETE", counts["done"], CYAN, 24), ("STANDBY", counts["idle"] + counts["unknown"], GREY, 240)]
        gw = max(10, min(18, (inner - 2) // 4 - 1))
        r1 = r2 = " "
        for title, n, colour, back in gauges:
            on = n > 0
            b_, f_ = (back, WHITE) if on else (235, 240)
            r1 += bg(b_) + fg(f_) + BOLD + str(n).center(gw) + RST + " "
            r2 += bg(b_) + fg(colour if on else 240) + title.center(gw) + RST + " "
        boxed(r1, left="║", right="║")
        boxed(r2, left="║", right="║")
        stages = st.get("stages") or []
        if stages or st.get("now"):
            boxed(left="║", right="║")
        if stages:
            bits = []
            for i, s in enumerate(stages, 1):
                state = s.get("state", "todo")
                nm = s["name"].upper()
                if state == "done":
                    bits.append(fg(GREEN) + f"✔ {nm}" + RST)
                elif state == "active":
                    bits.append(bg(AMBER) + fg(16) + BOLD + f" ● {nm} " + RST)
                else:
                    bits.append(fg(240) + f"○ {nm}" + RST)
            line = f" {fg(GREY)}PHASE{RST}  " + (fg(240) + " ━▶ " + RST).join(bits)
            if vis_len(line) > inner:
                line = f" {fg(GREY)}PHASE{RST}  " + (fg(240) + "▶" + RST).join(bits)
            boxed(line, left="║", right="║")
        if st.get("now"):
            boxed(f" {fg(GREY)}NOW{RST}    {fg(252)}{clip(st['now'], inner - 9)}{RST}", left="║", right="║")
        put(frame_c + "╚" + "═" * inner + "╝" + RST)

        # ============ GO / NO-GO strip
        self.keys = {}
        for i, a in enumerate(mine, 1):
            a["_key"] = str(i) if i <= 9 else ""
            if a["_key"]:
                self.keys[a["_key"]] = (a["pane_id"], a["_name"])
        if mine:
            rule("┌", "GO / NO-GO", "┐")
            line, regs, x = "", [], 2
            chips_rows: list[tuple[str, list]] = []
            for a in mine:
                colour, _, word, light = STATE[a["_state"]]
                label = clip(a["_name"], 12).upper()
                plain = f" {a['_key'] or '·'} {label} {light} {word} "
                chip = bg(235) + fg(GREY) + f" {a['_key'] or '·'} " + fg(WHITE) + BOLD + label + RST + bg(235) + " " + fg(colour) + BOLD + f"{light} {word} " + RST
                if x + len(plain) + 1 > inner:
                    chips_rows.append((line, regs))
                    line, regs, x = "", [], 2
                line += " " + chip
                regs.append((x + 1, x + len(plain), a["pane_id"], a["_name"]))
                x += len(plain) + 1
            if line:
                chips_rows.append((line, regs))
            for line, regs in chips_rows:
                body = line + " " * max(0, inner - vis_len(line))
                put(frame_c + "│" + RST + body + frame_c + "│" + RST, regs)
            put(frame_c + "└" + "─" * inner + "┘" + RST)

        # ============ stations
        footer_rows = 2 + (1 if others else 0)
        used = len(rowsout)
        avail = rows - used - footer_rows
        comm_min = 5 if avail > 30 else (4 if avail > 18 else 0)
        station_budget = avail - comm_min - 2  # panel borders
        n_active = sum(1 for a in mine if a["_state"] in ("working", "blocked"))
        n_other = len(mine) - n_active
        detail = 3  # 3 = full, 2 = no DOING/SAID on finished, 1 = two lines each, 0 = one line each
        for level, need in ((3, n_active * 5 + n_other * 3), (2, n_active * 4 + n_other * 2), (1, len(mine) * 2), (0, len(mine))):
            detail = level
            if need <= station_budget:
                break
        textw = inner - 7
        rule("┌", "STATIONS", "┐")
        if not mine:
            boxed(f" {fg(GREY)}no agents in this workspace{RST}")
        for a in mine:
            pane, name, state = a["pane_id"], a["_name"], a["_state"]
            colour, word, _, light = STATE[state]
            scr = screens[pane]
            task = labels.get(name) or ("this session, directing the others" if name == "orchestrator" else (a.get("terminal_title_stripped") or ""))
            lamp = fg(colour) + (SPIN[self.tick % len(SPIN)] if state == "working" else light) + RST
            keytag = bg(DIMG) + fg(WHITE) + BOLD + f" {a['_key'] or '·'} " + RST
            badge = (bg(RED) + fg(WHITE) if state == "blocked" else bg(235) + fg(colour)) + BOLD + f" {word:^8} " + RST
            ws = f"{fg(GREY)}[{clip(wslabel.get(a['workspace_id'], ''), 10)}]{RST} " if self.args.all else ""
            head = f" {lamp} {keytag} {ws}{BOLD}{fg(WHITE)}{clip(name, 13).upper():<13}{RST} {badge}"
            rec = st.get("harness", {}).get(name, {})  # what mc.py worker recorded, else the transcript's model
            hl = harness_label(rec.get("kind") or a.get("agent") or "", rec.get("model") or self.meter.model(self.tok_agent.get(pane, [])))
            if hl:
                head += f" {fg(GREY)}{clip(hl, 22)}{RST}"
            room = inner - vis_len(head) - 2
            head += f" {fg(250)}{clip(task, room)}{RST}" if task and room > 6 else ""
            boxed(head, pane, name)
            if detail == 0:
                continue
            age = short(now - self.since[pane][1])
            if state == "blocked":
                boxed(f"       {bg(RED)}{fg(WHITE)}{BOLD} YOUR APPROVAL NEEDED {RST} {fg(250)}click here or press {a['_key'] or 'its number'}{RST}", pane, name)
                if detail >= 2:
                    boxed(f"       {fg(210)}{clip(scr['prompt'] or scr['doing'] or 'open the station to see the question', textw)}{RST}", pane, name)
            elif state == "working":
                tele = [fg(colour) + SWEEP[self.tick % len(SWEEP)] + RST]
                if scr["elapsed"]:
                    tele.append(f"{fg(GREY)}STEP {RST}{fg(WHITE)}{scr['elapsed']}{RST}")
                if self.tok_agent.get(pane):
                    tele.append(f"{fg(GREY)}TOKENS {RST}{fg(WHITE)}{human(sum(self.meter.total(self.tok_agent[pane])))}{RST}")
                elif scr["tokens"]:
                    tele.append(f"{fg(GREY)}TOKENS {RST}{fg(WHITE)}{scr['tokens']}{RST}")
                if scr["activity"]:
                    tele.append(f"{fg(AMBER)}{clip(scr['activity'], 16).upper()}{RST}")
                prog = file_progress(a.get("cwd", ""), self.expected, progress.get(name))
                line = "       " + "  ".join(tele)
                if prog and vis_len(line) + vis_len(prog) + 3 <= inner:
                    boxed(line + "   " + prog, pane, name)
                else:
                    boxed(line, pane, name)
                    if prog and detail >= 2:
                        boxed("       " + prog, pane, name)
                if detail >= 2 and scr["doing"]:
                    boxed(f"       {fg(81)}▸ DOING{RST} {fg(252)}{clip(scr['doing'], textw - 8)}{RST}", pane, name)
                if detail >= 2 and scr["reply"]:
                    boxed(f"       {fg(213)}▸ SAID {RST} {fg(252)}{clip(scr['reply'], textw - 8)}{RST}", pane, name)
            else:
                prog = file_progress(a.get("cwd", ""), self.expected, progress.get(name))
                used = f"{human(sum(self.meter.total(self.tok_agent[pane])))} tokens · " if self.tok_agent.get(pane) else ""
                tail = f"{fg(240)}{used}{word.lower()} for {age}{RST}"
                line = "       " + (prog + "   " if prog else "") + tail
                if vis_len(line) > inner:
                    line = "       " + (prog or tail)
                boxed(line, pane, name)
                if detail >= 3 and scr["reply"]:
                    boxed(f"       {fg(213)}▸ SAID {RST} {fg(252)}{clip(scr['reply'], textw - 8)}{RST}", pane, name)
        put(frame_c + "└" + "─" * inner + "┘" + RST)

        # ============ comm loop
        avail = rows - len(rowsout) - footer_rows
        if avail >= 4:
            n = min(max(1, avail - 2), 12)
            rule("┌", "COMM LOOP · LATEST REPLIES", "┐")
            entries = self.comm[-n:]
            if not entries:
                boxed(f" {fg(240)}listening… replies from the stations appear here{RST}")
            for ts, name, text, colour in entries:
                stamp = time.strftime("%H:%M:%S", time.localtime(ts))
                boxed(f" {fg(240)}{stamp}{RST}  {fg(colour)}{BOLD}{clip(name, 11).upper():<11}{RST} {fg(252)}{clip(text, inner - 25)}{RST}")
            put(frame_c + "└" + "─" * inner + "┘" + RST)

        # ============ footer
        footer: list[str] = []
        if others:
            byws: dict[str, list] = {}
            for a in others:
                byws.setdefault(a["workspace_id"], []).append(a)
            bits = []
            for wid, lst in sorted(byws.items(), key=lambda kv: wslabel.get(kv[0], kv[0])):
                w = sum(1 for a in lst if a.get("agent_status") == "working")
                b = sum(1 for a in lst if a.get("agent_status") == "blocked")
                mark = (fg(RED) + f"■{b} " + RST if b else "") + (fg(GREEN) + f"●{w}" + RST if w else fg(240) + f"○{len(lst)}" + RST)
                bits.append(f"{fg(250)}{clip(wslabel.get(wid, wid), 13)}{RST} {mark}")
            line = f" {fg(GREY)}OTHER WORKSPACES {RST}" + "  ".join(bits)
            while vis_len(line) > cols - 2 and bits:
                bits.pop()
                line = f" {fg(GREY)}OTHER WORKSPACES {RST}" + "  ".join(bits) + fg(GREY) + " …" + RST
            footer.append(line)
        if self.toast[0] and time.time() < self.toast[1]:
            footer.append(" " + bg(28) + fg(WHITE) + BOLD + f" ▶ {self.toast[0]} " + RST)
        else:
            footer.append(f" {bg(DIMG)}{fg(WHITE)} CLICK {RST}{fg(GREY)} a station or press its {RST}{bg(DIMG)}{fg(WHITE)} NUMBER {RST}{fg(GREY)} to switch to it {RST}{bg(DIMG)}{fg(WHITE)} Q {RST}{fg(GREY)} quit{RST}")
        footer.append(clip_ansi(f" {fg(GREEN)}● ACTIVE{RST}{fg(GREY)} working  {RST}{fg(RED)}■ HOLD{RST}{fg(GREY)} needs you  {RST}{fg(CYAN)}✔ COMPLETE{RST}{fg(GREY)} finished  {RST}{fg(GREY)}○ STANDBY idle{RST}", cols))

        body_rows = rows - len(footer)
        if len(rowsout) > body_rows:
            rowsout = rowsout[: max(1, body_rows - 1)] + [(fg(GREY) + f" … {len(rowsout) - body_rows + 1} more lines: make this pane taller" + RST, [])]
        self.regions = []
        for i, (_, regs) in enumerate(rowsout, start=1):
            for x1, x2, pane, name in regs:
                self.regions.append((i, i, x1, x2, pane, name))
        out = [l for l, _ in rowsout] + [""] * max(0, body_rows - len(rowsout)) + footer
        self.tick += 1
        return E + "H" + "\n".join(l + E + "K" for l in out[:rows]) + E + "J"

    def handle(self, data: bytes) -> bool:
        """Process key and mouse input. Returns False to quit."""
        for m in MOUSE.finditer(data):
            button, x, y, kind = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)
            if kind == b"M" and button & 3 == 0 and not button & 64:  # left press, not wheel
                for r1, r2, x1, x2, pane, name in self.regions:
                    if r1 <= y <= r2 and x1 <= x <= x2:
                        self.focus(pane, name)
                        break
        rest = MOUSE.sub(b"", data)
        for ch in rest.decode("utf-8", "ignore"):
            if ch in ("q", "Q", "\x03"):
                return False
            if ch in self.keys:
                self.focus(*self.keys[ch])
        return True


def clip_ansi(s: str, width: int) -> str:
    """Clip a string that contains ANSI colour codes to a visible width."""
    out, seen, i = [], 0, 0
    while i < len(s) and seen < width:
        m = ANSI.match(s, i)
        if m:
            out.append(m.group(0))
            i = m.end()
            continue
        out.append(s[i])
        seen += 1
        i += 1
    return "".join(out) + RST


def main() -> int:
    ap = argparse.ArgumentParser(description="Mission-control style, clickable live board for Herdr agents.")
    ap.add_argument("--interval", type=float, default=3.0)
    ap.add_argument("--all", action="store_true", help="show agents of every workspace as stations")
    ap.add_argument("--workspace", default=os.environ.get("HERDR_WORKSPACE_ID", ""))
    ap.add_argument("--roster", default="", help="optional JSON {groups: {worker: [items]}} for progress bars")
    ap.add_argument("--state", default="", help="optional JSON with title, now, mission_start, stages and labels")
    ap.add_argument("--once", action="store_true", help="draw one frame and exit (for testing)")
    args = ap.parse_args()
    if not args.state and args.workspace:
        base = Path(os.environ.get("XDG_STATE_HOME") or "~/.local/state").expanduser()
        args.state = str(base / "herdr-mission-control" / args.workspace / "state.json")
    mon = Monitor(args)
    if args.once:
        sys.stdout.write(mon.frame() + RST + "\n")
        return 0
    fd = sys.stdin.fileno()
    interactive = termios is not None and sys.stdin.isatty()
    old = termios.tcgetattr(fd) if interactive else None

    def restore(*_):
        sys.stdout.write(E + "?1000l" + E + "?1006l" + E + "?25h" + RST + "\n")
        sys.stdout.flush()
        if old is not None:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)

    def bail(*_):
        restore()
        os._exit(0)

    signal.signal(signal.SIGTERM, bail)
    signal.signal(signal.SIGHUP, bail)
    try:
        if interactive:
            tty.setcbreak(fd)
        sys.stdout.write(E + "?25l" + E + "2J" + E + "?1000h" + E + "?1006h")
        running = True
        while running:
            sys.stdout.write(mon.frame())
            sys.stdout.flush()
            deadline = time.time() + args.interval
            while running and time.time() < deadline:
                if not interactive:
                    time.sleep(max(0.0, deadline - time.time()))
                    break
                ready, _, _ = select.select([fd], [], [], max(0.0, min(0.25, deadline - time.time())))
                if ready:
                    data = os.read(fd, 4096)
                    if not data:
                        running = False
                        break
                    running = mon.handle(data)
                    if mon.toast[0] and time.time() < mon.toast[1] - 3.5:
                        break  # redraw at once so the click is acknowledged
    except KeyboardInterrupt:
        pass
    finally:
        restore()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
