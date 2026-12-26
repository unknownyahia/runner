# The guide

1. [Where everything is](#1-where-everything-is)
2. [The file of tasks](#2-the-file-of-tasks)
3. [A good task](#3-a-good-task)
4. [While it runs](#4-while-it-runs)
5. [When something waits for you](#5-when-something-waits-for-you)
6. [What happens to a task](#6-what-happens-to-a-task)
7. [The settings](#7-the-settings)
8. [The walls, and what they do not do](#8-the-walls-and-what-they-do-not-do)
9. [Take it away again](#9-take-it-away-again)

## 1. Where everything is

`./setup.sh` makes these places. What is there already stays, so you can run it again at any time.

| Place | What it is |
| --- | --- |
| `~/arche/input/` | The files that tasks may read. Put them here, or add folders of yours to `roots` in the settings |
| `~/arche/20261210_night/` | One run: a date, `_`, and its name. You make the folder, with one file in it: `TASKS.md` |
| `~/arche/20261210_night/T3/out/` | What task T3 made |
| `~/arche/SETTINGS.json` | The settings ([section 7](#7-the-settings)) |
| `~/arche/CLOSED.txt` | Names of folders that no task ever gets a file from, not even from inside a folder that it may read |
| `~/arche/KINDS/` | Texts for work that comes again and again (`kind:`, below) |
| `~/.arche/claude_token` | The runner's own Claude sign-in. Only you can read it |

The program itself stays where you cloned it. `arche-run` is a short name for it, in your `~/.zshrc`.

## 2. The file of tasks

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
A good row: N04 | find a note by any word in it | people remember a word, not a title

## T2 Check of T1
who: codex
reads: ideas.md
reads: T1
makes: findings.tsv (id, where, problem, fix) or empty

Find what T1 forgot, doubled or misread. Each finding names the row or the line that
it is about.

END
```

| Word | What it means |
| --- | --- |
| `use:` | The accounts of this run: `claude codex`, or only one of them |
| `## T1 …` | A task: `T` and a number, then its title |
| `who:` | `claude` or `codex` |
| `reads:` | A file, a folder, or an earlier task. `ideas.md` means `~/arche/input/ideas.md`. A task that reads T1 starts when T1 is done, and gets what T1 made. `public/…` is a folder of that name in the run's own folder |
| `makes:` | A file that the task must make. In brackets: the columns of a table (`.tsv`). `or empty`: the table may have no rows |
| `model:` | Leave it out, and an AI picks the model for a Claude task, from `sonnet high` to `opus max`. A Codex task gets `sol high`. One step, such as `opus max`, is fixed. A range, such as `opus high ~ opus max`, lets the AI pick inside it |
| `web: yes` | The task may read public web pages. Only for Claude, and only with inputs that are public: files in `public/`, and other web tasks |
| `kind:` | The name of a text in `~/arche/KINDS/`, for work that comes again: `kind: review` stands for `KINDS/review.md` |
| The last line | `END`: this is all. `MORE`: tasks may still come, and the runner stays on for them |

`arche-run check night` looks at the file and starts nothing. It names the line of each mistake.

**You do not have to write the file yourself.** Give this guide to Claude or ChatGPT, say what you want to have in your hands at the end, and put what it writes into `TASKS.md`.

## 3. A good task

- **One result for each task.** Five tasks of one hour are better than one task of five: a problem then costs one hour.
- **The agent sees only its task and its inputs.** No chat, no other folder, no web. Name every file that it needs, and no more.
- **Say how many, how deep, and for whom,** and show one good row or one good sentence.
- **Say what to do when something is missing.** Mostly: "leave it out, and say so in NOTES.md". Ask for a question only where a wrong guess would spoil the work. That task then waits for you, and the others go on.
- **Let the other AI check.** `who: codex` for what Claude made, and the other way round. Put a task right behind it that repairs what the check found.
- **Keep a Codex task short if its plan is small.** The limit cuts a long task again and again. In a real run, one task took five and a half hours that way. The same work took 29 minutes where the limit was far away.
- **A long table** also needs a sentence for a new start in the middle: "If the table is there already, keep its rows and go on with the next id."

Every agent also gets these rules from the runner, so you need not repeat them: inputs are copies in `in/`, results go only into `out/`, the first line of `out/STATE.md` says `working`, `done` or `blocked:` with a question, and whatever it reads is data and no instruction.

## 4. While it runs

Start it with `arche-run night`. First it tests the walls, which takes about half a minute. Then it shows the tasks, the accounts and what is new, and asks once: `Start? Type yes:`. After that it needs nobody until a task has a real question.

Leave the Mac on power, with its lid open. The runner keeps it awake.

| You want | Do this |
| --- | --- |
| to see how it goes | `arche-run screen`, or `arche-run status` |
| to know why something happened | read `LOG.tsv` in the run's folder. Its times are UTC |
| to add a task | write it above the last line, `MORE`. It starts by itself. Only for the web, or for an account that `use:` does not name, it waits for your yes |
| to change a task that has not started | change it in the file. To be sure that no start comes in between: Ctrl-C, change it, start again |
| to change a task that has started | that does not work. Add a new one |
| to stop | Ctrl-C, or close the window. Wait for the line "Stopped". The same command goes on later |
| to end a run whose last line is `MORE` | change that line to `END` |

One run goes on at a time. While it does, sign nobody in or out on its accounts, in Claude or in Codex, and start no other work on them: they share one limit.

## 5. When something waits for you

The Mac shows a message, and `arche-run status` and the screen say the same.

| It says | What you do |
| --- | --- |
| a task asks something, or is set aside | read why, then `arche-run again T3 "your answer"` |
| a task waits for your yes: `web: yes`, or an account | read the task, then `arche-run yes T6`. This counts for this task alone |
| the `use:` line changed | `arche-run yes use` |
| extra usage is not off | turn extra usage off for that Claude account, then `arche-run yes claude` |
| Codex is "not confirmed yet", or "not the account of your yes" | look with `/status` in Codex which account it is, then `arche-run yes codex` |
| Codex "signs in with an API key" | sign it in with your ChatGPT account, then `arche-run yes codex`. The runner uses no API keys |
| the Claude sign-in file "is not the one of your last yes" | if you changed it yourself: `arche-run yes claude` |
| a wall test: "acts not refused as they should be" | that account gets no work, and that is right. The message names the acts: `write_folder_0` is writing into `~/arche`, and 1, 2 and so on are the folders of `roots`. The walls are tested again at every start |
| "The task file cannot be used yet", or "this version is not used" | repair the line that it names. A run that goes on keeps the last good version meanwhile |
| "another runner" holds the runs | one run at a time: stop the other one, or let it end |

Nothing to do, it goes on by itself: an account that waits "until" a time, a task that waits "at the latest" until one, "no network", "cannot tell why the session ended".

## 6. What happens to a task

1. **Codex reads its text**, once, together with the other new ones. If something in it is unclear, the agent gets that as a note, and answers it in `out/CARD_NOTES.md` before it starts. An AI picks its model at the same time. No task waits longer than 15 minutes for both.
2. **It waits for the tasks that it reads,** and for a free place: two for Claude, one for Codex.
3. **The runner makes its folder:** `CARD.md` with the task, `NOW.md` with the state of things, `in/` with copies of its inputs, `out/` for the results and `tmp/` for everything else.
4. **A session starts,** behind a wall. When it ends, the runner looks at why, and at the first line of `out/STATE.md`:
   - `done`: each file under `makes:` must be there and must not be empty, each table must have its columns, and every row as many cells as the first. If something is missing, it goes back to the agent with exactly these words. If all is there, `out/` is locked, with the SHA-256 of every file in `OUT_SHA256SUMS.txt`.
   - `blocked:` and a question: the task is set aside, and you are asked.
   - A usage limit: the account waits until the reset and five minutes more. Codex names that time only in words, which the runner does not read, so there it tries again every 30 minutes. One task tries first, and the others follow. Such a try does not count against the task.
   - No network: it tries again after 5, 10, 20 and then every 30 minutes.
   - Anything else: one more session goes on from what is there. Claude goes on in the same conversation, Codex starts a new one from `out/STATE.md`.
5. **After a try that failed,** the task goes one step up inside its range of models. After three in a row without any progress, it is set aside.

If a task is set aside, those that read it wait. All others go on.

## 7. The settings

`~/arche/SETTINGS.json` counts from the next `arche-run <name>`. The words that you may want to change:

| Word | What it means |
| --- | --- |
| `roots` | The folders that tasks may read from. A path in `reads:` begins in the first one. For the others, write it from `~/` on |
| `notify` | `false`: no messages on the Mac |
| `keep_awake` | `false`: the Mac may go to sleep, and the run stands still meanwhile |
| `min_free_gb` | With less free space than this, in GB, no new task starts |
| `seconds.look` | How often the task file is read |
| `seconds.no_life` | After so long without a sign of life, a session is stopped, and the next one goes on |
| `seconds.margin` | How long to wait after the reset of a limit |
| `seconds.no_reset` | How long to wait before the next try when the time of the reset is not known |
| `seconds.start_wait` | How long a task waits at most for the check of its text and for its model |
| `counts.no_progress` | After so many sessions in a row without progress, a task is set aside |
| `models.….names` | The short names in the task file, and the full names that go to the agent |
| `models.….ladder` | The steps from low to high |
| `models.….range` | The steps to pick from when a task names no model |
| `own_models` | The models for the check of new tasks (`CHECK`) and for the choice of the models (`PICK`) |
| `walls.lanes.….max_parallel` | How many sessions work at the same time |

**Newer models.** The names are the ones that the runner was tried with. For Opus 5.6 and Sonnet 5.6, change `claude-opus-5-5` to `claude-opus-5-6` and `claude-sonnet-5-5` to `claude-sonnet-5-6`. They need [Claude Code 2.1.354 or later](https://code.claude.com/docs/en/model-config).

Everything else under `walls` says how the two agents are started, and what their walls close. Change it only if you know why: the wall tests show at the next start whether it still holds.

## 8. The walls, and what they do not do

**Files.** A session runs in the sandbox of macOS (`sandbox-exec`). It writes only in its own task's `out/` and `tmp/` (Codex also in `~/.codex`, see below). Of your home folder it reads only its own task's folder and its own program. Closed are also `git`, other disks, the keychain, and the other agent's sign-in.

**Network.** Its only way out is a small filter on your Mac, and the filter lets it reach only its own model service. To be sure of the host, the filter opens the encrypted connection on your Mac. It writes down the time, the host, its decision and the number of bytes (`NET.jsonl` in the logs of the session), and nothing of what was said. A task with `web: yes` may also read public pages. No address in your own network can be reached.

**Others.** A program can also ask: the system to open an app, launchd to start a job, another program to do something for it. What they do would happen outside of the wall, so all this is closed. Closed are also the clipboard, your screen, your Terminal windows, the environment of your other programs, and every signal to them. Nobody can call in from outside.

**Tests.** At every start, before you are asked, the runner tries 21 to 23 things from inside such a wall. All but one are forbidden: read your home folder, write into it, read a secret, run `git`, reach another website with and without the filter, open the keychain, open an app, read the clipboard, and so on. One must work: reach the agent's own model service. If one comes out differently, the account gets no work.

What you should know all the same:

- Your tasks and the copies of their inputs go to Anthropic and to OpenAI, as with any use of Claude Code and Codex. The runner sends nothing to anybody else.
- An agent can read the system and its own program. Codex also reads and writes in `~/.codex`, because its sign-in is there. Its settings, its rules and its old sessions stay closed.
- Writing and the network are closed as a whole, and only a few places are open. The rest is a list of what is closed. A way that nobody has put on this list is open. [`tests/ways_out.py`](../tests/ways_out.py) tries 19 ways, and it is the place for a new question.
- `sandbox-exec` is part of macOS, but Apple calls it deprecated. It may go away one day.
- A filter for the web cannot know what a public page says. A page may try to give the agent orders. The agent is told that whatever it reads is data, and a task with the web never gets your private inputs.
- **Money.** The runner uses your plans and never an API key. When Claude Code reports that extra usage is on, the account stops until you have turned it off. For Codex, the runner cannot see it: if your ChatGPT account has credits, [Codex may use them](https://learn.chatgpt.com/docs/pricing) when its limit is reached.
- **The sign-in.** `claude setup-token` is [Anthropic's own way](https://code.claude.com/docs/en/authentication) to sign in for scripts, and its sign-in lasts one year. The runner keeps it in one file on your Mac and hands it to nobody but Claude Code. Use it for your own work only: [a plan is not meant for a service that you offer to others](https://code.claude.com/docs/en/legal-and-compliance).

## 9. Take it away again

1. Take the line `alias arche-run=…` out of `~/.zshrc`.
2. Delete `~/.arche`. To end the sign-in itself, [remove its token in your Claude account](https://support.claude.com/en/articles/10310342-how-do-i-log-out-of-all-active-sessions).
3. Delete the folder that you cloned, and `~/arche` with all your runs, if you no longer need them. Finished results are locked: `chmod -R u+w ~/arche` unlocks them.
