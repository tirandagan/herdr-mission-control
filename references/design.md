# Monitor design record

Read this before changing `scripts/monitor.py` or the layout in `scripts/mc.py`. It holds the goals the design serves, so that a new change does not quietly undo an earlier decision. Add to the change log at the bottom every time the design changes.

## Design goals

| Goal | How it is met |
|---|---|
| One place that shows the status and replies of every agent | A dedicated pane running `monitor.py`: one card per agent with state, activity, progress and latest reply, plus a comm loop of replies |
| Graphical and easy to understand at a glance | Coloured state badges, counter tiles, progress bars, a phase strip, a plain-words "now" line, and a legend line that says what each state means |
| The user's own tab stays clean and simple | Worker panes live on a tab labelled `agents`; the user's tab holds only the orchestrator and the monitor |
| Clicking an agent on the board switches to that agent | Mouse reporting is on; a click on a station card or a GO / NO-GO chip calls `herdr agent focus`. Number keys 1 to 9 do the same |
| The board sits on the right | The monitor is a right-hand split of the orchestrator pane (the orchestrator keeps 58 percent of the width) |
| The board has a fixed name | The pane label is `monitor`; `mc.py setup` adopts an existing pane with that label |
| It should feel like a mission control room | MISSION CONTROL banner, mission clock, FLIGHT STATUS lamp (GO / HOLD / STANDBY), GO / NO-GO strip, STATIONS, COMM LOOP |
| Total tokens used, at the top | TOKENS USED row directly under the title rows: total, then output, input and cached re-reads, and the session count |

## Design rules that follow from those goals

- **Understandable at a glance beats clever.** Every themed word has a plain meaning shown on the board (ACTIVE working, HOLD needs you, COMPLETE finished, STANDBY idle). Do not add jargon without its plain meaning.
- **Anything that needs the user is red and at the top.** A blocked agent turns the flight status to HOLD and sorts first.
- **The task line is written for the user.** It comes from `labels` in the state file, set with `mc.py worker --task` or `mc.py label`.
- **The clean tab stays clean.** Nothing but the orchestrator and the monitor goes on the user's tab.
- **Borders must line up.** Agent-supplied text passes through `clean()`, which drops control and combining characters and replaces wide characters, so each character is one cell.
- **Read-only.** The monitor reads Herdr and transcript files. Its only action is `herdr agent focus` on a click or key.

## Screen layout, top to bottom

1. Banner: `MISSION CONTROL`, workspace name, local time, live lamp.
2. Mission title and mission clock (`T+hh:mm:ss` since `mission_start`).
3. Tokens used.
4. Flight status lamp and message.
5. Four counters: ACTIVE, HOLD, COMPLETE, STANDBY.
6. Phase strip and the "now" line.
7. GO / NO-GO chips, one per agent, numbered.
8. Stations: a card per agent, HOLD first, then ACTIVE, COMPLETE, STANDBY. Cards shrink (fewer detail lines) when the pane is short. After the status badge, a grey harness chip says which agent and model the station runs: `Claude/opus-5-5`, `AGY/gemini-4-neon-high`, `Codex/gpt-5`. The kind comes from Herdr; the model from what `mc.py worker` recorded in the state file (`harness`), or, for any Claude Code session, from the model named in its own transcript.
9. Comm loop: latest replies, as many as fit (up to 12).
10. Footer: other workspaces in one line, how to click, the legend.

## How states are decided

- Herdr's `agent_status` gives working, blocked, idle, done.
- An idle agent whose latest reply contains `DONE <name>` counts as COMPLETE. Workers launched by `mc.py worker` are told to end with that line.
- "Latest reply" and "doing" are parsed from the agent's visible screen (Claude Code's bullet lines), ignoring the footer under the input box.

## Token total

Summed from Claude Code transcripts (`~/.claude/projects/<folder>/<session>.jsonl` and their `subagents/`), reading only appended bytes every 8 seconds and counting each message once. Sources: the `token_globs` in the state file (set by `mc.py setup`: the orchestrator's session and every session started under the workers folder) plus the sessions of agents currently on the board.

## Open questions

- Click-to-focus was tested with a simulated mouse event only. Whether Herdr passes a real click through to the pane has not been confirmed on every terminal.
- Agents that are not Claude Code show no token counts.

## Change log

- 2026-12-11: First version. Plain status table, then card layout, then the mission-control theme; right-hand `monitor` pane; workers on an `agents` tab; click and number-key focus; token total in the header.
- 2026-12-11: Moved into this skill as the single source of truth. Added progress bars declared in the state file, generic deliverable marks, an `orchestrator_pane` key, and a default state path per workspace.
- 2026-12-11: First live test of `mc.py` (setup adopting an existing monitor and agents tab, two test workers, watch, progress, stage, teardown). Fix from that test: a station now counts as COMPLETE, and a reply reaches the comm loop, only when the text is the agent's own message. Before, the launch prompt echoed on the screen (which contains the words `DONE <name>`) could be read as the agent's reply.
- 2026-12-11: The launcher now reads both forms of Claude Code's add-directory dialog (the path above the question, or after "Adding:"), found while launching auditors in narrow panes.
- 2026-12-11: Published as a public repository; the installed skill is a link to the repository folder so there is still one copy.
- 2026-12-11: `mc.py setup --all` shows the agents of every workspace in the Herdr instance (the user: "set up so i can see everything in this herdr instance - every orchestrator should launch a mission control"); the choice is kept in the state file so `restart-monitor` keeps it. `mc.py worker --subagent` runs a Claude Code subagent definition as a Herdr worker (the user: "convert existing sub-agents in claude code cli to herdr agents so they can be properly monitored"). The user's global `~/.claude/CLAUDE.md` now tells every orchestrator inside Herdr to set up mission control with `--all` and to launch subagents this way.
- 2026-12-12: Every station shows its harness and model (`Claude/opus-5-5`, `AGY/…`, `Codex/…`) after the status badge (the user: "every station displays which harness and what model it's running"). `mc.py worker` records both in the state file; for Claude Code sessions it did not launch, the monitor reads the model from the session transcript.
