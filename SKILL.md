---
name: herdr-mission-control
description: Set up and run "mission control" for multi-agent work inside Herdr - a pane named "monitor" to the right of the orchestrator showing a NASA-style live board of every agent (status, task, progress, tokens, latest reply, click to jump to an agent), with all worker panes kept on a separate "agents" tab. Use this whenever you are inside Herdr (HERDR_ENV=1) and are about to launch, delegate to, or coordinate worker agents in panes, even for two or three workers and even if the user did not ask for a dashboard. Also use it when the user mentions the monitor, mission control, the agent board or dashboard, asks to see what the agents are doing or how many tokens were used, or wants the monitor's look or layout changed (this skill owns the monitor script, so design changes are made here).
---

# Herdr mission control

When several agents work in parallel the user cannot follow a wall of small terminals, and should not have to read the orchestrator's chat to know where things stand. Mission control gives them one clean tab: the orchestrator on the left, a live board called **monitor** on the right, and every worker pane out of sight on an **agents** tab. They glance at the monitor, click an agent when they want to look closer, and come back.

```
tab 1 (the user's view)               tab "agents"
+------------------+-----------+      +------+------+------+------+
| orchestrator     | monitor   |      | w1   | w3   | w2   | w4   |
| (this session)   | (board)   |      +------+------+------+------+
|       58%        |    42%    |      | w5   | w6   | w7   | w8   |
+------------------+-----------+      +------+------+------+------+
```

This skill sits on top of the `herdr` skill. Follow that skill's rules for anything not covered here: verify `HERDR_ENV=1` first, never steal the user's focus, and close only panes you created.

## Workflow

Everything goes through one helper. `MC` below means `python3 ~/.claude/skills/herdr-mission-control/scripts/mc.py`.

### 1. Set up, before the first worker

```bash
MC setup --title "Short mission name" --stages "Research,Review,Build,Verify" --workers-dir <a folder for worker briefs and outputs>
```

This opens (or adopts) the monitor pane and the agents tab and starts the board. It is safe to run again: it keeps what exists. Pass the session's scratch folder plus `/workers` as `--workers-dir` unless the outputs should live in the project. Add `--reset` to start a new mission clock and a blank board. Add `--all` to put the agents of every workspace in this Herdr instance on the board (remembered in the state file, so `restart-monitor` keeps it).

Pick stage names the user would use themselves. Three to five is right.

### 2. Launch each worker

Write the worker's brief to a file first, then:

```bash
MC worker fact-check --task "Fact check: the cloud dossiers" --brief /path/to/brief.md -- --model claude-sonnet-5-5 --permission-mode acceptEdits
```

- The name is the station's call sign on the board. The `--task` text is the plain-words line beside it; write it for the user, not for yourself ("Fact check: the cloud dossiers", not "cv-facts1").
- Everything after `--` goes to the agent's own command line. Which agent and model to use is the user's standing preference (their CLAUDE.md), not this skill's. `--kind` defaults to `claude`; pass `--kind agy` and so on for others. If the preferred agent is out of quota, say so and fall back rather than stall.
- The worker gets its own folder under the workers folder, the brief is copied there as `BRIEF.md`, and the default prompt tells it to read the brief and finish with a line starting `DONE <name>`. That `DONE` line is how the board knows a station is complete rather than merely idle, so keep it in any custom `--prompt`.
- Up to eight workers fill a 4 by 2 grid; a ninth opens a second agents tab. Launch workers that are independent of each other in the same turn.
- **Run a Claude Code subagent as a worker** with `--subagent <name or path>` instead of the Agent tool, so it shows on the board: `MC worker auditor --subagent validity-auditor --brief /path/to/task.md`. The definition is looked up in the project's `.claude/agents`, then `~/.claude/agents`, then installed plugins (`<name>.md` or `<name>-agent.md`); its body becomes the brief's role section, the brief (or `--task`) its task section, and its `model` is passed to `claude` unless `--model` is given. Tool restrictions in the definition are not enforced; say so in the brief if they matter.

The helper prints one JSON line per worker. If it contains `needs_decision`, the agent is stopped at a trust or directory prompt for a folder this mission does not own. Read the pane, decide as you would for any permission question, and send the prompt yourself. The helper only confirms those prompts for the mission's own workers folder (and any `--allow-dir` you vouch for), because auto-trusting arbitrary folders would defeat the point of the prompt.

### 3. Keep the board true while work runs

The user reads the monitor instead of the chat, so a stale board is a wrong status report. Update it at every real change of state, in plain words:

```bash
MC now "Three reviewers are checking the dossiers; one worker is finishing the conferences note."
MC stage Review                      # earlier stages become done, this one active
MC progress fact-check 12 19 --unit dossiers
MC label fact-check "Fact check: now on the web dossiers"
MC complete "Mission complete: everything is built and every check passes."
```

### 4. Wait without polling

```bash
MC watch            # run in the background; it returns when a worker needs you or all have settled
```

It prints `BLOCKED <name>` with the last lines of that pane (a worker is waiting for an approval: read it and decide), `ALL SETTLED`, or `TIMEOUT`. On the board a blocked worker shows as a red HOLD, which is the user's cue as well as yours.

### 5. Clean up

```bash
MC teardown         # closes finished worker panes this mission opened; add --monitor to close the board too
```

Leave the monitor up at the end unless the user asks otherwise: it is their record of what ran and what it cost. Teardown never touches panes it did not create.

## What the user sees on the monitor

- **Header:** mission title and clock, total tokens used (output, input, cached re-reads, session count), a GO / HOLD flight status, four counters, the phase strip and the "now" line.
- **GO / NO-GO strip:** one chip per agent.
- **Stations:** one card per agent with its harness and model (`Claude/opus-5-5`, `AGY/gemini-4-neon-high`, `Codex/gpt-5`), its task, a live activity sweep, step time, tokens, progress, what it is doing and what it last said.
- **Comm loop:** the agents' latest replies, newest last.
- **Click or number key** on a station switches the user's focus to that agent's pane.

States in plain words: ACTIVE is working, HOLD needs the user's approval, COMPLETE has replied `DONE`, STANDBY is idle.

## Changing how the monitor looks or behaves

The monitor is `scripts/monitor.py` in this skill, and this is its only home. When the user asks for a change to the board (layout, colours, a new readout), make it here so every future session gets it:

1. Read `references/design.md` first. It records what the user asked for and why, so a new change does not undo an old request.
2. Edit `scripts/monitor.py`. Keep it standard-library Python, read-only toward Herdr except for the focus call, and one character cell per glyph so the panel borders stay aligned.
3. Test a frame without touching the live board: `COLUMNS=99 LINES=60 python3 scripts/monitor.py --once --state <state.json> | sed 's/\x1b\[[0-9;?]*[A-Za-z]//g'`.
4. Apply it: `MC restart-monitor`.
5. Add a dated line to the change log in `references/design.md` saying what changed and what the user asked for.

Layout changes (where the monitor sits, how wide, how workers are arranged) live in `scripts/mc.py` and follow the same five steps.

## Limits worth telling the user about

- Token totals come from Claude Code session transcripts, so agents that are not Claude Code (for example `agy`) show no tokens.
- Click-to-focus depends on Herdr passing mouse clicks through to the pane. The number keys work regardless when the monitor pane is focused.
- The board shows only what is on each agent's screen and in its folder. It does not read other workspaces' agents in detail unless started with `--all`.
