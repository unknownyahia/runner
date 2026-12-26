# ARCHĒ Runner

[![The checks of the newest version](https://github.com/unknownyahia/runner/actions/workflows/checks.yml/badge.svg?branch=main)](https://github.com/unknownyahia/runner/actions/workflows/checks.yml)

**Hand it a list of tasks, and it drives Claude Code and Codex through them. "Done" is only a claim until the runner has tested it.**

You write down once what you want: who does it, what it may read, what it must make. Then you type one command and one `yes`. The runner gives each task to an agent, looks at what comes back, waits when an account has reached its limit, goes on by itself, and tells you when something needs you. In the morning, the results are there.

![First a file of tasks, then the command arche-run night, the runner's start screen and one yes. Then the run as a dial: orange arcs for two places of Claude, a blue one for Codex. At 01:07 Claude reaches its limit and rests until 02:40, while Codex works on. At 06:31 a task says done too early and goes back to work. At 06:37 the night turns into day: Good morning, all nine are done](docs/images/night.gif)

*One night in 25 seconds. The agents and the clock in it are made up. The program and its words are real: [a script](tests/make_example.py) let the runner work through [this file of tasks](examples/night/TASKS.md).*

## Try it

**The screen, without any account.** It needs Python 3.9 or newer on a Mac or on Linux, and nothing else:

```sh
git clone https://github.com/unknownyahia/runner.git
cd runner
python3 screen.py --example night      # the other example: practice
```

**The runner itself** needs a Mac, because its walls are the sandbox of macOS. It also needs [Claude Code](https://code.claude.com/docs/en/setup) with a paid Claude plan, and [Codex](https://learn.chatgpt.com/docs/codex/cli) 0.171 or newer, signed in with ChatGPT. Open both of them once by hand before you start.

```sh
./setup.sh                # once. It says what it does, and starts no task
arche-run practice        # in a new Terminal window
```

The practice run has five small tasks. One of them says "done" too early, and one asks you a question. Press Ctrl-C in the middle, type the same command again, and see that nothing is lost.

## A file of tasks

```
# Run: night
use: claude codex

## T1 What the app must do
who: claude
reads: ideas.md
makes: NEEDS.md
makes: needs.tsv (id, need, why)

ideas.md holds loose ideas for a small app that keeps notes. Turn them into the list
of what the app must do. One row for each need, with a reason in one sentence.
Leave out what is only nice to have, and say so in NEEDS.md.

## T2 Check of T1
who: codex
reads: ideas.md
reads: T1
makes: findings.tsv (id, where, problem, fix) or empty

Find what T1 forgot, doubled or misread. Each finding names the row or the line that
it is about.

END
```

Save it as `~/arche/20261210_night/TASKS.md`, put `ideas.md` into `~/arche/input/`, and type `arche-run night`. [The guide](docs/GUIDE.md) explains every word. You need not write the file yourself, either: give the guide to any AI chat, say what you want, and save what it writes.

## What it does

- **It tests every "done".** A task names the files that it must make, and the columns of each table. If one is missing, the agent goes back to work. Only then the results are locked, each with its SHA-256, and the next task may read them.
- **It waits at a limit, and goes on.** When an account has reached its limit, its tasks wait with their work saved, and go on after the reset. The other account works on meanwhile.
- **A question stops one task, and not the night.** The others go on. You answer when you are back, with one line.
- **Two families of AI look at the same work.** Claude makes and Codex checks, or the other way round. Codex also reads each new task before it starts, and what is unclear in it goes to the agent as a note.
- **Each task gets a model that fits.** If the file names none, an AI picks one for every Claude task: the smallest that it judges enough. After a try that failed, the task goes one step up.
- **Every agent works behind a wall.** It writes only its own results, sees only copies of its own inputs, and reaches only its own model service.
- **It goes on where it was,** after Ctrl-C, a restart or a lost network.
- **You can add tasks while it works.** Write them into the file. They start by themselves.

## The screen

`arche-run screen` shows the run as a dial in your browser, live or once more from the start. Each ring is a place where an agent works, and each arc is one session. By night it turns dark by itself.

![The screen in the middle of the practice run. On the dial, tasks T1 to T4 as arcs, a hatched gap where the run was stopped, and a question mark. Beside it the question "Which color do you like most?" with a field for the answer, and below it "T6 wants to join. It asks for the web" with the button "Copy your yes"](docs/images/question.png)

*The practice run after seven minutes. It was stopped once, T5 has a question, and T6 wants to read the web.*

The screen only shows. It cannot start, stop or change anything: it writes the command for your answer, and you paste it into the Terminal yourself. It runs on your Mac alone, and nothing in it comes from anywhere else.

## How it is built

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/architecture-dark.png">
  <img alt="The runner as a stopwatch, taken apart. From the top: the glass with the buttons, which stands for you and your commands. The dial, screen.py. The movement, arche_run.py: one large wheel drives eight small ones. The walls, walls.py: a ring with three cells, and each cell has one door, which leads only to the model service of Claude or of Codex. The agents: two of Claude Code and one of Codex. The case: the folder of the run, with a folder for each task and one record in the middle, RUN.json" src="docs/images/architecture-light.png">
</picture>

The large wheel turns every 2 seconds and drives eight parts:

| | Part | What it does |
| --- | --- | --- |
| **1** | Reads the task file | Every 30 seconds, whole or not at all. If a new version has a mistake, the last good one stays |
| **2** | Asks for your yes | At the start. After that only for a task that wants the web, or an account that you have not named |
| **3** | Has new tasks checked | Codex reads them once, and its points go to the agents as notes. An AI picks the models |
| **4** | Copies the inputs | The agent gets copies, never your own files, and nothing at all from a closed folder |
| **5** | Starts and watches | On a free place. After an hour without a sign of life, a new session goes on |
| **6** | Tests every "done" | Every file, every column, every row. What is missing goes back to the agent, word for word |
| **7** | Waits and goes on | A limit, a lost network, a question: each stops only what it must |
| **8** | Writes it down | `RUN.json` is the one record. After a stop, everything goes on from it |

## The commands

| You type | What happens |
| --- | --- |
| `arche-run night` | starts the run, or goes on with it after a stop |
| `arche-run check night` | looks at the file of tasks, and starts nothing |
| `arche-run status` | one line for each task and each account |
| `arche-run screen` | opens the dial |
| `arche-run again T5 "blue"` | answers a question |
| `arche-run yes T6` | lets a task in that asks for the web |
| Ctrl-C | stops every agent. The first command goes on later |

## Worth a look, if you write software

- **No half steps.** The record is written whole or not at all, and only when a step is finished. [One of the tests](tests/random_runs.py) cuts the runner at any line of its program, starts it again, and looks whether a task was lost, was changed after it was done, or began without a yes.
- **Walls that are tried, not trusted.** Before anything starts, the runner tries up to 22 forbidden things from inside the very sandbox that an agent gets, and one that must work: the agent's own model service. If one comes out differently, that account gets no work. `runner_probes` in [`walls.py`](walls.py).
- **Asking is closed too.** A sandbox stops what a program does itself. But a program can also ask the system to open an app or to start a job, and what answers stands outside of the wall. [A test of its own](tests/ways_out.py) tries 19 such ways from inside. On 26 December 2026 it found five of them open. They were closed on the same day.
- **One door in each wall.** The only way out leads to a small filter on the same Mac. It opens the connection, looks at the name of the host inside, and lets nothing through but the agent's own model service.
- **A yes counts only for what you have read.** If the task changes while you type, your yes is not used, and you are asked again.
- **What is left over is found.** Every process of an agent carries a mark. After a crash, the next start finds what the last one left running, and stops it.
- **71 faults, each one played again.** [`tests/cases.py`](tests/cases.py) acts out what went wrong in earlier versions, and says of each fault whether it is gone.
- **It stays small.** The runner is one file of 1,300 lines, and a test fails when it grows. There is nothing to install: it needs only what comes with Python.

## How it is tested

No test uses an account. GitHub runs the first five on a Mac after every change, and the last two when the walls change.

| Test | What it does |
| --- | --- |
| [`test_arche_run.py`](tests/test_arche_run.py) | 72 tests. Whole runs with real processes behind real walls. Only the agents are made up |
| [`cases.py`](tests/cases.py) | the 71 faults of earlier versions |
| [`random_runs.py`](tests/random_runs.py) | random runs: tasks and accounts come and go, sessions fail, the runner is stopped and cut. The test keeps its own book of what was allowed. 400 runs with 3,099 tasks and 2,944 restarts broke none of its nine rules |
| [`test_screen.py`](tests/test_screen.py) | that the screen shows what is in the record, and that it only shows |
| [`test_setup.py`](tests/test_setup.py) | types through `setup.sh` as on a new Mac: once, once more, with wrong answers, and where another program has the command `arche-run` already |
| [`ways_out.py`](tests/ways_out.py) | whether something outside acts for a program inside a wall: launchd, an app, the clipboard, another program, a Terminal window and more. Each way is tried without a wall first, to see that it works at all |
| [`first_start.py`](tests/first_start.py) | starts the real Claude Code and the real Codex behind the walls of a clean Mac, with a sign-in that is made up. On 26 December 2026, with Claude Code 2.1.358 and Codex 0.180.0, every act of the wall test was right, and both programs reached only their own service. It refused them, and the account waited for its owner |

## What a real run has shown

This edition is cut from the runner that I use for my own work, on one Mac. That one has worked with real agents since 24 December 2026. It began with the practice run, which has a stop, a question and a false "done" in it on purpose. A day later, its longest run so far began:

| My own work, begun on 25 December 2026 | After 18 hours |
| --- | --- |
| Tasks done | 32 of 36. The run was not over yet |
| Tasks that said "done" too early | None |
| Tasks that joined while it worked | 23 |
| Times that Codex reached its limit | 4. Its tasks waited, and went on by themselves. One of them needed ten sessions |
| Checks of one AI's work by the other | 11, and each one found something |

## What nobody has tried yet

- **This edition with real accounts.** Both programs have started behind its walls, but only up to their sign-in.
- **A usage limit of Claude, a network cut, and a run of several days.** The tests act them out.

And three things that you should know before you use it. Your tasks and the copies of their inputs go to Anthropic and OpenAI, as with any use of Claude Code and Codex. The sandbox of macOS is a tool that Apple calls deprecated. And your plans are for your own work: [the guide](docs/GUIDE.md#8-the-walls-and-what-they-do-not-do) says what the walls do not do, and what to know about money and sign-ins.

## Find your way

| File | What is in it |
| --- | --- |
| [`arche_run.py`](arche_run.py) | the runner |
| [`walls.py`](walls.py) | the walls: the sandbox, the filter, the marks, and the tests of the walls |
| [`screen.py`](screen.py), [`screen/`](screen) | the dial |
| [`check.py`](check.py) | looks at a file of tasks |
| [`setup.sh`](setup.sh) | puts everything in its place, once |
| [`SETTINGS.json`](SETTINGS.json), [`CLOSED.txt`](CLOSED.txt) | the settings, and the folders that no task may read |
| [`docs/GUIDE.md`](docs/GUIDE.md) | how to write tasks, what each message means, all settings, and how to take it away again |
| [`examples/`](examples) | the two recorded runs |

## Who made it

The idea and the direction are mine. Claude was my development tool, and it wrote most of the code and the tests. Codex checked the runner that this edition is cut from. More about how I work: [unknownyahia.github.io](https://unknownyahia.github.io/projects/runner/).

## Licence

The code, the texts and the pictures are under the [MIT licence](LICENSE): use them, and keep the name. The letters are by others: Barlow and Barlow Condensed, under the [SIL Open Font License](screen/fonts/OFL.txt). Claude and Claude Code belong to Anthropic, Codex and ChatGPT to OpenAI. Neither of them has made or checked this project.
