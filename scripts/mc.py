#!/usr/bin/env python3
"""mc.py: set up and run Herdr mission control.

Layout it creates (and adopts if it is already there):

    tab 1 (yours)                     tab "agents"
    +-----------------+-----------+   +------+------+------+------+
    | orchestrator    | monitor   |   | w1   | w3   | w2   | w4   |
    | (this session)  | (board)   |   +------+------+------+------+
    |      58%        |   42%     |   | w5   | w6   | w7   | w8   |
    +-----------------+-----------+   +------+------+------+------+

Commands (run from the orchestrator's pane, inside Herdr):

    mc.py setup --title "..." [--stages "Research,Review,Build,Verify"] [--workers-dir DIR] [--reset]
    mc.py worker NAME --task "what it does" [--kind claude] [--brief FILE] [--subagent NAME|PATH] [--prompt TEXT] [--allow-dir DIR] [-- AGENT ARGS...]
    mc.py now "plain-words status line"
    mc.py stage NAME [done|active|todo]      (no state given: NAME becomes active, earlier ones done)
    mc.py stages "A,B,C"                      (define the phase strip)
    mc.py label NAME "what it does"
    mc.py progress NAME DONE TOTAL [--unit notes]
    mc.py complete ["closing status line"]
    mc.py status [--json]
    mc.py watch [NAME ...] [--minutes 60]     (blocks until a worker needs you or all have settled)
    mc.py restart-monitor
    mc.py teardown [--monitor] [--force]
    mc.py where

State lives in ~/.local/state/herdr-mission-control/<workspace id>/ (state.json for the
monitor, panes.json for the layout). Only panes this script created or adopted are ever closed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
MONITOR = SKILL / "scripts" / "monitor.py"
STATE_HOME = Path(os.environ.get("XDG_STATE_HOME") or "~/.local/state").expanduser() / "herdr-mission-control"
MONITOR_RATIO = "0.58"  # share of the width the orchestrator keeps; the monitor gets the rest
PER_TAB = 8


def die(msg: str, code: int = 1) -> None:
    print(f"mc: {msg}", file=sys.stderr)
    raise SystemExit(code)


def herdr(*args: str, timeout: float = 40.0) -> tuple[bool, dict]:
    """Run a herdr command and return (ok, result-or-error)."""
    try:
        cp = subprocess.run(("herdr",) + args, capture_output=True, text=True, timeout=timeout)
    except Exception as exc:  # herdr missing or timed out
        return False, {"code": "exec", "message": str(exc)}
    text = cp.stdout.strip() or cp.stderr.strip()
    try:
        data = json.loads(text)
    except ValueError:
        return cp.returncode == 0, {"raw": text}
    if "error" in data:
        return False, data["error"]
    return True, data.get("result", {})


def require_herdr() -> tuple[str, str]:
    if os.environ.get("HERDR_ENV") != "1":
        die("not inside Herdr (HERDR_ENV is not 1). Mission control only runs in a Herdr pane.")
    ws, pane = os.environ.get("HERDR_WORKSPACE_ID", ""), os.environ.get("HERDR_PANE_ID", "")
    if not ws or not pane:
        die("HERDR_WORKSPACE_ID or HERDR_PANE_ID is missing.")
    return ws, pane


def mission_dir(ws: str) -> Path:
    d = STATE_HOME / ws
    d.mkdir(parents=True, exist_ok=True)
    return d


def load(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def save(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.replace(tmp, path)  # atomic: the monitor re-reads this file every few seconds


def panes_in(ws: str) -> list[dict]:
    ok, res = herdr("pane", "list", "--workspace", ws)
    return res.get("panes", []) if ok else []


def agents_in(ws: str) -> list[dict]:
    ok, res = herdr("agent", "list")
    return [a for a in res.get("agents", []) if a.get("workspace_id") == ws] if ok else []


def visible(pane: str) -> str:
    try:
        return subprocess.run(("herdr", "pane", "read", pane, "--source", "visible"), capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return ""


def encode_project(path: Path) -> str:
    """Claude Code's folder name for a working directory under ~/.claude/projects."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


# ------------------------------------------------------------------ setup
def start_monitor(pane: str, state_path: Path) -> None:
    if "MISSION CONTROL" in visible(pane):
        herdr("pane", "send-text", pane, "q")
        time.sleep(1.2)
    every = " --all" if load(state_path).get("all") else ""
    herdr("pane", "run", pane, f"clear && python3 {MONITOR} --state {state_path}{every}")


def cmd_setup(args) -> None:
    ws, caller = require_herdr()
    d = mission_dir(ws)
    state_path, panes_path = d / "state.json", d / "panes.json"
    st = {} if args.reset else load(state_path)
    panes = {} if args.reset else load(panes_path)
    workers_dir = Path(args.workers_dir).expanduser().resolve() if args.workers_dir else Path(st.get("workers_dir") or d / "workers")
    workers_dir.mkdir(parents=True, exist_ok=True)

    st.setdefault("mission_start", int(time.time()))
    if args.title:
        st["title"] = args.title
    st.setdefault("title", "Agent operations")
    if args.now:
        st["now"] = args.now
    if args.stages:
        names = [s.strip() for s in args.stages.split(",") if s.strip()]
        st["stages"] = [{"name": n, "state": "active" if i == 0 else "todo"} for i, n in enumerate(names)]
    st["orchestrator_pane"] = caller
    if args.all:
        st["all"] = True  # show the agents of every workspace in this Herdr instance as stations
    st["workers_dir"] = str(workers_dir)
    st.setdefault("labels", {}).setdefault("orchestrator", "This session: directing the agents")
    st.setdefault("progress", {})
    # token total: this session, plus every Claude Code session started in the workers folder
    globs = set(st.get("token_globs", []))
    me = next((a for a in agents_in(ws) if a["pane_id"] == caller), None)
    sid = ((me or {}).get("agent_session") or {}).get("value")
    if sid:
        globs.add(f"~/.claude/projects/*/{sid}.jsonl")
        globs.add(f"~/.claude/projects/*/{sid}/**/*.jsonl")
    globs.add(f"~/.claude/projects/{encode_project(workers_dir)}*/**/*.jsonl")
    st["token_globs"] = sorted(globs)
    save(state_path, st)

    existing = {p["pane_id"]: p for p in panes_in(ws)}
    my_tab = existing.get(caller, {}).get("tab_id") or os.environ.get("HERDR_TAB_ID", "")
    # monitor pane: keep ours, adopt one labelled "monitor" in this tab, or open it on the right
    mon = panes.get("monitor")
    how = "kept"
    if mon not in existing:
        mon = next((p["pane_id"] for p in existing.values() if p.get("label") == "monitor" and p.get("tab_id") == my_tab), None)
        how = "adopted"
    if not mon:
        ok, res = herdr("pane", "split", caller, "--direction", "right", "--ratio", MONITOR_RATIO, "--cwd", str(d), "--no-focus")
        if not ok:
            die(f"could not open the monitor pane: {res}")
        mon = res["pane"]["pane_id"]
        herdr("pane", "rename", mon, "monitor")
        how = "created"
        time.sleep(1.0)
    panes["monitor"] = mon
    start_monitor(mon, state_path)

    # agents tab: keep ours, adopt one labelled "agents", or create it
    ok, res = herdr("tab", "list", "--workspace", ws)
    tabs = {t["tab_id"]: t for t in res.get("tabs", [])} if ok else {}
    tab = panes.get("agents_tab")
    tab_how = "kept"
    if tab not in tabs:
        tab = next((t["tab_id"] for t in tabs.values() if t.get("label") == "agents"), None)
        tab_how = "adopted"
        panes["root_free"] = None
    if not tab:
        ok, res = herdr("tab", "create", "--workspace", ws, "--cwd", str(workers_dir), "--label", "agents", "--no-focus")
        if not ok:
            die(f"could not create the agents tab: {res}")
        tab = res["tab"]["tab_id"]
        panes["root_free"] = res["root_pane"]["pane_id"]
        tab_how = "created"
    panes["agents_tab"] = tab
    panes.setdefault("workers", [])
    save(panes_path, panes)
    print(json.dumps({"monitor_pane": mon, "monitor": how, "agents_tab": tab, "agents": tab_how,
                      "state": str(state_path), "workers_dir": str(workers_dir)}, indent=1))


# ------------------------------------------------------------------ workers
def largest(panes: list[dict], ws_pane: str) -> tuple[str, str]:
    """The roomiest pane in a tab and the direction that keeps its halves readable."""
    ok, res = herdr("pane", "layout", "--pane", ws_pane)
    rects = {p["pane_id"]: p["rect"] for p in res.get("layout", {}).get("panes", [])} if ok else {}
    ids = [p["pane_id"] for p in panes if p["pane_id"] in rects] or [panes[0]["pane_id"]]
    best = max(ids, key=lambda i: rects.get(i, {}).get("width", 1) * rects.get(i, {}).get("height", 1))
    r = rects.get(best, {"width": 100, "height": 20})
    return best, ("right" if r["width"] >= 2.2 * r["height"] else "down")


def next_slot(ws: str, panes: dict, cwd: Path) -> tuple[str, bool]:
    """Return (pane id, reused) for the next worker, keeping the agents tab as a 4 by 2 grid."""
    tab = panes.get("agents_tab")
    in_tab = [p for p in panes_in(ws) if p["tab_id"] == tab]
    ids = {p["pane_id"] for p in in_tab}
    mine = [w["pane"] for w in panes.get("workers", []) if w.get("tab") == tab and w["pane"] in ids]
    if not in_tab or len(mine) >= PER_TAB:
        n = 1 + sum(1 for t in (herdr("tab", "list", "--workspace", ws)[1].get("tabs", [])) if str(t.get("label", "")).startswith("agents"))
        ok, res = herdr("tab", "create", "--workspace", ws, "--cwd", str(cwd), "--label", "agents" if n == 1 else f"agents {n}", "--no-focus")
        if not ok:
            die(f"could not create an agents tab: {res}")
        panes["agents_tab"] = res["tab"]["tab_id"]
        panes["root_free"] = None
        return res["root_pane"]["pane_id"], True
    root = panes.get("root_free")
    if root and root in ids:
        panes["root_free"] = None
        return root, True
    k = len(mine)
    if k == 0:
        target, direction = largest(in_tab, in_tab[0]["pane_id"])
    elif k < 4:
        target, direction = mine[{1: 0, 2: 0, 3: 1}[k]], "right"   # columns end up as w1 w3 w2 w4, equal widths
    else:
        column_order = [mine[0], mine[2], mine[1], mine[3]]
        target, direction = column_order[k - 4], "down"
    ok, res = herdr("pane", "split", target, "--direction", direction, "--cwd", str(cwd), "--no-focus")
    if not ok:
        target, direction = largest(in_tab, in_tab[0]["pane_id"])
        ok, res = herdr("pane", "split", target, "--direction", direction, "--cwd", str(cwd), "--no-focus")
        if not ok:
            die(f"could not open a pane for the worker: {res}")
    return res["pane"]["pane_id"], False


def status_of(name: str) -> str:
    ok, res = herdr("agent", "get", name)
    return res.get("agent", {}).get("agent_status", "unknown") if ok else "missing"


def find_subagent(ref: str) -> Path:
    """A Claude Code subagent definition, by path or by name: the project's .claude/agents, then
    ~/.claude/agents, then installed plugins (first match)."""
    direct = Path(ref).expanduser()
    if direct.is_file():
        return direct
    names = [f"{ref}.md", f"{ref}-agent.md"]
    roots = [Path.cwd() / ".claude" / "agents", Path.home() / ".claude" / "agents"]
    for root in roots:
        for n in names:
            if (root / n).is_file():
                return root / n
    for hit in sorted((Path.home() / ".claude" / "plugins").glob("**/agents/*.md")):
        if hit.name in names:
            return hit
    die(f"no subagent definition named {ref!r} in .claude/agents, ~/.claude/agents or the plugins.")
    raise SystemExit(1)


def read_subagent(path: Path) -> tuple[dict[str, str], str]:
    """The frontmatter fields (name, description, model, tools) and the body, its system prompt."""
    text = path.read_text(encoding="utf-8")
    meta: dict[str, str] = {}
    body = text
    m = re.match(r"^---\n(.*?)\n---\n?(.*)$", text, re.S)
    if m:
        for line in m.group(1).splitlines():
            k, sep, v = line.partition(":")
            if sep and not line.startswith((" ", "\t")):
                meta[k.strip()] = v.strip().strip('"')
        body = m.group(2)
    return meta, body.strip()


def model_arg(agent_args: list[str]) -> str:
    """The model named on the agent's command line (`--model X`, `--model=X` or `-m X`), else ''."""
    for i, a in enumerate(agent_args):
        if a in ("--model", "-m") and i + 1 < len(agent_args):
            return agent_args[i + 1]
        if a.startswith("--model="):
            return a.split("=", 1)[1]
    return ""


def cmd_worker(args) -> None:
    ws, _ = require_herdr()
    d = mission_dir(ws)
    st, panes = load(d / "state.json"), load(d / "panes.json")
    if not panes.get("agents_tab"):
        die("run `mc.py setup` first.")
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", args.name):
        die("worker names must match [a-z][a-z0-9_-]{0,31} (Herdr's rule).")
    workers_dir = Path(st["workers_dir"])
    cwd = Path(args.cwd).expanduser().resolve() if args.cwd else workers_dir / args.name
    cwd.mkdir(parents=True, exist_ok=True)
    if args.subagent:
        # run a Claude Code subagent as a Herdr worker: its definition becomes the brief's role section
        meta, role = read_subagent(find_subagent(args.subagent))
        task = Path(args.brief).expanduser().read_text(encoding="utf-8") if args.brief else (args.task or "")
        (cwd / "BRIEF.md").write_text(
            f"# Your role ({meta.get('name', args.subagent)})\n\n{role}\n\n# Your task\n\n{task}\n",
            encoding="utf-8")
        model = meta.get("model", "")
        if args.kind == "claude" and model and model != "inherit" and "--model" not in args.agent_args:
            args.agent_args = ["--model", model, *args.agent_args]
        if not args.task:
            args.task = meta.get("description", args.subagent)[:80]
    elif args.brief and Path(args.brief).expanduser().resolve() != (cwd / "BRIEF.md").resolve():
        shutil.copyfile(Path(args.brief).expanduser(), cwd / "BRIEF.md")  # a brief already in place is used as is
    pane, reused = next_slot(ws, panes, cwd)
    time.sleep(1.0)
    if reused:
        herdr("pane", "run", pane, f"cd {cwd} && clear")
        time.sleep(1.0)
    herdr("agent", "start", args.name, "--kind", args.kind, "--pane", pane, "--timeout", "30000", "--", *args.agent_args)
    allowed = [workers_dir] + [Path(p).expanduser() for p in (args.allow_dir or [])]
    blocked_on = ""
    for _ in range(10):  # startup dialogs: confirm only for folders this mission owns or the caller vouched for
        text = visible(pane)
        flat = re.sub(r"\s+", "", text)
        if "trust this folder" in text or "trustthisfolder" in flat:  # a narrow pane wraps the dialog's words
            if any(inside(cwd, a) for a in allowed):
                herdr("pane", "send-keys", pane, "down"); herdr("pane", "send-keys", pane, "enter")
                time.sleep(2.0)
                continue
            blocked_on = f"folder-trust prompt for {cwd}"
            break
        if "Yes, add it" in text or "Yes,addit" in flat:
            # two forms of the dialog: "Adding: <path>" under a typed prompt, or the path above the question
            m = re.search(r"Adding:(/[^\s]+)", flat) or re.search(r"(/[A-Za-z0-9_.\-/]+)Thissessionhasn", flat)
            target = Path(m.group(1)) if m else None
            if target and any(inside(target, a) or target == a for a in allowed):
                herdr("pane", "send-keys", pane, "down"); herdr("pane", "send-keys", pane, "enter")
                time.sleep(2.0)
                continue
            blocked_on = f"add-directory prompt for {target}"
            break
        if status_of(args.name) in ("idle", "done", "working"):
            break
        time.sleep(1.5)
    status = status_of(args.name)
    if not blocked_on and not args.no_prompt:
        prompt = args.prompt or (
            f"You are worker {args.name}. Your folder is {cwd}. Read {cwd}/BRIEF.md and follow it exactly. "
            f"Work autonomously until your deliverables are written, then reply with one line that starts: DONE {args.name}")
        herdr("agent", "prompt", args.name, prompt)
        herdr("agent", "wait", args.name, "--until", "working", "--timeout", "12000", timeout=20)
        status = status_of(args.name)
        if status not in ("working", "done"):  # the text was typed but not submitted (a dialog had just closed)
            herdr("pane", "send-keys", pane, "enter")
            herdr("agent", "wait", args.name, "--until", "working", "--timeout", "10000", timeout=18)
            status = status_of(args.name)
    panes["workers"] = [w for w in panes.get("workers", []) if w["name"] != args.name] + [
        {"name": args.name, "pane": pane, "tab": panes["agents_tab"], "cwd": str(cwd), "kind": args.kind}]
    save(d / "panes.json", panes)
    st.setdefault("labels", {})[args.name] = args.task or args.name
    st.setdefault("harness", {})[args.name] = {"kind": args.kind, "model": model_arg(args.agent_args)}
    save(d / "state.json", st)
    out = {"name": args.name, "pane": pane, "status": status, "cwd": str(cwd)}
    if blocked_on:
        out["needs_decision"] = blocked_on + ": read the pane, decide, then send the prompt yourself"
    print(json.dumps(out))


# ------------------------------------------------------------------ state edits
def edit_state(fn) -> None:
    ws, _ = require_herdr()
    path = mission_dir(ws) / "state.json"
    st = load(path)
    fn(st)
    save(path, st)


def cmd_now(args) -> None:
    edit_state(lambda st: st.__setitem__("now", args.text))


def cmd_label(args) -> None:
    edit_state(lambda st: st.setdefault("labels", {}).__setitem__(args.name, args.text))


def cmd_progress(args) -> None:
    edit_state(lambda st: st.setdefault("progress", {}).__setitem__(args.name, {"done": args.done, "total": args.total, "unit": args.unit}))


def cmd_stages(args) -> None:
    names = [s.strip() for s in args.names.split(",") if s.strip()]
    edit_state(lambda st: st.__setitem__("stages", [{"name": n, "state": "active" if i == 0 else "todo"} for i, n in enumerate(names)]))


def cmd_stage(args) -> None:
    def fn(st):
        stages = st.setdefault("stages", [])
        idx = next((i for i, s in enumerate(stages) if s["name"].lower() == args.name.lower()), None)
        if idx is None:
            stages.append({"name": args.name, "state": args.state or "active"})
            idx = len(stages) - 1
        if args.state:
            stages[idx]["state"] = args.state
        else:  # walk the strip forward to this stage
            for i, s in enumerate(stages):
                s["state"] = "done" if i < idx else ("active" if i == idx else "todo")
    edit_state(fn)


def cmd_complete(args) -> None:
    def fn(st):
        for s in st.get("stages", []):
            s["state"] = "done"
        st["now"] = args.text or "Mission complete. Stations are idle."
    edit_state(fn)


# ------------------------------------------------------------------ status, watch, teardown
def worker_rows(ws: str) -> list[dict]:
    panes = load(mission_dir(ws) / "panes.json")
    live = {a.get("name"): a for a in agents_in(ws)}
    alive = {p["pane_id"] for p in panes_in(ws)}
    rows = []
    for w in panes.get("workers", []):
        a = live.get(w["name"])
        rows.append({"name": w["name"], "pane": w["pane"], "status": (a or {}).get("agent_status", "gone" if w["pane"] not in alive else "no agent")})
    return rows


def cmd_status(args) -> None:
    ws, _ = require_herdr()
    rows = worker_rows(ws)
    if args.json:
        print(json.dumps(rows, indent=1))
        return
    for r in rows:
        print(f"{r['name']:<16} {r['status']:<9} {r['pane']}")
    if not rows:
        print("no workers recorded")


def cmd_watch(args) -> None:
    ws, _ = require_herdr()
    deadline = time.time() + args.minutes * 60
    while True:
        rows = [r for r in worker_rows(ws) if not args.names or r["name"] in args.names]
        blocked = [r for r in rows if r["status"] == "blocked"]
        if blocked:
            for r in blocked:
                tail = [l.strip() for l in visible(r["pane"]).splitlines() if l.strip()][-10:]
                print(f"BLOCKED {r['name']} ({r['pane']}):\n  " + "\n  ".join(tail))
            return
        if not any(r["status"] == "working" for r in rows):
            print("ALL SETTLED " + " ".join(f"{r['name']}={r['status']}" for r in rows))
            return
        if time.time() > deadline:
            print("TIMEOUT " + " ".join(f"{r['name']}={r['status']}" for r in rows))
            return
        time.sleep(20)


def cmd_restart_monitor(args) -> None:
    ws, _ = require_herdr()
    d = mission_dir(ws)
    mon = load(d / "panes.json").get("monitor")
    if not mon or mon not in {p["pane_id"] for p in panes_in(ws)}:
        die("no monitor pane recorded; run `mc.py setup`.")
    start_monitor(mon, d / "state.json")
    print(f"monitor restarted in {mon}")


def cmd_teardown(args) -> None:
    ws, _ = require_herdr()
    d = mission_dir(ws)
    panes = load(d / "panes.json")
    alive = {p["pane_id"] for p in panes_in(ws)}
    status = {r["name"]: r["status"] for r in worker_rows(ws)}
    kept = []
    for w in panes.get("workers", []):
        if w["pane"] not in alive:
            continue
        if status.get(w["name"]) in ("working", "blocked") and not args.force:
            kept.append(w)
            print(f"kept {w['name']} ({status.get(w['name'])}); use --force to close it anyway")
            continue
        herdr("pane", "close", w["pane"])
        print(f"closed {w['name']} {w['pane']}")
    panes["workers"] = kept
    if args.monitor and panes.get("monitor") in alive:
        herdr("pane", "send-text", panes["monitor"], "q")
        time.sleep(0.8)
        herdr("pane", "close", panes["monitor"])
        panes["monitor"] = None
        print("closed the monitor")
    save(d / "panes.json", panes)


def cmd_where(args) -> None:
    ws = os.environ.get("HERDR_WORKSPACE_ID", "?")
    print(json.dumps({"skill": str(SKILL), "monitor_script": str(MONITOR), "state_dir": str(STATE_HOME / ws)}, indent=1))


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    agent_args: list[str] = []
    if "--" in argv:
        i = argv.index("--")
        argv, agent_args = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(description="Set up and run Herdr mission control.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("setup"); p.add_argument("--title"); p.add_argument("--now"); p.add_argument("--stages"); p.add_argument("--workers-dir"); p.add_argument("--reset", action="store_true"); p.add_argument("--all", action="store_true", help="show the agents of every workspace"); p.set_defaults(fn=cmd_setup)
    p = sub.add_parser("worker"); p.add_argument("name"); p.add_argument("--task", default=""); p.add_argument("--kind", default="claude"); p.add_argument("--cwd"); p.add_argument("--brief"); p.add_argument("--prompt"); p.add_argument("--no-prompt", action="store_true"); p.add_argument("--allow-dir", action="append"); p.add_argument("--subagent", help="a Claude Code subagent (name or path) to run as this worker"); p.set_defaults(fn=cmd_worker)
    p = sub.add_parser("now"); p.add_argument("text"); p.set_defaults(fn=cmd_now)
    p = sub.add_parser("label"); p.add_argument("name"); p.add_argument("text"); p.set_defaults(fn=cmd_label)
    p = sub.add_parser("progress"); p.add_argument("name"); p.add_argument("done", type=int); p.add_argument("total", type=int); p.add_argument("--unit", default="done"); p.set_defaults(fn=cmd_progress)
    p = sub.add_parser("stages"); p.add_argument("names"); p.set_defaults(fn=cmd_stages)
    p = sub.add_parser("stage"); p.add_argument("name"); p.add_argument("state", nargs="?", choices=["done", "active", "todo"]); p.set_defaults(fn=cmd_stage)
    p = sub.add_parser("complete"); p.add_argument("text", nargs="?"); p.set_defaults(fn=cmd_complete)
    p = sub.add_parser("status"); p.add_argument("--json", action="store_true"); p.set_defaults(fn=cmd_status)
    p = sub.add_parser("watch"); p.add_argument("names", nargs="*"); p.add_argument("--minutes", type=float, default=60); p.set_defaults(fn=cmd_watch)
    p = sub.add_parser("restart-monitor"); p.set_defaults(fn=cmd_restart_monitor)
    p = sub.add_parser("teardown"); p.add_argument("--monitor", action="store_true"); p.add_argument("--force", action="store_true"); p.set_defaults(fn=cmd_teardown)
    p = sub.add_parser("where"); p.set_defaults(fn=cmd_where)
    args = ap.parse_args(argv)
    args.agent_args = agent_args
    args.fn(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
