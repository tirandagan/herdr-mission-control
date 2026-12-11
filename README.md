![herdr-mission-control](assets/banner.svg)

<p align="center">
  <em>A Claude Code skill by <a href="https://bepreparedsolutions.co">Tiran Dagan</a> —
  because eight scrolling terminals are not a status report.</em>
</p>

# Herdr Mission Control

**The problem.** [Herdr](https://herdr.dev) lets a coding agent run other agents
in terminal panes. That works well until there are six of them. Then your screen
is six small terminals scrolling at once, and the things you actually want to
know (is anything stuck, what has finished, what has it cost) are spread across
all of them.

**The fix.** This skill teaches Claude Code to set up a mission-control layout
whenever it runs agents in Herdr. Your tab holds two panes: Claude on the left,
and a live board called **monitor** on the right. Every worker goes to a separate
**agents** tab. You read the board, click an agent when you want a closer look,
and come back.

![One clean tab: the orchestrator on the left, the monitor board on the right, workers on their own tab](assets/mission-control.svg)

## What you get

| | |
|---|---|
| **Flight status** | One lamp. GO while agents are working, a red HOLD the moment one needs your approval. |
| **A card per agent** | Its task in plain words, a live activity sweep, time on the current step, tokens, progress, what it is doing and what it last said. |
| **Click to jump** | Click an agent's card, or press its number, and Herdr switches you to that agent's terminal. |
| **Total tokens** | At the top of the board: output, input and cached re-reads across every session in the mission. |
| **Comm loop** | The agents' latest replies in one running list, newest last. |
| **A clean tab** | Nothing on your tab but Claude and the board. Workers sit in a 4 by 2 grid on their own tab. |

The states use mission-control words, each with a plain meaning printed on the
board: **ACTIVE** is working, **HOLD** needs you, **COMPLETE** has finished,
**STANDBY** is idle.

## Install

You need [Herdr](https://herdr.dev), [Claude Code](https://claude.com/claude-code)
and Python 3 (standard library only; tested on 3.11).

```bash
git clone https://github.com/tirandagan/herdr-mission-control ~/.claude/skills/herdr-mission-control
```

Or open Claude Code and send:

```
Install the skill at https://github.com/tirandagan/herdr-mission-control into my global skills folder.
```

Start a new Claude Code session **inside Herdr**. The skill loads on its own when
Claude is about to launch or coordinate agents there.

## What to ask Claude

- "Use three agents to research the pricing, fact-check the draft and build a summary. Let me watch."
- "What are the agents doing right now?"
- "How many tokens have we used?"
- "Put each agent's model name on its card." The skill owns the board, so Claude
  changes it in the skill and every later session gets the change.

## How it works

Claude drives one helper, `scripts/mc.py`, from its own pane:

| Command | What it does |
|---|---|
| `mc.py setup --title "..." --stages "Research,Review,Build"` | Opens the `monitor` pane to the right, creates the `agents` tab and starts the board. Run it again and it keeps what is there. |
| `mc.py worker NAME --task "..." --brief FILE -- AGENT ARGS` | Opens a pane on the agents tab, starts the agent, hands it its brief and records its task line for the board. |
| `mc.py now "..."`, `mc.py stage NAME`, `mc.py progress NAME 3 8` | Keeps the plain-words status line, the phase strip and the progress bars current. |
| `mc.py watch` | Waits, without polling by hand, until an agent needs a decision or all of them have settled. |
| `mc.py teardown` | Closes the worker panes this mission opened. It never touches a pane it did not create. |

The board itself is `scripts/monitor.py`, a single standard-library Python file.
It redraws every three seconds from `herdr agent list`, each agent's visible
screen, and a small state file that `mc.py` keeps in
`~/.local/state/herdr-mission-control/<workspace>/`.

Workers follow one convention: each gets its own folder with a `BRIEF.md`, and
ends with a line starting `DONE <name>`. That line is how the board tells
"finished" from "idle".

### Without Claude

The helper is an ordinary command-line tool. From any pane inside Herdr:

```bash
MC=~/.claude/skills/herdr-mission-control/scripts/mc.py
python3 $MC setup --title "Refactor" --stages "Plan,Build,Test"
python3 $MC worker tests --task "Write the missing tests" --brief tests-brief.md -- --model claude-sonnet-5-5
python3 $MC watch
```

`--kind` picks any agent Herdr can start (`claude` by default).

## What it reads and changes

- **Reads.** Herdr's agent list and the visible screen of each agent in your
  workspace. Claude Code session transcripts under `~/.claude/projects/`, for
  token counts only.
- **Changes.** It opens, names and closes its own panes and the agents tab, and
  writes its state under `~/.local/state/herdr-mission-control/`. The board's one
  action is `herdr agent focus`, when you click or press a number.
- **Folder prompts.** When a new agent asks whether to trust a folder, the
  launcher confirms only for the mission's own workers folder, and for folders
  you pass with `--allow-dir`. For anything else it stops and reports, so the
  decision stays with you.
- **Network.** None.

## Limits, stated plainly

- Token counts come from Claude Code transcripts, so agents that are not Claude
  Code show no tokens.
- Click-to-jump depends on Herdr passing mouse clicks through to the pane. If a
  click does nothing in your terminal, focus the monitor and press the agent's
  number.
- Built and tested with Herdr 0.9.5 and Claude Code 2.1.345 on Linux under WSL2.
  It has not been tested on macOS.
- The board reads what is on each agent's screen. An agent that prints nothing
  looks quiet even while it is busy.

## Changing the look

The design lives in two files: `scripts/monitor.py` (the board) and
`scripts/mc.py` (where panes go). `references/design.md` records the goals behind
the design and a change log. Ask Claude for a change and it follows the steps in
`SKILL.md`: read the design record, edit the script, test one frame, restart the
board, log the change.

To test a frame by hand:

```bash
COLUMNS=99 LINES=60 python3 scripts/monitor.py --once | sed 's/\x1b\[[0-9;?]*[A-Za-z]//g'
```

## Uninstall

```bash
rm -rf ~/.claude/skills/herdr-mission-control ~/.local/state/herdr-mission-control
```

## Layout

```
herdr-mission-control/
├── SKILL.md              what Claude reads: when to use it and how
├── scripts/
│   ├── mc.py             layout, workers, status, watch, teardown
│   └── monitor.py        the board
├── references/
│   └── design.md         design goals and change log
├── evals/evals.json      three test prompts for the skill
└── assets/               the graphics on this page
```

---

![Built by Tiran Dagan, co-founder of BePrepared Solutions](assets/built-by.svg)

## Who made this

I'm **[Tiran Dagan](https://bepreparedsolutions.co)**, co-founder of
**[BePrepared Solutions](https://bepreparedsolutions.co)**. This came out of an
afternoon running a team of research, review and fix-up agents in Herdr and
realising I could not tell at a glance which ones were stuck. The board started as
a plain status table and grew, one request at a time, into what you see here.

---

<sub>MIT licensed. Not affiliated with or endorsed by Anthropic or Herdr. "Claude"
and "Claude Code" are trademarks of Anthropic.</sub>
