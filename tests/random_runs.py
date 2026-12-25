#!/usr/bin/env python3
"""random_runs.py: random runs, the hard way, with made-up agents and a made-up clock.

The test keeps its own book of what you allowed: what you had read when you typed it, and nothing else. You read what a
person can read: STATUS.md, or the last message (LOG.tsv). It looks at every start of a session and at every task that
waits:

  0. no run starts without your yes at the start, also after starts that you declined;
  1. an account is used only if it is in the use: line that you approved, or if you allowed it for this task (and have
     not taken it out of the run after that);
  2. a task goes on the web only if you saw it at the start, or allowed it when it asked;
  3. a task never asks for something that you have allowed already; and each time that it begins to ask, you are told;
  4. no word of a private task stands in a web task's card or inputs, and no word of any other task in a web task's card,
     even if Codex's check quotes all that it sees; with a check that quotes only the card it writes about, no word of
     any other task stands in any card;
  5. a model step comes from a picker's sure answer for this agent and this range, or is the normal one;
  6. no task waits longer than 15 minutes for its check or its model, and at the end every task is done;
  7. a task begins with the newest text of the file, also when that changed while the run stood still;
  8. the results of a task that is done never change.

Meanwhile accounts leave and come back, cards and kinds change (also to an empty text), tasks join, leave and come back,
sessions last long, end badly or wait at limits, and the runner is stopped (Ctrl-C) or cut (a loss of power) and started
again: between two rounds, or at any line of the program in the middle of one, also while it starts. You type the real
commands, also while the run stands still, and at times the file changes before they are read.

  python3 -I -B tests/random_runs.py 60 [first number]       60 runs, about half a minute

The last line must say 'bad': 0. A web task that reads private work is refused by the runner: that counts as an end.
"""
import collections, contextlib, importlib.util, io, json, os, random, sys, time, traceback, types
from pathlib import Path
HERE = Path(__file__).resolve().parent
PACK = sys.argv[3] if len(sys.argv) > 3 else str(HERE.parent)
COUNT, FIRST = int(sys.argv[1]) if len(sys.argv) > 1 else 60, int(sys.argv[2]) if len(sys.argv) > 2 else 0
sys.argv = ['cases.py', '--package', PACK]


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


c = module('cases', HERE / 'cases.py')
CODEX = ["codex-m", "codex-a", "codex-s"]


class Slow(c.FakeWalls):  # sessions that last: the pipe of a session is closed when its time has come
    def __init__(self, m, script, lasts, clock):
        super().__init__(m, script)
        self.lasts, self.clock, self.open = lasts, clock, {}

    def launch_attempt(self, job, n, adir, logs, *more):
        super().launch_attempt(job, n, adir, logs, *more)
        k, r = (job.id, n), self.running[(job.id, n)]
        os.close(r["exit_fd"])
        r["exit_fd"], w = os.pipe()
        os.set_blocking(r["exit_fd"], False)
        self.open[k] = (w, self.clock[0] + self.lasts(job))

    def tick(self, all_of=None):
        for k, (w, t) in list(self.open.items()):
            if t <= self.clock[0] or all_of in (k, True):
                os.close(w)
                del self.open[k]


def one(seed):
    R, clock, bad, tries = random.Random(seed), [1.8e9], [], collections.Counter()
    polite = R.random() < .5  # the check quotes only the card that it writes about
    use = [list(R.choice([["claude", "codex-m"], ["claude", "codex-m", "codex-a"], ["codex-m", "claude", "codex-s"]]))]
    heads, body, gone, hold = {}, {}, [], {}  # the file, as you write it
    book, allowed, given, typed = {"use": list(use[0])}, collections.defaultdict(set), collections.defaultdict(set), {}
    since, asked, told, final = {}, {}, collections.Counter(), {}
    private = lambda i: "web: yes" not in heads[i]
    word = lambda i: ("SECRET-T%d." if private(i) else "OPEN-T%d.") % i
    fault = bad.append

    # ---------------------------------------------------------------- the file of tasks
    def head(i):
        w = R.choice(["claude", "claude", "codex", "codex-m", "codex-a"])
        web = w == "claude" and R.random() < .35
        h = "who: %s\n" % w + "web: yes\n" * web
        others = [j for j in heads if j < i and (not web or not private(j))]
        if others and R.random() < .5:
            h += "reads: T%d\n" % R.choice(others)
        if R.random() < .3:
            h += "model: %s\n" % R.choice(["opus max", "sonnet high ~ opus max", "opus high ~ fable xhigh"] if w == "claude"
                                          else ["sol max", "sol low ~ sol max", "sol high ~ sol max"])
        return h + ("kind: k%d\n" % R.randint(1, 3) if R.random() < .4 else "")

    def text(last):
        return "use: %s\n\n" % " ".join(use[0]) + "".join("## T%d a task\n%smakes: R.md\n\n%s\n\n" % (
            i, heads[i], body[i]) for i in sorted(heads)) + last + "\n"

    def change(x, step):  # one change in the file
        run, readers = hold["run"], lambda i: [j for j in heads if "reads: T%d\n" % i in heads[j]]
        if x < .06:  # an account leaves or comes back
            k, u = R.choice(["claude", *CODEX]), list(use[0])
            u = [y for y in u if y != k] if k in u and len(u) > 1 else u + [k] * (k not in u)
            if any("who: codex\n" in heads[i] for i in heads) and not any(y.startswith("codex") for y in u):
                u.append("codex-m")
            use[0] = u
        elif x < .12:  # a card changes, and at times its head
            i = R.choice(list(heads))
            if R.random() < .5 and not (readers(i) and not private(i)):
                heads[i] = head(i)
            body[i] = word(i) + " Version %d." % step
        elif x < .16 and len(heads) < 9:  # a task joins, or comes back under its old number
            j = R.choice(gone) if gone and R.random() < .5 else max(list(heads) + gone) + 1
            gone[:] = [g for g in gone if g != j]
            if "T%d" % j not in run.tasks:
                heads[j] = head(j)
                body[j] = word(j) + " New."
        elif x < .18:  # a task that nobody reads and that has not begun is taken out
            i = R.choice(list(heads))
            if len(heads) > 2 and not readers(i) and not run.tasks.get("T%d" % i, {}).get("sessions"):
                del heads[i], body[i]
                gone.append(i)

    # ---------------------------------------------------------------- the agents
    def script(job, k, adir):
        run, t = hold["run"], hold["run"].tasks[job.id]
        own, claude, web = not job.id.startswith("T"), job.lane == "claude", job.kind == "web"
        if job.lane not in book["use"] and (own or job.lane not in allowed[job.id]):
            fault("%s starts on %s, which you did not allow (use: %s)" % (job.id, job.lane, book["use"]))
        if web and "web" not in allowed[job.id]:
            fault(job.id + " goes on the web, which you did not allow")
        if not own:
            if k == 1 and m.sha((rd / "TASKS.md").read_text()) not in (run.d["versions"][-1]["sha256"], run.refused):
                fault("%s starts with an older text than the file's" % job.id)
            card = (adir / "CARD.md").read_text()
            if web and "SECRET" in card + "".join(p.read_text() for p in (adir / "in").rglob("*") if p.is_file()):
                fault("private words in the web task " + job.id)
            words = [x for x in card.replace(".", " ").split() if x.startswith(("SECRET-", "OPEN-")) and
                     x.split("-")[1] != job.id]
            if (polite or web) and words:
                fault("%s's card holds words of another task: %s" % (job.id, words[:3]))
            if k == 1 and t["step"] != run.normal(t) and \
                    t["step"] not in given[(job.id, t["who"], ", ".join(run.steps(t)))]:
                fault("%s runs on %s, which no picker chose for it" % (job.id, t["step"]))
        ok = ([c.INIT, c.limit("allowed"), c.REPLY, c.GOOD] if claude else c.CODEX), 0
        state = lambda x: (adir / "out" / "STATE.md").write_text(x + "\n")
        tries[job.id] += 1
        if tries[job.id] <= 5 and R.random() < .35:
            end = R.choice(["limit", "net", "unclear", "work"] + (["nonsense"] if own else ["early"]))
            if end == "limit":
                return ([c.INIT, c.limit("rejected", "five_hour", int(clock[0] + R.choice([600, 14400])))], 1) if claude else (
                    [{"type": "error", "message": "You've hit your usage limit. Try again later."},
                     {"type": "turn.failed", "error": {"message": "You've hit your usage limit."}}], 1)
            if end == "net":
                return ([c.INIT, {"type": "result", "is_error": True, "result": "x", "api_error": "connection_failed"}], 1) \
                    if claude else ([{"type": "error", "message": "stream disconnected before completion"}, {
                        "type": "turn.failed", "error": {"message": "stream disconnected before completion"}}], 1)
            if end == "unclear":
                return [], 1
            if end == "nonsense":
                (adir / "out" / ("check.tsv" if job.id.startswith("CHECK") else "picks.tsv")).write_text("x\n")
            if end == "work":
                (adir / "out" / ("part%d.md" % k)).write_text("p\n")
            state("done" if end in ("early", "nonsense") else "working")
            return ok
        if own:
            files = {p.name: " ".join(p.read_text().split()) for p in (adir / "in" / "cards").iterdir()}
            lines = [x.split("\t") for x in (adir / "in" / "CARDS.tsv").read_text().splitlines()]
            if any("yes" in x[2:3] for x in lines[1:]) and len(lines) > 2 and job.id.startswith("CHECK"):
                fault("%s reads a web card beside others" % job.id)
        if job.id.startswith("CHECK"):
            (adir / "out" / "check.tsv").write_text("card\t%s\tverdict\tpoints\n" % lines[0][1] + "".join(
                "%s\t%s\tNOTES\t%s\n" % (x[0], x[1], ("Mind: " + (files[x[0]] if polite else " ".join(
                    files.values())))[:3000]) for x in lines[1:]))
        elif own:
            out = "card\t%s\tstep\tsure\treason\n" % lines[0][1]
            for tid, cid, normal, steps in lines[1:]:
                step, sure = R.choice(steps.split(", ") + ["fable high"]), R.choice(["yes", "yes", "no"])
                for x in ["claude"] if not steps.startswith("sol") else ["codex", *CODEX]:
                    given[(tid, x, steps)] |= {step} if sure == "yes" else set()
                out += "%s\t%s\t%s\t%s\twhy\n" % (tid, cid, step, sure)
            (adir / "out" / "picks.tsv").write_text(out)
        else:
            if "Notes on this card" in card:
                (adir / "out" / "CARD_NOTES.md").write_text("I read: " + card.split("Notes on this card")[1])
            i = int(job.id[1:])
            (adir / "out" / "R.md").write_text("result of %s; %s\n" % (job.id, word(i) if i in heads and private(i) != web
                                                                       else "x"))
        state("done")
        return ok

    # ---------------------------------------------------------------- the runner, and you at the keyboard
    w = c.World("use: claude\n\n## T1 x\nwho: claude\nmakes: R.md\n\nx\n\nMORE\n", script, checked=False, picker=True)
    m, rd = w.m, w.home / "20261210_hard"
    rd.mkdir()
    w.rd, w.s["keep_awake"] = rd, False
    slow = R.choice([0, .15, .3])
    W = Slow(m, script, lambda job: R.choice([200, 600, 1500, 5000]) if R.random() < slow else 0, clock)
    quiet = lambda: contextlib.redirect_stdout(io.StringIO())
    write = lambda last: (rd / "TASKS.md").write_text(text(last))
    kind = lambda k, v: (w.home / "KINDS" / ("k%d.md" % k)).write_text("" if v == "D" and R.random() < .5 else (
        "Kind %s.\n" % v) + "\nweb: yes\n" * R.choice([0, 0, 1]))  # at times a copy of another kind, or empty

    m.time = types.SimpleNamespace(time=lambda: clock[0], sleep=lambda x: None, strftime=time.strftime)
    m.WALLS = lambda *a: W

    def start(yes=True, cut=0):  # arche-run hard: a new Run on the folder, through its real begin(); True if it goes on
        run = hold["run"] = m.Run(w.s, rd, w.run.rules)
        read()  # (a cut can come after the runner had kept your yes, and before the book was written)
        run.launch, run.account_ok, run.d["filter_tls"] = (lambda: W.launch), (lambda lane: True), {}
        run.wall_start = lambda lane, mode: run.walls.__setitem__((lane, mode), "ok")
        run.stop = lambda key: W.tick(key)
        reads = run.inbox

        def start_screen():  # you see the tasks as they are now; at times the file changes while you read
            shown = [tid for tid, t in run.tasks.items() if t["web"]]
            if yes:
                run.d["yes"].append({"what": "start"})
                for tid in shown:
                    allowed[tid].add("web")
                if R.random() < .3:
                    change(R.random() * .18, 0)
                    write("MORE")
            return yes

        def inbox():  # the runner reads your orders, and the book is written at the same moment
            reads()
            read()
        run.inbox, run.start_screen = inbox, start_screen
        with quiet():
            if cut and c.cut_at(cut, run.begin, c.Cut)[0]:
                stop(R.random() < .5)
                if R.random() < .5:  # and you answer what you can read now
                    types_yes(False)
                return start(yes)
            return run.begin() if not cut else True

    def stop(ctrl_c):  # Ctrl-C, or a cut without any notice
        if ctrl_c:
            hold["run"].stop_all()
        W.tick(True)
        for r in [r for r in W.running.values() if r.get("exit_fd") is not None]:
            os.close(r["exit_fd"])  # as the Mac does when a program ends
        W.running.clear()
        since.clear()

    def types_yes(late):  # you answer one thing that waits for you; the book keeps what you have read there
        run, status = hold["run"], (rd / "STATUS.md").read_text() if (rd / "STATUS.md").exists() else ""
        rows = [x.split("\t") for x in (rd / "LOG.tsv").read_text().splitlines()] if (rd / "LOG.tsv").exists() else []
        waits, use_rows = {}, [x[3] for x in rows if x[1:3] in (["use", "use:"], ["waits", "use"])]
        for line in [x for x in status.splitlines() if "(arche-run yes T" in x]:
            waits[line.split()[0]] = line
        for tid in [x for x in waits if R.random() < .3]:  # the last message on the screen, and not the file
            waits[tid] = ([x[3] for x in rows if x[1:3] == ["waits", tid]] or [waits[tid]])[-1]
        in_file = [x for x in status.splitlines() if x.startswith("use: ")]
        if in_file or len(use_rows) > hold.get("uses", 0):
            waits["use"] = R.choice(in_file + use_rows[-1:])
        if typed:  # you wait for the answer to your last yes
            return
        with quiet():
            if waits:
                what = R.choice(sorted(waits))
                typed[what] = waits["use"].split("'")[1].split() if what == "use" else {
                    x for x in ["web", *run.lanes] if ("web: yes" if x == "web" else "account %s " % x) in
                    waits[what].replace(",", " ") + " "}
                hold["uses"] = len(use_rows) if what == "use" else hold.get("uses", 0)
                m.command(w.s, ["yes", what], rd.name)
            elif late:
                aside = [x.split()[0] for x in status.splitlines() if x.startswith("T") and " set aside: " in x]
                if aside:
                    m.command(w.s, ["again", R.choice(aside), "go on"], rd.name)

    def read():  # the runner has read your orders: what you had read when you typed them is allowed from now on
        run = hold["run"]
        for y in [y["what"] for y in run.d["yes"][hold.get("seen", 0):] if y["what"] in typed]:
            if y == "use":  # an account that you take out is out for every task
                for v in allowed.values():
                    v -= set(book["use"]) - set(typed[y])
                book["use"] = list(typed[y])
            else:
                allowed[y] |= typed[y]
        hold["seen"] = len(run.d["yes"])
        if not [x for x in (rd / "ORDERS").glob("*.json") if x.name not in run.d["applied"]]:
            typed.clear()  # your orders are read: used or not, you know the answer
        for tid in [x for x in allowed if x not in run.tasks]:
            del allowed[tid]  # a task that left takes your yes with it

    def look():
        hold["run"].look(clock[0])
        hold["run"].look(clock[0] + 1)

    # ---------------------------------------------------------------- one run
    for i in range(1, R.randint(2, 6) + 1):
        heads[i] = head(i)
        body[i] = word(i) + " Work."
    for k in (1, 2, 3):
        kind(k, R.choice("AB"))
    for _ in range(R.choice([0, 0, 1, 2])):  # a start that you decline, of an earlier text of the file
        real = dict(heads), dict(body)
        for i in heads:
            if R.random() < .6:
                heads[i], body[i] = "who: claude\n" + "web: yes\n" * R.randint(0, 1), "OPEN-T%d. Older." % i
        write("MORE")
        if start(yes=False):
            return ["it goes on without your yes at the start"], {}, 0, 0, 0
        heads.update(real[0])
        body.update(real[1])
        if R.random() < .6:
            with quiet():
                m.command(w.s, ["yes", R.choice(["codex-m", "claude", "T1", "T2", "use"])], rd.name)
    write("MORE")
    if not start():
        return ["it does not start: " + text("MORE")], {}, 0, 0, 0
    if not any(y["what"] == "start" for y in hold["run"].d["yes"]):
        return ["it goes on without your yes at the start"], {}, 0, 0, 0
    restarts, busy, cuts = 0, 90, [0]  # the file changes during the first 90 rounds
    for step in range(5000):
        x, y = R.random(), R.random()
        if y < (.12 if step < busy else .5):  # you type; at times the file changes before it is read
            types_yes(step > busy)
        if step < busy:
            if x < .18:
                change(x, step)
                write("MORE")
                look()
            elif x < .22:
                kind(R.randint(1, 3), R.choice("ABCD"))
            elif x < .3:  # stopped, or cut, and started again: between two rounds, or in the middle of one
                ctrl_c = R.random() < .5
                if R.random() < .75:
                    if R.random() < .6:
                        change(R.random() * .18, step)
                        write("MORE")
                    w.run = hold["run"]
                    W.tick()
                    done, lines = c.cut_at(R.randint(1, hold.get("lines", 1500)), lambda: (look(), w.round(clock[0])),
                                         KeyboardInterrupt if ctrl_c else c.Cut)
                    hold["lines"] = max(200, lines if not done else hold.get("lines", 1500))
                    cuts[0] += done
                stop(ctrl_c)
                if R.random() < .5:  # you answer while the run stands still
                    types_yes(False)
                if R.random() < .5:  # and the file changes
                    change(R.random() * .18, step)
                    write("MORE")
                restarts += 1
                start(cut=R.randint(1, 1200) if R.random() < .2 else 0)
        if step == busy:
            write("END")
            look()
        w.run = hold["run"]
        W.tick()
        w.round(clock[0])
        run, log = hold["run"], (rd / "LOG.tsv").read_text() if (rd / "LOG.tsv").exists() else ""
        for tid in run.d["order"]:
            t = run.tasks[tid]
            say = run.task_words(t, clock[0]) if t["state"] == "wait" else ""  # as STATUS.md shows it
            if t["state"] == "done" and final.setdefault(tid, m.out_sha(rd / tid / "out")) != m.out_sha(rd / tid / "out"):
                fault("the results of %s changed after it was done" % tid)
            if "arche-run yes" in say:
                if "web: yes" in say and "web" in allowed[tid]:
                    fault("%s asks again for the web" % tid)
                for lane in run.lanes:
                    if "account %s " % lane in say.replace(",", " ") + " " and lane in book["use"] + list(allowed[tid]):
                        fault("%s asks again for %s: %s (use: %s)" % (tid, lane, say, book["use"]))
                n = log.count("\twaits\t%s\t%s\n" % (tid, say))
                if asked.get(tid) != say and n <= told[(tid, say)]:
                    fault("%s begins to ask, and you are not told: %s" % (tid, say))
                told[(tid, say)] = n
            asked[tid] = say if "arche-run yes" in say else ""
            mark = (tid, t["text_sha"], (run.card(t) or ("", ""))[1])  # a changed card or kind begins a new wait
            if "at the latest" in say:
                since.setdefault(mark, clock[0])
                if clock[0] - since[mark] > 1300:
                    fault("%s waits %d seconds: %s" % (tid, clock[0] - since[mark], say))
        if bad:
            break
        clock[0] += R.choice([2, 30, 300])
        if step > busy + 2 and run.finished() and (all(run.tasks[y]["state"] == "done" for y in run.d["order"]) or step > 700):
            break
    run = hold["run"]
    st = {y: run.tasks[y]["state"] for y in run.d["order"]}
    closed = [y for y in st if "a web task reads only web tasks" in run.tasks[y].get("reason", "")]  # refused by rule
    if not bad and not all(v == "done" or y in closed or closed and run.after_aside(run.tasks[y]) for y, v in st.items()):
        bad.append("not at its end: " + json.dumps({y: run.task_words(run.tasks[y], clock[0])[:160] for y in run.tasks
                                                    if run.tasks[y]["state"] != "done"}))
    log = (rd / "LOG.tsv").read_text()
    if "a mistake in handling" in log or "\tmistake\t" in log:
        bad.append("a mistake: " + [x for x in log.splitlines() if "mistake" in x][0][:400])
    W.tick(True)
    return bad, st, restarts, len(run.d["checks"]), cuts[0]


if __name__ == "__main__":
    tot, shown = collections.Counter(), 0
    for seed in range(FIRST, FIRST + COUNT):
        try:
            b, st, again, own, cuts = one(seed)
        except Exception:
            print(seed, "ERROR", traceback.format_exc()[-1500:])
            shown += 1
            if shown > 3:
                break
            continue
        tot["runs"] += 1
        tot["tasks"] += len(st)
        tot["done"] += sum(v == "done" for v in st.values())
        tot["restarts"] += again
        tot["cuts in a round"] += cuts
        tot["checks and picks"] += own
        if b:
            shown += 1
            print(seed, b[:2])
            if shown > 7:
                break
    print({**dict(tot), "bad": shown})
    sys.exit(shown > 0)
