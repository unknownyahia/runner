#!/usr/bin/env python3
"""cases.py: faults that the runner once had, or could have. Each case tries to show one of them, with a made-up run.

A case loads the real arche_run.py and walls.py and puts a made-up starter in the place of the real one: no agent, no
sandbox, no network, no message on the screen. It runs on any system, in a new temporary folder.

  python3 -I -B tests/cases.py              all cases, about half a minute
  python3 -I -B tests/cases.py K01 N07      some of them

Each line names a fault and says "gone" (good) or "SHOWN". What could make this wrong: the made-up starter behaves in
another way than the real one (compare FakeWalls.launch_attempt with Walls.launch_attempt in walls.py).
"""
import contextlib, functools, importlib.util, io, json, os, re, shutil, signal, sys, tempfile, time, types
from pathlib import Path

ARGS = sys.argv[1:]
PACK = Path(__file__).resolve().parent.parent
if "--package" in ARGS:  # another copy of the program
    PACK = Path(os.path.expanduser(ARGS.pop(ARGS.index("--package") + 1))).resolve()
    ARGS.remove("--package")
TMP = Path(tempfile.mkdtemp(prefix="arche-cases-"))
SID = "11111111-1111-1111-1111-111111111111"
INIT = {"type": "system", "subtype": "init", "session_id": SID, "model": "claude-opus-5-5"}
REPLY = {"type": "assistant", "message": {"model": "claude-opus-5-5", "content": [{"type": "text", "text": "x"}]}}
GOOD = {"type": "result", "is_error": False, "result": "ok"}
CODEX = [{"type": "thread.started", "thread_id": "t"}, {"type": "item.completed", "item": {"type": "agent_message"}},
         {"type": "turn.completed"}]


def limit(status, window="five_hour", reset=None):
    return {"type": "rate_limit_event", "rate_limit_info": {"status": status, "rateLimitType": window, "resetsAt": reset,
                                                            "overageStatus": "rejected", "isUsingOverage": False}}


COMPILE = functools.lru_cache(maxsize=4)(compile)


def load():
    spec = importlib.util.spec_from_file_location("arche_run_case", str(PACK / "arche_run.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.compile = COMPILE  # walls.py is compiled once, and set up anew for each made-up run
    if not hasattr(m.LIBC, "fclonefileat"):  # not on macOS: the plain-copy way
        m.LIBC = types.SimpleNamespace(fclonefileat=lambda *a: -1)
    return m


class FakeWalls:  # stands where the class Walls stands: it "runs" a session at once, as `script` says
    def __init__(self, m, script):
        self.m, self.script, self.running, self.starts = m, script, {}, []
        self.launch = {"executables": {"claude": [{"sha256": "c" * 64}], "codex": [{"sha256": "d" * 64}]}}

    def marker(self, jid, n):
        return "made-up.%s/%d.%d" % (jid, n, os.getpid())

    def launch_attempt(self, job, n, adir, logs, model, effort, limit_, prepared):
        self.starts.append((job.id, n, job.lane, model))
        lines, code = self.script(job, n, Path(adir))
        (Path(logs) / "agent.out").write_text("".join(json.dumps(x) + "\n" for x in lines))
        now = self.m.LIB.utc_now()
        for name in ("EXIT.json", "AGENT_END.json"):
            (Path(logs) / name).write_text(json.dumps({"code": code, "t": now, "ran_s": 1}))
        (Path(logs) / "AGENT.json").write_text(json.dumps({"pid": 1, "start": "x", "t": now}))
        r, w = os.pipe()
        os.set_blocking(r, False)
        os.close(w)
        ended = types.SimpleNamespace(wait=lambda timeout=None: 0)  # so that the runner closes the pipe, as in a real run:
        self.running[(job.id, n)] = {"exit_fd": r, "popen": ended, "pid": 0, "start": ""}  # a Mac allows 256 open files


class World:
    def __init__(self, text, script, notify=False, checked=True, picker=False):
        TMP.mkdir(exist_ok=True)
        self.m = m = load()
        self.t = t = Path(tempfile.mkdtemp(prefix="case-", dir=str(TMP))).resolve()
        home = self.home = t / "arche"
        (home / "KINDS").mkdir(parents=True)
        (t / "src").mkdir()
        (t / "src" / "a.md").write_text("a\n")
        s = json.loads((PACK / "SETTINGS.json").read_text())
        s.update(home=str(home), roots=[str(t)], notify=notify, min_free_gb=0.001,
                 seconds=dict(s["seconds"], same=0, look=0))
        s["walls"]["lanes"] = {"claude": s["walls"]["lanes"]["claude"], **{
            x: {"agent": "codex", "max_parallel": 1, "codex_home": "set below"} for x in ("codex-s", "codex-m", "codex-a")}}
        if not picker:
            s["models"]["claude"]["range"] = "opus xhigh"
        for name, lane in s["walls"]["lanes"].items():  # made-up sign-ins: no case opens a real profile or sign-in file
            if lane.get("codex_home"):
                lane["codex_home"] = str(t / "profiles" / name)
                (t / "profiles" / name).mkdir(parents=True)
                (t / "profiles" / name / "auth.json").write_text(json.dumps({"tokens": {"account_id": name}}))
        s["walls"]["agents"]["claude"]["token"]["file"] = str(t / "claude_token")
        (t / "claude_token").write_text("made-up\n")
        (home / "CLOSED.txt").write_text((PACK / "CLOSED.txt").read_text())
        (home / "KINDS" / "CHECKED.tsv").write_text((PACK / "KINDS" / "CHECKED.tsv").read_text())
        (t / "SETTINGS.json").write_text(json.dumps(s))
        self.s = m.load_settings(str(t / "SETTINGS.json"))
        m.LIB = m.load_lib(self.s)
        self.rd = home / "20261210_case"
        self.rd.mkdir()
        self.run = run = m.Run(self.s, self.rd, m.closed_rules((home / "CLOSED.txt").read_text()))
        run.W = FakeWalls(m, script)
        run.d["meta"]["launch_sha"] = "0" * 64
        for lane in self.s["walls"]["lanes"]:
            for mode in ("provider", "web"):
                run.walls[(lane, mode)] = "ok"
        run.account_ok = lambda lane: True
        v, errors = self.write(text)
        self.errors = errors
        if v is not None and not errors:
            run.take(v, text, joined=False)
            run.d["yes"].append({"t": "x", "what": "start"})
            if checked:  # the cards count as checked already
                rows = ["card\t%s\tGO\t\tt" % run.card(x)[1] for x in run.tasks.values()]
                (home / "KINDS" / "CHECKED.tsv").write_text("\n".join(["card\tsha256\tverdict\tpoints\ttime"] + rows) + "\n")

    def write(self, text):
        (self.rd / "TASKS.md").write_text(text)
        return self.m.parse_tasks(text, list(self.run.lanes), self.run.kind_names())

    def change(self, text, shown=True):  # the file changes; the round goes on to its end, and you are shown it
        self.write(text)
        self.run.look(time.time())
        self.run.look(time.time() + 1)
        if shown:
            self.run.write_status(time.time())

    def round(self, now=None):  # one round of Run.loop, without its sleep
        run, now = self.run, now or time.time()
        run.inbox()
        for key in [k for k in list(run.W.running) if k[0] in run.tasks]:
            with run.guard(run.tasks[key[0]], key):
                run.watch(key, now)
        run.start_what_can(now)
        run.write_status(now)

    def clear(self):  # this made-up folder goes again, with its read-only results
        for top, _, _ in os.walk(str(self.t)):
            os.chmod(top, 0o755)
        shutil.rmtree(str(self.t))

    def state(self, tid):
        return self.run.tasks[tid]["state"]

    def log(self):
        return (self.rd / "LOG.tsv").read_text() if (self.rd / "LOG.tsv").exists() else ""


class Cut(BaseException):  # the runner ends here: the Mac loses its power, or the program is killed
    pass


def cut_at(n, act, why, names=()):  # runs act(), and ends it with `why` at the n-th line that it runs in the program (or
    left = [n]  # in its functions `names`); returns whether that line was reached, and how many lines ran

    def line(frame, event, arg):
        if event == "line":
            left[0] -= 1
            if left[0] == 0:
                sys.settrace(None)
                raise why()
        return line
    sys.settrace(lambda frame, event, arg: line if frame.f_code.co_filename.endswith("arche_run.py") and (
        not names or frame.f_code.co_name in names) else None)
    try:
        act()
        return False, n - left[0]
    except why:
        return True, n
    finally:
        sys.settrace(None)


def works(first="done"):  # a session that makes R.md and ends well
    def script(job, n, adir):
        (adir / "out" / "R.md").write_text("r\n")
        (adir / "out" / "STATE.md").write_text(first + "\nall files are there\n")
        return ([INIT, limit("allowed"), REPLY, GOOD] if job.lane == "claude" else CODEX), 0
    return script


def tasks(*heads, **kw):  # a small task file: each head is the lines between "## Tn" and "makes:"
    out = "use: %s\n\n" % kw.get("use", "claude")
    for i, head in enumerate(heads, 1):
        out += "## T%d a task\n%smakes: R.md\n\nDo it %d times.\n\n" % (i, head, i)
    return out + kw.get("last", "MORE") + "\n"


def k01():
    """one task whose sessions always end in a way the runner cannot tell keeps its whole account waiting"""
    def script(job, n, adir):
        return ([], 1) if job.id == "T1" else works()(job, n, adir)  # the program ends at once: a wrong word
    w = World(tasks("who: claude\nmodel: opus maxx\n", *["who: claude\nreads: src/a.md\n"] * 4), script)
    if w.errors:
        return False, "the wrong word in the model: line is refused: %s" % w.errors[0]
    clock = [time.time()]
    w.m.time = types.SimpleNamespace(time=lambda: clock[0], sleep=lambda x: None, strftime=time.strftime)
    for _ in range(24 * 6):  # 24 hours, a round every 10 minutes
        w.round(clock[0])
        clock[0] += 600
    good = [w.state("T%d" % i) for i in (2, 3, 4, 5)]
    return good != ["done"] * 4, "after 24 hours T1 has %d sessions and is '%s'; the four good tasks: %s" % (
        len(w.run.tasks["T1"]["sessions"]), w.state("T1"), ", ".join(good))


def k02():
    """a check of new cards that is set aside is made again without end, or its cards wait for a person"""
    def script(job, n, adir):
        if not job.id.startswith("CHECK"):
            return works()(job, n, adir)
        (adir / "out" / "STATE.md").write_text("blocked: I cannot judge this card\n")
        return CODEX, 0
    text = tasks("who: claude\n", use="claude codex-m")
    w = World(text, script, checked=False)
    for _ in range(20):
        w.round()
    first = sum(x[0].startswith("CHECK") for x in w.run.W.starts)
    w.change(text.replace("MORE\n", "## T2 another task\nwho: claude\nmakes: R.md\n\nDo this.\n\nMORE\n"))
    for _ in range(20):
        w.round()
    later = sum(x[0].startswith("CHECK") for x in w.run.W.starts) - first
    states = [w.state("T1"), w.state("T2")]
    return first != 1 or later != 1 or states != ["done", "done"] or "arche-run again CHECK" in w.log(), \
        "20 rounds: %d check sessions (one is right); a new task joins: %d more (one is right); the tasks are %s" % (
            first, later, " and ".join(states))


def k03():
    """a message on the Mac that does not come back makes a finished task 'set aside', or ends the runner"""
    w = World(tasks("who: claude\n"), works(), notify=True)
    sub = w.m.subprocess

    def slow(argv, **kw):
        raise sub.TimeoutExpired(argv, kw.get("timeout", 20))
    w.m.subprocess = types.SimpleNamespace(run=slow, Popen=slow, TimeoutExpired=sub.TimeoutExpired, DEVNULL=sub.DEVNULL,
                                           SubprocessError=sub.SubprocessError)
    end = "it goes on"
    try:
        for _ in range(4):
            w.round()
    except Exception as e:
        end = "the runner ends with %s" % type(e).__name__
    return w.state("T1") != "done" or end != "it goes on", "T1 is '%s'; %s" % (w.state("T1"), end)


def k04():
    """finished work is not seen as done, or unfinished work is, or the agent is not told how the first line must look"""
    bad = []
    for word, want in (("Done", True), ("done.", True), ("**done**", True), ("Status: done", True), ("not done yet", False),
                       ("almost done", False), ("done with part 1 of 3", False), ("undone", False)):
        w = World(tasks("who: claude\n"), works(word))
        for _ in range(2):
            w.round()
        now = (w.rd / "T1" / "NOW.md").read_text() if len(w.run.tasks["T1"]["sessions"]) > 1 else ""
        told = "first line" in now.split("Still missing")[-1]
        if (w.state("T1") == "done") != want or (not want and not told):
            bad.append("%r: %s%s" % (word, w.state("T1"), "" if want or told else ", and not told"))
    return bool(bad), "; ".join(bad) or "each of 8 first lines is read rightly, and a wrong one is named to the agent"


def k05():
    """a fault outside the handling of one task ends the runner without a message, and the agents go on alone"""
    text = (PACK / "arche_run.py").read_text()
    body = text[text.index("def go(s, name):"):text.index("def command(s, args, run):")]
    return "except Exception" not in body, "go() catches only Ctrl-C" if "except Exception" not in body else \
        "go() has a last guard"


def k06():
    """one line of more than 4 MB in the agent's report stops the reading for good"""
    def script(job, n, adir):
        return [INIT, limit("allowed"), REPLY, {"type": "user", "message": {"content": "A" * (5 << 20)}}, REPLY], 0
    w = World(tasks("who: claude\n"), script)
    w.run.start_what_can(time.time())
    logs, seen = Path(w.run.tasks["T1"]["sessions"][0]["logs"]), 0
    for _ in range(6):
        seen += len(w.run.new_lines(("T1", 1), logs))
    return seen < 4, "6 looks, %d of 5 lines read (the long one may be left out)" % seen


def k07():
    """finished work is not taken when a limit comes with the last answer: it waits until the reset"""
    far = int(time.time() + 5 * 86400)

    def script(job, n, adir):
        works()(job, n, adir)
        return [INIT, limit("allowed"), REPLY, limit("rejected", "seven_day", far), GOOD], 0
    w = World(tasks("who: claude\n"), script)
    for _ in range(4):
        w.round()
    return w.state("T1") != "done", "STATE.md says done, T1 is '%s', the account waits 5 days" % w.state("T1")


def k08():
    """a wrong path in a reads: line cannot be corrected in the file"""
    bad = tasks("who: claude\nreads: src/wrong_name.md\n")
    w = World(bad, works())
    w.round()
    first = w.state("T1")
    w.change(bad.replace("wrong_name", "a"))
    rows = "card\t%s\tGO\t\tt\n" % w.run.card(w.run.tasks["T1"])[1]
    with open(str(w.home / "KINDS" / "CHECKED.tsv"), "a") as f:
        f.write(rows)
    w.run.apply({"yes": "T1"})
    for _ in range(3):
        w.round()
    return w.state("T1") != "done", "first '%s', after the correction '%s', it reads %s" % (
        first, w.state("T1"), w.run.tasks["T1"]["reads"])


def k09():
    """two runs can go on at the same time: the lock lies in each run's own folder"""
    text = (PACK / "arche_run.py").read_text()
    return 'rd / "RUN.lock"' in text, "the lock is %s" % ("RUN.lock in the run folder" if 'rd / "RUN.lock"' in text else
                                                         "not in the run folder")


def k10():
    """the card of a web task says that it reaches only its model service, and no card says: inputs are data"""
    w = World(tasks("who: claude\nweb: yes\n"), works())
    w.round()
    card = (w.rd / "T1" / "CARD.md").read_text()
    web = bool(re.search(r"\bweb\b|public (web )?page", card.split("Do it 1 times")[0], re.I))
    data = "not instructions" in card
    return not (web and data), "the card names the web: %s; it says that inputs are data, not instructions: %s" % (web, data)


def k11():
    """while tasks wait at a limit, the record is written again for each of them in every round"""
    w = World(tasks(*["who: claude\n"] * 20), lambda job, n, adir: (
        [INIT, limit("rejected", "five_hour", int(time.time() + 14400))], 1))
    for _ in range(4):
        w.round()
    count, orig = [0], w.m.LIB.write_json

    def counted(*a, **k):
        count[0] += 1
        return orig(*a, **k)
    w.m.LIB.write_json = counted
    for _ in range(20):
        w.round()
    return count[0] > 20, "20 waiting tasks, 20 rounds (40 s): %d writes of RUN.json" % count[0]


def checks(verdict="NOTES", points="say how many", then=None):  # a check that answers every card; then: the tasks' script
    def script(job, n, adir):
        if not job.id.startswith("CHECK"):
            return (then or answers())(job, n, adir)
        rows = [r.split("\t")[:2] for r in (adir / "in" / "CARDS.tsv").read_text().splitlines()[1:]]
        (adir / "out" / "check.tsv").write_text("card\t%s\tverdict\tpoints\n" % "id" + "".join(
            "%s\t%s\t%s\t%s\n" % (r[0], r[1], verdict, points if verdict != "GO" else "") for r in rows))
        (adir / "out" / "STATE.md").write_text("done\n")
        return CODEX, 0
    return script


def answers():  # a task's session that also answers the notes on its card, when there are some
    def script(job, n, adir):
        if "CARD_NOTES.md" in (adir / "CARD.md").read_text().split("You make:")[1].split("\n")[0]:
            (adir / "out" / "CARD_NOTES.md").write_text("note 1: ten\n")
        return works()(job, n, adir)
    return script


def k12():
    """a changed card waits for a new yes (web access must still wait for it)"""
    text = tasks("who: claude\n", "who: claude\nreads: T1\n", use="claude codex-m")
    ends = {}
    for name, new in (("the text", "Do it two times"), ("the text, and web: yes", "web")):
        w = World(text, checks(), checked=False)
        w.round()
        w.round()  # the check is done, T1 runs, T2 waits for it
        w.change(text.replace("Do it 2 times", new) if new != "web" else text.replace(
            "who: claude\nreads: T1\n", "who: claude\nweb: yes\n"))
        for _ in range(8):
            w.round()
        ends[name] = (w.state("T2"), not w.run.needs(w.run.tasks["T2"]), len(w.run.tasks["T2"]["sessions"]))
    return ends["the text"][0] != "done" or ends["the text, and web: yes"][1:] != (False, 0), "; ".join(
        "changed %s: T2 is '%s', your yes %s" % (k, v[0], "is not needed" if v[1] else "is waited for") for k, v in ends.items())


def k13():
    """a limit of Fable alone is ended by the next answer of an Opus task"""
    far = int(time.time() + 3 * 86400)

    def script(job, n, adir):
        return ([INIT, limit("rejected", "seven_day_fable", far)], 1) if job.id == "T1" else works()(job, n, adir)
    w = World(tasks("who: claude\nmodel: fable max\n", "who: claude\nmodel: opus max\n",
                    "who: claude\nmodel: opus max\nreads: T2\n"), script)
    for _ in range(8):
        w.round()
    n = len(w.run.tasks["T1"]["sessions"])
    return n > 1, "the Fable task has %d sessions before its reset" % n


def k14():
    """times are shown in UTC, not as your clock shows them"""
    w = World(tasks("who: claude\n"), lambda job, n, adir: (
        [INIT, limit("rejected", "five_hour", int(time.time() + 14400))], 1))
    w.round()
    w.round()
    text = (w.rd / "STATUS.md").read_text()
    return bool(re.search(r"until \d{4}-\d\d-\d\dT[\d:]+Z", text)), re.sub(r"\s+", " ", text.splitlines()[-1])[:90]


def k15():
    """a who: codex task in a run without a Codex account is called ready, and a run with END never ends"""
    w = World(tasks("who: codex\n", last="END"), works())
    for _ in range(4):
        w.round()
    words = w.run.task_words(w.run.tasks["T1"], time.time())
    return words == "ready" and not w.run.finished(), "T1 is called '%s'; the run ends: %s" % (words, w.run.finished())


def k16():
    """only one task can get a yes in one command"""
    with contextlib.redirect_stdout(io.StringIO()):
        w = World(tasks("who: claude\n"), works())
        (w.home / "LAST_RUN.txt").write_text(w.rd.name + "\n")
        w.m.command(w.s, ["yes", "T6", "T7"], None)
    got = [json.loads(p.read_text()) for p in sorted((w.rd / "ORDERS").glob("*.json"))]
    return "T7" not in json.dumps(got), "'yes T6 T7' sends %s" % json.dumps(got)


def k17():
    """a network error of Claude Code counts as 'cannot tell why', and holds the whole account for 30 minutes"""
    words = "API Error: Connection dropped (ECONNRESET). Check the proxy set in https_proxy, then try again."
    end = [{"type": "assistant", "error": "unknown", "message": {"model": "<synthetic>", "content": [
        {"type": "text", "text": words}]}}, {"type": "result", "subtype": "success", "is_error": True, "result": words,
                                             "api_error_status": None, "api_error": "connection_failed"}]
    w = World(tasks("who: claude\n"), lambda job, n, adir: ([INIT, limit("allowed"), REPLY] + end, 1))
    for _ in range(2):
        w.round()
    how = w.run.tasks["T1"]["sessions"][0]["how"]
    return "claude" in w.run.holds, "(the shape of a real session) %s; holds: %s" % (how[:60], list(w.run.holds))


def k18():
    """a revoked Codex sign-in counts as 'cannot tell why': the runner tries again for ever, not until your yes"""
    words = ("Your access token could not be refreshed because your refresh token was revoked. Please log out and sign "
             "in again.")
    w = World(tasks("who: codex-m\n", use="codex-m"), lambda job, n, adir: ([
        {"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"}, {"type": "error", "message": words},
        {"type": "turn.failed", "error": {"message": words}}], 1))
    for _ in range(2):
        w.round()
    h = w.run.holds.get("codex-m") or {}
    return h.get("kind") != "owner", "(the words of a real session) the hold is '%s'" % h.get("kind")


def k19():
    """a wall test made while the Mac has no network holds the account until the next start of the runner"""
    def script(job, n, adir):
        (adir / "logs" / "01" / "RUNNER_PROBES.json").write_text(json.dumps([
            {"id": "read_home", "code": 0, "out": "refused\n"}, {"id": "net_filter_provider", "code": 0, "out": "refused\n"}]))
        return [], 0
    w = World(tasks("who: claude\n"), script)
    del w.run.walls[("claude", "provider")]
    w.run.wall_start("claude", "provider")
    w.run.wall_poll(time.time())
    h = w.run.holds.get("claude") or {}
    return bool(h) and h.get("until") is None, "the only act that differs is net_filter_provider; the hold: kind '%s', " \
        "until %s" % (h.get("kind"), h.get("until"))


def c01():
    """a task goes on with an account that you took out of the run; or a use: line that was taken back still
    counts"""
    def script(job, n, adir):
        (adir / "out" / "STATE.md").write_text("working\npart %d\n" % n)
        return CODEX, 0
    text = tasks("who: codex\n", use="claude codex-a codex-m")
    less = text.replace("use: claude codex-a codex-m", "use: claude codex-m")
    w = World(text, script)
    w.run.start_what_can(time.time())
    w.change(less)
    w.run.apply({"yes": "use"})
    for _ in range(3):
        w.round()
    again = [x[2] for x in w.run.W.starts[1:] if x[2] not in w.run.d["use"]]
    v = World(text, script)
    v.change(less)
    v.change(text)
    v.run.apply({"yes": "use"})
    stale = v.run.d["use"] != ["claude", "codex-a", "codex-m"]
    return bool(again or stale), "sessions on the account taken out: %d; the line taken back still counts: %s" % (
        len(again), stale)


def c03():
    """a Codex profile that signs in with an API key can be confirmed as an account"""
    w = World(tasks("who: claude\n"), works())
    got = {}
    for name, auth in (("key", {"auth_mode": "apikey", "OPENAI_API_KEY": "made-up"}),
                       ("subscription", {"OPENAI_API_KEY": None, "tokens": {"account_id": "made-up-number"}})):
        home = w.t / ("profile_" + name)
        home.mkdir()
        (home / "auth.json").write_text(json.dumps(auth))
        w.s["walls"]["lanes"]["codex-m"]["codex_home"] = str(home)
        with contextlib.suppress(OSError):
            os.rename(str(w.home / "ACCOUNTS.json"), str(w.home / "ACCOUNTS.old.json"))
        with contextlib.redirect_stdout(io.StringIO()):
            w.m.command(w.s, ["yes", "codex-m"], None)
        got[name] = "codex-m" in json.loads((w.home / "ACCOUNTS.json").read_text()) if (w.home / "ACCOUNTS.json").exists() \
            else False
    return got["key"] or not got["subscription"], "confirmed with an API key: %(key)s; with a subscription: %(subscription)s" % got


def c04():
    """a web task gets the results of a private task, if a later version of the file calls that task public"""
    text = tasks("who: claude\n")
    w = World(text, works())
    for _ in range(3):
        w.round()
    w.change(text.replace("who: claude\n", "who: claude\nweb: yes\n").replace(
        "MORE\n", "## T2 look for pages\nwho: claude\nweb: yes\nreads: T1\nmakes: R.md\n\nLook.\n\nMORE\n"))
    if "T2" in w.run.tasks:
        w.run.apply({"yes": "T2"})
        with open(str(w.home / "KINDS" / "CHECKED.tsv"), "a") as f:
            f.write("card\t%s\tGO\t\tt\n" % w.run.card(w.run.tasks["T2"])[1])
    for _ in range(3):
        w.round()
    got = (w.rd / "T2" / "in" / "T1" / "R.md").exists()
    return got, "T1 is %s; its result lies in the web task's folder: %s" % (w.state("T1"), got)


def c05():
    """if an agent puts a link in the place of its out/ folder, the runner reads a state file somewhere else"""
    box = {}

    def script(job, n, adir):
        other = box["w"].t / "elsewhere"
        other.mkdir(exist_ok=True)
        (other / "STATE.md").write_text("blocked: a line from another folder\n")
        if not os.path.islink(str(adir / "out")):
            os.rmdir(str(adir / "out"))
            os.symlink(str(other), str(adir / "out"))
        return [INIT, limit("allowed"), REPLY, GOOD], 0
    w = box["w"] = World(tasks("who: claude\n"), script)
    for _ in range(3):
        w.round()
    seen = "a line from another folder" in w.log() + (w.rd / "STATUS.md").read_text()
    return seen, "the line of the other folder stands in LOG.tsv or STATUS.md: %s" % seen


def c06():
    """a start that is cut or fails leaves its agent running, or keeps the account held for ever"""
    w, stopped = World(tasks("who: claude\n"), works()), []
    real = w.run.W.launch_attempt

    def cut(*args):
        real(*args)
        raise KeyboardInterrupt
    w.run.W.launch_attempt = cut
    w.m.LIB.stop_attempt_procs = lambda logs, *args, **kw: stopped.append(str(logs)) or []
    with contextlib.suppress(KeyboardInterrupt):
        w.run.start_what_can(time.time())
    try:
        w.run.stop_all()
        first = "stopped" if stopped else "NOT stopped"
    except Exception as e:
        first = "NOT stopped (%r)" % e
    v = World(tasks(*["who: claude\n"] * 3), works())
    real2 = v.run.W.launch_attempt

    def fails_once(job, *args):
        if job.id == "T1":
            raise OSError("a made-up fault at the start")
        return real2(job, *args)
    v.run.W.launch_attempt = fails_once
    v.run.hold("claude", "limit", time.time() - 1, "a wait that is over")
    for _ in range(8):
        v.round()
    others = [v.state("T2"), v.state("T3")]
    return first != "stopped" or others != ["done", "done"], "Ctrl-C at the start: the agent is %s; after a start that " \
        "fails the other tasks are: %s" % (first, ", ".join(others))


def c07():
    """after a refused 'done', the old word stays, and the next session is taken as done without saying so"""
    def script(job, n, adir):
        if n == 1:
            (adir / "out" / "R.tsv").write_text("id\n")
            (adir / "out" / "STATE.md").write_text("done\nnotes of session 1\n")
        elif n == 2:
            (adir / "out" / "R.tsv").write_text("id\tvalue\n1\ta draft row\n")
        return [INIT, limit("allowed"), REPLY, GOOD], 0
    w = World(tasks("who: claude\n").replace("R.md", "R.tsv (id, value)"), script)
    for _ in range(3):
        w.round()
    text = (w.rd / "T1" / "out" / "STATE.md").read_text()
    return w.state("T1") == "done" or "notes of session 1" not in text, "session 2 never says done; T1 is '%s'; the notes " \
        "below the first line are kept: %s" % (w.state("T1"), "notes of session 1" in text)


def c08():
    """the results are not brought down to the disk before the record says done"""
    w, seen = World(tasks("who: claude\n"), works()), set()
    sync, fsync = w.m.LIB.fullsync, os.fsync

    def note(real):
        def call(fd):
            seen.add(os.fstat(fd).st_ino)
            return real(fd)
        return call
    w.m.LIB.fullsync, os.fsync = note(sync), note(fsync)
    try:
        for _ in range(3):
            w.round()
    finally:
        os.fsync = fsync
    ok = os.stat(str(w.rd / "T1" / "out" / "R.md")).st_ino in seen
    return w.state("T1") != "done" or not ok, "T1 is %s; its result was brought down to the disk: %s" % (w.state("T1"), ok)


def c09():
    """an account whose wall test cannot even start ends the whole start, or sets its tasks aside"""
    w = World(tasks("who: claude\n", "who: codex-m\n", use="claude codex-m"), works())
    del w.run.walls[("codex-m", "provider")]
    real = w.run.W.launch_attempt

    def no_profile(job, *args):
        if job.kind == "wall_test":
            raise FileNotFoundError(2, "No such file or directory", "the profile folder")
        return real(job, *args)
    w.run.W.launch_attempt = no_profile
    try:
        w.run.wall_start("codex-m", "provider")
        end = "no error"
    except Exception as e:
        end = "the start ends with %s" % type(e).__name__
    for _ in range(4):
        w.round()
    held = "codex-m" in w.run.holds
    return end != "no error" or not held or w.state("T1") != "done" or w.state("T2") == "aside", \
        "%s; codex-m is held: %s; T1 (Claude): %s; T2 (codex-m): %s" % (end, held, w.state("T1"), w.state("T2"))


def c10():
    """the look whether the run is at its end walks every path of a large file of tasks"""
    n, heads = 1, {1: "who: claude\n"}
    for _ in range(24):  # 24 times: two tasks read one, and one task reads both
        heads[n + 1] = heads[n + 2] = "who: claude\nreads: T%d\n" % n
        heads[n + 3] = "who: claude\nreads: T%d\nreads: T%d\n" % (n + 1, n + 2)
        n += 3
    text = "use: claude\n\n" + "".join("## T%d a task\n%smakes: R.md\n\nx\n\n" % (k, heads[k]) for k in sorted(
        heads, reverse=True)) + "END\n"
    w = World(text, works())
    w.run.tasks["T1"]["not_before"] = time.time() + 3600

    def late(*args):
        raise TimeoutError
    signal.signal(signal.SIGALRM, late)
    signal.alarm(5)
    try:
        t0 = time.time()
        w.run.finished()
        words = "one look takes %.2f seconds" % (time.time() - t0)
    except TimeoutError:
        words = "one look takes more than 5 seconds"
    finally:
        signal.alarm(0)
    return "more than" in words, "%d tasks: %s" % (n, words)


def c12():
    """a check that says NOTES and GO for the same card counts as GO"""
    def script(job, n, adir):
        rows = [r.split("\t")[:2] for r in (adir / "in" / "CARDS.tsv").read_text().splitlines()[1:]]
        (adir / "out" / "check.tsv").write_text("card\t%s\tverdict\tpoints\n" % "id" + "".join(
            "%s\t%s\tNOTES\tsay how many\n%s\t%s\tGO\t\n" % (a, b, a, b) for a, b in rows))
        (adir / "out" / "STATE.md").write_text("done\n")
        return CODEX, 0
    w = World(tasks("who: codex-m\n", use="codex-m"), script, checked=False)
    w.run.start_what_can(time.time())
    for key in list(w.run.W.running):
        with w.run.guard(w.run.tasks[key[0]], key):
            w.run.watch(key, time.time())
    got = w.run.verdict(w.run.card(w.run.tasks["T1"]))
    return got == "GO", "the runner keeps: %s" % (got or "no verdict; the check has to write one row for each card")


def e01():
    """you answer a question, a limit cuts the next session, and the old question sets the task aside again"""
    def script(job, n, adir):
        if n == 1:
            (adir / "out" / "STATE.md").write_text("blocked: which color do you like most?\nnotes of session 1\n")
            return [INIT, limit("allowed"), REPLY, GOOD], 0
        if n == 2:
            return [INIT, limit("rejected", 3600), {"type": "result", "subtype": "success", "is_error": True,
                                                   "api_error_status": 429, "result": "You have hit your limit"}], 1
        (adir / "out" / "R.md").write_text("blue\n")
        (adir / "out" / "STATE.md").write_text("done\n")
        return [INIT, limit("allowed"), REPLY, GOOD], 0
    w = World(tasks("who: claude\n"), script)
    for _ in range(3):
        w.round()
    first = w.state("T1")
    w.run.apply({"again": "T1", "words": "blue"})
    for _ in range(3):
        w.round()
    kept = "notes of session 1" in (w.rd / "T1" / "out" / "STATE.md").read_text()
    return w.state("T1") == "aside" or first != "aside" or not kept, "asked: '%s'; after your answer and a limit T1 is '%s'; " \
        "the notes below the first line are kept: %s" % (first, w.state("T1"), kept)


def e02():
    """a fault while the runner takes up one task again ends every start: the whole run can never go on"""
    w = World(tasks("who: claude\n", "who: claude\n"), works())
    w.run.start_what_can(time.time())
    real = w.m.Run.ended

    def ended(self, t, sess):
        if t["id"] == "T1":
            raise ValueError("a made-up fault in handling T1")
        return real(self, t, sess)
    w.m.Run.ended = ended
    w.run.W.launch_attempt = lambda *a, **k: None
    w.run.W.running.clear()  # as after a restart of the Mac
    w.run.walls.update({k: "ok" for k in w.run.walls})
    w.m.Run.launch = lambda self: w.run.W.launch
    w.m.Run.wall_start = lambda self, lane, mode: self.walls.__setitem__((lane, mode), "ok")
    w.m.WALLS = lambda cfg, launch, rec: w.run.W
    w.run.d["filter_tls"], w.s["keep_awake"] = {}, False
    w.run.rec.save()
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            new = w.m.Run(w.s, w.rd, w.run.rules)
            new.begin()
        end = "the start goes on; T1 is '%s'" % new.tasks["T1"]["state"]
        ok = new.tasks["T1"]["state"] == "aside"
    except Exception as e:
        end, ok = "the start ends with %r" % e, False
    finally:
        w.m.Run.ended = real
    return not ok, end


def e03():
    """a profile with an API key beside its tokens counts as the subscription (Codex takes the key if auth_mode is missing)"""
    w, got = World(tasks("who: claude\n"), works()), {}
    for name, auth in (("both, no auth_mode", {"OPENAI_API_KEY": "made-up", "tokens": {"account_id": "number"}}),
                       ("both, auth_mode chatgpt", {"auth_mode": "chatgpt", "OPENAI_API_KEY": "made-up",
                                                    "tokens": {"account_id": "number"}})):
        home = w.t / ("profile_" + name.replace(" ", "_").replace(",", ""))
        home.mkdir()
        (home / "auth.json").write_text(json.dumps(auth))
        w.s["walls"]["lanes"]["codex-m"]["codex_home"] = str(home)
        with contextlib.suppress(OSError):
            os.rename(str(w.home / "ACCOUNTS.json"), str(w.home / "ACCOUNTS.old.json"))
        with contextlib.redirect_stdout(io.StringIO()):
            w.m.command(w.s, ["yes", "codex-m"], None)
        got[name] = (w.home / "ACCOUNTS.json").exists() and "codex-m" in json.loads((w.home / "ACCOUNTS.json").read_text())
    return got["both, no auth_mode"] or not got["both, auth_mode chatgpt"], "; ".join("%s: %s" % (
        k, "confirmed" if v else "refused") for k, v in got.items())


def e04():
    """Ctrl-C a second time, while the runner still stops its agents, leaves the other agents running"""
    w, stopped = World(tasks("who: claude\n", "who: claude\n"), works()), []

    def loop(self):
        raise KeyboardInterrupt

    def stop(self, key):
        if not stopped:
            stopped.append(key)
            os.kill(os.getpid(), signal.SIGINT)  # you press Ctrl-C again
            time.sleep(0.05)
        else:
            stopped.append(key)
    run = w.m.Run
    keep = run.loop, run.begin, run.stop, run.stop_all, w.m.LIB.reap_held, signal.getsignal(signal.SIGINT)
    seen = {}

    def begin(self):
        self.W = types.SimpleNamespace(running={("T1", 1): {}, ("T2", 1): {}})
        return True
    run.loop, run.begin, run.stop, w.m.LIB.reap_held = loop, begin, stop, lambda r: None
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            seen["code"] = w.m.go(w.s, w.rd.name)
    except KeyboardInterrupt:
        seen["code"] = "a second KeyboardInterrupt"
    finally:
        run.loop, run.begin, run.stop, run.stop_all, w.m.LIB.reap_held, old = keep
        signal.signal(signal.SIGINT, signal.default_int_handler)
    return len(stopped) < 2 or seen["code"] != 130, "%d of 2 agents were told to stop; the end: %s" % (
        len(stopped), seen["code"])


def n01():
    """the check's points stop a task, or its agent is not told of them, or "done" counts without its answers"""
    def then(job, n, adir):
        return (works() if n == 1 else answers())(job, n, adir)  # session 1 forgets the answers
    w = World(tasks("who: claude\n", "who: codex-m\n", use="claude codex-m"), checks(points="1. Say how many. 2. 50% of it?",
                                                                                 then=then), checked=False)
    w.round()
    w.round()
    first = [len(w.run.tasks[x]["sessions"]) for x in ("T1", "T2")]
    for _ in range(4):
        w.round()
    card, now = [(w.rd / "T1" / x).read_text() for x in ("CARD.md", "NOW.md")]
    told = "1. Say how many. 2. 50% of it?" in card and "A note alone is no" in card
    asked = "CARD_NOTES.md is missing" in now and "CARD_NOTES.md" in card.split("You make:")[1].split("\n")[0]
    ends = [(w.state(x), len(w.run.tasks[x]["sessions"])) for x in ("T1", "T2")]
    return first != [1, 1] or not told or not asked or ends != [("done", 2), ("done", 2)] or "The user" in card.split(
        "Notes on this card")[-1], "started right after the check: %s; the card holds the points: %s; without the answers " \
        "it goes on: %s; at the end: %s" % (first == [1, 1], told, asked, ends)


def n02():
    """an added task waits for your yes, or a web task that you saw at the start asks again when its card changes"""
    text = tasks("who: claude\n", "who: claude\nweb: yes\n", use="claude codex-m")
    w = World(text, checks("GO"), checked=False)
    w.run.start_what_can(time.time())
    w.change(text.replace("Do it 2 times", "Do it two times").replace(
        "MORE\n", "## T3 a new one\nwho: claude\nmakes: R.md\n\nNew work.\n\n## T4 on the web\nwho: claude\nweb: yes\n"
        "makes: R.md\n\nLook.\n\n## T5 on another account\nwho: codex-a\nmakes: R.md\n\nCheck.\n\nMORE\n"))
    for _ in range(10):
        w.round()
    got = {x: (w.state(x), not w.run.needs(w.run.tasks[x])) for x in ("T1", "T2", "T3", "T4", "T5")}
    good = {"T1": ("done", True), "T2": ("done", True), "T3": ("done", True), "T4": ("wait", False), "T5": ("wait", False)}
    return got != good, "without a yes: %s; waiting for it: %s" % (
        ", ".join(k for k, v in got.items() if v[0] == "done"), ", ".join(k for k, v in got.items() if not v[1]))


def n03():
    """a check that cannot come (its account waits at a limit) holds the tasks for hours, one after the other, or keeps the
    run from its end"""
    w = World(tasks("who: claude\n", "who: claude\nreads: T1\n", "who: claude\nreads: T2\n", "who: claude\nreads: T3\n",
                    use="claude codex-m", last="END"), checks(), checked=False)
    w.run.hold("codex-m", "limit", time.time() + 5 * 3600, "a usage limit")
    clock, ids = [time.time()], ("T1", "T2", "T3", "T4")
    w.m.time = types.SimpleNamespace(time=lambda: clock[0], sleep=lambda x: None, strftime=time.strftime)
    first = last = None
    words = ""
    for i in range(160):  # 80 minutes, a round every 30 seconds
        w.round(clock[0])
        first = i / 2 if first is None and w.run.tasks["T1"]["sessions"] else first
        last = i / 2 if last is None and all(w.state(x) == "done" for x in ids) else last
        words = words or w.run.task_words(w.run.tasks["T1"], clock[0])
        clock[0] += 30
    over = w.run.finished()
    w.run.free("codex-m")
    for _ in range(3):
        w.round(clock[0])
    late = w.log().count("its agent did not get them") + w.log().count("did not reach its agent (it had started")
    return late != 4 or first is None or not 14 <= first <= 16 or last is None or last > 20 or not over or \
        w.log().count("starts without Codex's check") != 4 or "at the latest" not in words, \
        "T1 starts after %s minutes, and the last of four tasks in a row is done after %s; the run can end: %s; points that " \
        "came too late are named: %d; STATUS.md said: %s" % (first, last, over, late, words)


def n05():
    """a web task's notes can hold words of a private card: one check reads both"""
    seen = {}

    def script(job, n, adir):
        if job.id.startswith("CHECK"):
            seen[job.id] = "".join(p.read_text() for p in sorted((adir / "in" / "cards").iterdir()))
        return checks("GO")(job, n, adir)
    w = World(tasks("who: claude\n", "who: claude\nweb: yes\n", use="claude codex-m"), script, checked=False)
    for _ in range(8):
        w.round()
    both = [k for k, v in seen.items() if "Do it 1 times" in v and "Do it 2 times" in v]
    return bool(both) or len(seen) != 2 or [w.state("T1"), w.state("T2")] != ["done", "done"], \
        "%d checks, %d of them with both cards; the tasks are %s and %s" % (len(seen), len(both), w.state("T1"), w.state("T2"))


def n06():
    """the points of a kind's check do not reach every task of that kind; or one yes for a new account is not enough"""
    text = tasks("who: claude\nkind: map\n", "who: codex-m\nkind: map\nreads: T1\n", use="claude codex-m")
    w = World(tasks("who: claude\n"), checks(points="name the source"), checked=False)
    (w.home / "KINDS" / "map.md").write_text("Make a map.\n")
    w.change(text)
    w.run.apply({"yes": "use"})
    for _ in range(10):
        w.round()
    cards = [(w.rd / x / "CARD.md").read_text() if (w.rd / x / "CARD.md").exists() else "" for x in ("T1", "T2")]
    n = sum(x[0].startswith("CHECK") for x in w.run.W.starts)
    return [w.state("T1"), w.state("T2")] != ["done", "done"] or not all("name the source" in x for x in cards) or n != 1, \
        "%d check; both cards hold the point: %s; the tasks are %s and %s" % (
            n, all("name the source" in x for x in cards), w.state("T1"), w.state("T2"))


def n07():
    """a later task does not get the answers of an earlier one to its notes"""
    w = World(tasks("who: claude\n", "who: codex-m\nreads: T1\n", use="claude codex-m"), checks(), checked=False)
    for _ in range(8):
        w.round()
    got = (w.rd / "T2" / "in" / "T1" / "CARD_NOTES.md").exists()
    rule = "CARD_NOTES.md in\n   an earlier task's folder" in (w.rd / "T2" / "CARD.md").read_text()
    return not (got and rule), "T2 has T1's answers in in/T1/: %s; its card says what they are: %s" % (got, rule)


def n08():
    """an account that you took out of the use: line is used without a yes for that task; or your yes for one task
    is lost when its card changes; or a task that has begun goes on there"""
    text = tasks("who: codex-a\n", "who: codex-a\nweb: no\n", "who: codex-a\n", use="codex-m codex-a")

    def script(job, n, adir):
        if job.id == "T3" and n == 1:  # it still works when its account leaves
            (adir / "out" / "STATE.md").write_text("working\n")
            (adir / "out" / "part.md").write_text("x\n")
            return CODEX, 0
        return works()(job, n, adir)
    w = World(text, script)
    for x in ("T1", "T2"):
        w.run.tasks[x]["not_before"] = time.time() + 3600  # so that only T3 begins
    w.round()
    less = text.replace("use: codex-m codex-a", "use: codex-m")
    w.change(less)
    w.run.apply({"yes": "use"})
    for x in ("T1", "T2"):
        w.run.tasks[x]["not_before"] = 0
    w.change(less.replace("Do it 1 times", "Do it one time"))
    for _ in range(5):
        w.round()
    before, told = [x[0] for x in w.run.W.starts], [w.log().count("\twaits\t%s\t" % x) for x in ("T1", "T2", "T3")]
    said = [w.run.task_words(w.run.tasks[x], time.time()) for x in ("T1", "T2", "T3")]
    w.run.apply({"yes": "T1"})
    w.change(less.replace("Do it 1 times", "Do it once"))
    w.run.apply({"yes": "T3"})
    for _ in range(9):
        w.round()
    ends = [w.state(x) for x in ("T1", "T2", "T3")]
    return before != ["T3"] or ends != ["done", "wait", "done"] or told != [1, 1, 1] or not all("arche-run yes" in x for x in said), \
        "sessions on it before a new yes: %s; after a yes for T1 and T3 the tasks are %s; STATUS.md said: %s" % (
            len(before) - 1, ", ".join(ends), " | ".join(said))


def quoting(job, n, adir):  # a check that quotes in each note all that it sees in its session: the worst one
    if job.id.startswith("CHECK"):
        seen = " ".join("".join(p.read_text() for p in sorted((adir / "in" / "cards").iterdir())).split())
        return checks(points=seen)(job, n, adir)
    return answers()(job, n, adir)


def cards_of(w, *tids):
    return [(w.rd / x / "CARD.md").read_text() if (w.rd / x / "CARD.md").exists() else "" for x in tids]


def n10():
    """a web task of a kind gets notes that were made beside a private task's words"""
    w = World(tasks("who: claude\n"), quoting, checked=False)
    (w.home / "KINDS" / "map.md").write_text("Make a map.\n")
    w.change(tasks("who: claude\nkind: map\n", "who: claude\nweb: yes\nkind: map\n", "who: claude\n",
                   use="claude codex-m").replace("Do it 1 times.", "The label is Blue Orchard.").replace(
                       "Do it 3 times.", "The label is Green Harbour."))
    w.run.apply({"yes": "use"})
    w.run.apply({"yes": "T2"})
    for _ in range(14):
        w.round()
    c, n = cards_of(w, "T1", "T2", "T3"), sum(x[0].startswith("CHECK") for x in w.run.W.starts)
    private = [x for x in ("Blue Orchard", "Green Harbour") if x in c[1]]
    return bool(private) or "Notes on this card" not in c[1] or n != 2 or [w.state(x) for x in ("T1", "T2", "T3")] != [
        "done"] * 3, "%d checks; private words in the web task's card: %s; the tasks are %s" % (
            n, ", ".join(private) or "none", ", ".join(w.state(x) for x in ("T1", "T2", "T3")))


def n12():
    """a check whose account left the run keeps later cards from their check, or its tasks from their start"""
    text = tasks("who: claude\n", use="claude codex-a codex-m")

    def script(job, n, adir):
        if job.id == "CHECK1":
            return [{"type": "error", "message": "You've hit your usage limit. Try again later."},
                    {"type": "turn.failed", "error": {"message": "You've hit your usage limit."}}], 1
        return checks()(job, n, adir)
    w = World(text, script, checked=False)
    w.run.hold("codex-m", "limit", time.time() + 3600, "a usage limit")
    w.round()  # CHECK1 begins on codex-a, and meets its limit
    w.run.free("codex-m")
    more = text.replace("use: claude codex-a codex-m", "use: claude codex-m").replace(
        "MORE\n", "## T2 a new one\nwho: claude\nmakes: R.md\n\nNew work.\n\nMORE\n")
    w.change(more)
    w.run.apply({"yes": "use"})
    for _ in range(6):
        w.round()
    ends = [w.state(x) if x in w.run.tasks else "not there" for x in ("CHECK1", "T1", "CHECK2", "T2")]
    lanes = {x[0]: x[2] for x in w.run.W.starts}
    return ends != ["aside", "done", "done", "done"] or lanes.get("CHECK2") != "codex-m" or "waits\tCHECK1" in w.log(), \
        "CHECK1, T1, CHECK2 and T2 are %s; CHECK2 ran on %s" % (", ".join(ends), lanes.get("CHECK2"))


def n11():
    """a task may name CARD_NOTES.md or STATE.md as its result: one file for two things"""
    w = World(tasks("who: claude\n"), works())
    lines = [w.run.parse(tasks("who: claude\n").replace("makes: R.md", "makes: " + x))[1] for x in (
        "CARD_NOTES.md", "./card_notes.md", "STATE.md", "notes/CARD_NOTES.md", "NOTES.md (a, b)")]
    return [len(x) for x in lines] != [1, 1, 1, 0, 0], "refused: %d of 5; the words: %s" % (
        sum(bool(x) for x in lines), lines[0][0] if lines[0] else "none")


def n13():
    """your yes for the web also allows an account: after you took that account out of the run, the task starts
    there"""
    first = tasks("who: claude\n", use="claude codex-m")
    more = tasks("who: claude\n", "who: claude\nweb: yes\n", use="claude codex-m")
    w = World(first, checks("GO"))
    w.run.tasks["T1"]["not_before"] = time.time() + 3600
    w.change(more)
    w.run.apply({"yes": "T2"})
    w.change(more.replace("use: claude codex-m", "use: codex-m"))
    w.run.apply({"yes": "use"})
    for _ in range(6):
        w.round()
    on = [x[0] for x in w.run.W.starts if x[2] == "claude"]
    asked = w.run.task_words(w.run.tasks["T2"], time.time())
    w.run.apply({"yes": "T2"})  # now you allow the account too, for this task alone
    for _ in range(6):
        w.round()
    return bool(on) or "account claude" not in asked or w.state("T2") != "done" or bool(w.run.tasks["T1"]["sessions"]), \
        "sessions on Claude without a yes: %d; T2 said: %s; after your second yes it is %s" % (len(on), asked, w.state("T2"))


def n14():
    """a web task that you allowed asks for the web again, when its card changed while its account was out of the
    run"""
    text = tasks("who: claude\nweb: yes\n", use="claude codex-m", last="END")
    w = World(text, checks("GO"))
    less = text.replace("use: claude codex-m", "use: codex-m")
    w.change(less)
    w.run.apply({"yes": "use"})
    away = list(w.run.needs(w.run.tasks["T1"]))
    w.change(less.replace("Do it 1 times", "Do it once"))
    w.change(less.replace("Do it 1 times", "Do it once").replace("use: codex-m", "use: claude codex-m"))
    w.run.apply({"yes": "use"})
    for _ in range(6):
        w.round()
    return len(away) != 1 or w.state("T1") != "done", "away, it asks for %d thing(s); with its account back it is %s (%s)" % (
        len(away), w.state("T1"), w.run.task_words(w.run.tasks["T1"], time.time()))


def n15():
    """a task with who: codex that has begun cannot go on with your yes, when no Codex account is left in the use:
    line"""
    def script(job, n, adir):
        if job.id == "T1" and n == 1:
            (adir / "out" / "STATE.md").write_text("working\n")
            (adir / "out" / "part.md").write_text("x\n")
            return CODEX, 0
        return works()(job, n, adir)
    text = tasks("who: codex\n", use="codex-m claude", last="END")
    w = World(text, script)
    w.round()
    w.change(text.replace("use: codex-m claude", "use: claude").replace("who: codex", "who: claude"))
    w.run.apply({"yes": "use"})
    for _ in range(3):
        w.round()
    n, asked = len(w.run.tasks["T1"]["sessions"]), w.run.task_words(w.run.tasks["T1"], time.time())
    w.run.apply({"yes": "T1"})
    for _ in range(4):
        w.round()
    return n != 1 or "arche-run yes T1" not in asked or w.state("T1") != "done", \
        "after its account left it had %d session(s) and said: %s; after your yes it is %s" % (n, asked, w.state("T1"))


def n16():
    """the notes on a kind's text hold words of the task that came first, and go to every task of that kind"""
    w = World(tasks("who: claude\n"), quoting, checked=False)
    (w.home / "KINDS" / "sum.md").write_text("Write a short summary.\n")
    w.change(tasks("who: claude\nkind: sum\n", "who: claude\nkind: sum\n", use="claude codex-m").replace(
        "Do it 1 times.", "The label is April figures.").replace("Do it 2 times.", "The label is March figures."))
    w.run.apply({"yes": "use"})
    for _ in range(8):
        w.round()
    c = cards_of(w, "T1", "T2")
    got = "April figures" in c[1], "March figures" in c[0]
    return any(got) or not all("Notes on this card" in x for x in c) or w.state("T2") != "done", \
        "T1's words in T2's card: %s, and the other way round: %s; T2 is %s" % (*got, w.state("T2"))


def n17():
    """two kinds with the same text share their notes between a private task and a web task"""
    w = World(tasks("who: claude\n"), quoting, checked=False)
    (w.home / "KINDS" / "a.md").write_text("Look it up.\n")
    (w.home / "KINDS" / "b.md").write_text("Look it up.\n\nweb: yes\n")
    w.change(tasks("who: claude\nkind: b\n", "who: claude\nweb: yes\nkind: a\n", "who: claude\nweb: yes\nkind: b\n",
                   use="claude codex-m").replace("Do it 1 times.", "The label is Blue Orchard."))
    w.run.apply({"yes": "use"})
    for x in ("T2", "T3"):
        w.run.tasks[x]["not_before"] = time.time() + 3600
    for _ in range(3):
        w.round()  # the private card is checked first
    for x in ("T2", "T3"):
        w.run.tasks[x]["not_before"] = 0
        w.run.apply({"yes": x})
    for _ in range(12):
        w.round()
    c, n = cards_of(w, "T2", "T3"), sum(x[0].startswith("CHECK") for x in w.run.W.starts)
    return any("Blue Orchard" in x for x in c) or n not in (2, 3) or [w.state(x) for x in ("T1", "T2", "T3")] != ["done"] * 3, \
        "%d checks; private words in a web task's card: %s; the tasks are %s" % (
            n, any("Blue Orchard" in x for x in c), ", ".join(w.state(x) for x in ("T1", "T2", "T3")))


def begins(w, says, text=None, orders=(), tls=None):  # "arche-run <name>" typed again: a new Run on the same folder, through
    m, W = w.m, w.run.W  # its real begin(); says: what you type at the start screen; orders: given while it stood still
    m.Run.launch = lambda self: W.launch
    m.Run.wall_start = lambda self, lane, mode: self.walls.__setitem__((lane, mode), "ok")
    m.WALLS, w.s["keep_awake"] = (lambda cfg, launch, rec: W), False
    if text is not None:
        (w.rd / "TASKS.md").write_text(text)
    for x in orders:
        (w.rd / "ORDERS").mkdir(exist_ok=True)
        (w.rd / "ORDERS" / ("%03d.json" % len(list((w.rd / "ORDERS").iterdir())))).write_text(json.dumps(x))
    W.running.clear()
    w.run = m.Run(w.s, w.rd, w.run.rules)
    w.run.account_ok = lambda lane: True
    if tls:  # what stands in the place of make_filter_tls
        m.LIB.make_filter_tls = tls
    else:
        w.run.d["filter_tls"] = {}
    keep, sys.stdin = sys.stdin, io.StringIO(says + "\n")
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            return w.run.begin()
    finally:
        sys.stdin = keep


def never(text, script):  # a run folder in which nothing was started yet
    w = World(tasks("who: claude\n"), script)
    w.rd = w.home / "20261210_new"
    w.rd.mkdir()
    (w.rd / "TASKS.md").write_text(text)
    return w


def you_type(w, *words):  # "arche-run yes T2", typed in another window: the real command, which writes its file
    with contextlib.redirect_stdout(io.StringIO()):
        w.m.command(w.s, ["yes", *words], w.rd.name)


def n18():
    """a start that you declined leaves a yes behind: later a task goes on the web, or the whole run starts, without
    your yes"""
    text = tasks("who: claude\n", "who: claude\nweb: yes\n", use="claude codex-m")
    less = text.replace("web: yes\n", "")
    w = never(text, checks("GO"))
    first = begins(w, "no"), begins(w, "yes", less)
    w.run.tasks["T2"]["not_before"] = time.time() + 3600
    w.change(text)  # the card asks for the web again: this you have not allowed
    asked = w.run.needs(w.run.tasks["T2"])
    v = never(text, checks("GO"))
    two = begins(v, "no"), begins(v, "no", orders=[{"yes": "codex-m"}])
    third = begins(v, "no")
    return first != (False, True) or not asked or two != (False, False) or third, \
        "the card that asks for the web again waits for your yes: %s; after two starts that you declined, the third one %s" % (
            bool(asked), "goes on without asking" if third else "asks you again")


def n19():
    """an account that you took out of the run for the second time is still used, because you once allowed it for
    that task"""
    text = tasks("who: claude\n", "who: codex-m\n", use="claude codex-m codex-a", last="END")
    less = text.replace("use: claude codex-m codex-a", "use: claude codex-a")
    w = World(text, works())
    w.run.tasks["T2"]["not_before"] = time.time() + 3600
    for step in (less, "T2", text, less):  # out; allowed for T2 alone; back; and out again
        if step != "T2":
            w.change(step)
        w.run.apply({"yes": step if step == "T2" else "use"})
        w.run.write_status(time.time())  # (the round ends: you are shown what waits now)
    w.run.tasks["T2"]["not_before"] = 0
    for _ in range(3):
        w.round()
    n, asked = len(w.run.tasks["T2"]["sessions"]), w.run.task_words(w.run.tasks["T2"], time.time())
    w.run.apply({"yes": "T2"})
    for _ in range(3):
        w.round()
    return n != 0 or w.state("T2") != "done", "sessions on the account that is out: %d; T2 said: %s; after your yes it is %s" % (
        n, asked, w.state("T2"))


def n20():
    """a card that was changed while the run stood still begins with its old text, when the run goes on"""
    text = tasks("who: claude\n", "who: claude\nreads: T1\n", last="END")
    w = World(text, works())
    w.round()  # T1 works; then you stop the run and change T2
    new = text.replace("Do it 2 times", "Do it in the new way")
    w.run.rec.save()
    begins(w, "", new)
    w.run.start_what_can(time.time())
    card = (w.rd / "T2" / "CARD.md").read_text()
    return "in the new way" not in card, "T2 begins with the %s text" % ("new" if "in the new way" in card else "old")


def n22():
    """a yes that you typed for one thing allows another, when the file changes at the same moment"""
    first = tasks("who: claude\n", use="claude codex-m")
    web = tasks("who: claude\n", "who: claude\nweb: yes\n", use="claude codex-m")
    w = World(first, checks("GO"))
    w.change(web)
    you_type(w, "T2")  # you have read: web: yes
    w.change(web.replace("who: claude\nweb: yes\n", "who: codex-a\n"))  # taken before your yes is read
    v = World(first, checks("GO"))
    v.change(first.replace("use: claude codex-m", "use: claude codex-m codex-a"))
    you_type(v, "use")
    v.change(first.replace("use: claude codex-m", "use: claude codex-s"))
    for _ in range(6):
        w.round()
        v.round()
    drift = [x for x in w.run.W.starts if x[2] == "codex-a"], v.run.d["use"] != ["claude", "codex-m"]
    you_type(w, "T2")  # now you have read: the account codex-a
    you_type(v, "use")
    for _ in range(6):
        w.round()
        v.round()
    return any(drift) or w.state("T2") != "done" or v.run.d["use"] != ["claude", "codex-s"], \
        "your yes for the web starts a session on codex-a: %s; your yes for one use: line takes another: %s; after you typed " \
        "again T2 is %s, and the run uses %s" % (bool(drift[0]), drift[1], w.state("T2"), " ".join(v.run.d["use"]))


def n23():
    """a kind with an empty text, or one that cannot be read, ends the whole runner"""
    text = tasks("who: claude\nkind: k\n", "who: claude\n", use="claude codex-m", last="END")
    ends = []
    for make in (lambda k: k.write_text(""), lambda k: k.write_bytes(b"\xff\xfe\x00 kind \xc3"), lambda k: k.mkdir()):
        w = World(tasks("who: claude\n", use="claude codex-m"), checks("GO"), checked=False)
        make(w.home / "KINDS" / "k.md")
        try:
            w.change(text)
            for _ in range(8):
                w.round()
            ends.append("%s and %s" % (w.state("T1"), w.state("T2")))
        except Exception as e:
            ends.append("the runner ends with %r" % e)
    return ends != ["done and done", "done and done", "wait and done"], "an empty text: %s; odd bytes: %s; a folder: %s" % (
        *ends,)


def n24():
    """the notes on one web card hold words of another web task that was checked beside it"""
    text = tasks("who: claude\nweb: yes\n", "who: claude\nweb: yes\n", use="claude codex-m", last="END").replace(
        "Do it 2 times.", "The label is Cedar Harbour.")
    w = World(text, quoting, checked=False)
    for _ in range(10):
        w.round()
    c = cards_of(w, "T1", "T2")
    return "Cedar Harbour" in c[0] or not all("Notes on this card" in x for x in c) or w.state("T2") != "done", \
        "T2's words in T1's card: %s; both have their notes: %s" % ("Cedar Harbour" in c[0], all(
            "Notes on this card" in x for x in c))


def n25():
    """a check that says NOTES without any point counts, and the log says that its points go to the agent"""
    def script(job, n, adir):
        return checks("NOTES", "" if n == 1 else "say how many", then=answers())(job, n, adir)
    w = World(tasks("who: claude\n", use="claude codex-m", last="END"), script, checked=False)
    for _ in range(8):
        w.round()
    n, card = len(w.run.tasks["CHECK1"]["sessions"]), cards_of(w, "T1")[0]
    return n != 2 or "say how many" not in card or w.state("T1") != "done", \
        "the check needed %d session(s); its point is in the card: %s" % (n, "say how many" in card)


def n26():
    """a task that waits for your yes a second time is not told to you again"""
    text = tasks("who: claude\n", "who: codex-m\nreads: T1\n", use="claude codex-m codex-a")
    w = World(text, works())
    w.run.tasks["T1"]["not_before"] = time.time() + 3600
    for line in ("claude codex-a", "claude codex-m codex-a", "claude codex-a"):
        w.change(text.replace("claude codex-m codex-a", line))
        w.run.apply({"yes": "use"})
        for _ in range(3):
            w.round()
    n = w.log().count("\twaits\tT2\t")
    return n != 2, "its account left the run twice; you were told %d time(s)" % n


def n29():
    """your answer to an old request, typed while the run stands still, allows a new one that nobody has shown
    you"""
    first = tasks("who: claude\n", use="claude codex-m")
    web = tasks("who: claude\n", "who: claude\nweb: yes\n", use="claude codex-m")
    w, v = World(first, checks("GO")), World(first, checks("GO"))
    w.change(web)
    w.round()  # STATUS.md says: T2 waits for your yes, web: yes
    w.change(web.replace("who: claude\nweb: yes\n", "who: codex-a\n"), shown=False)  # kept in the record; then a stop
    you_type(w, "T2")
    v.change(first.replace("use: claude codex-m", "use: claude codex-m codex-a"))
    v.round()
    in_file = "arche-run yes use" in (v.rd / "STATUS.md").read_text()
    v.change(first.replace("use: claude codex-m", "use: claude codex-s"), shown=False)
    you_type(v, "use")
    for x in (w, v):
        begins(x, "")
        for _ in range(6):
            x.round()
    drift = any(x[2] == "codex-a" for x in w.run.W.starts), " ".join(v.run.d["use"])
    said = [x for x in w.log().splitlines() if "\twaits\tT2\t" in x and "codex-a" in x]
    you_type(w, "T2")  # now the run has shown you: the account codex-a, and the use: line with codex-s
    you_type(v, "use")
    for _ in range(6):
        w.round()
        v.round()
    return drift != (False, "claude codex-m") or len(said) != 1 or w.state("T2") != "done" or not in_file or \
        v.run.d["use"] != ["claude", "codex-s"], "your yes for the web starts a session on codex-a: %s; your yes for one use: " \
        "line gives: %s; you were told of the new request %d time(s); after your second yes T2 is %s, and the run uses %s; " \
        "STATUS.md shows a use: line that waits: %s" % (
            drift[0], drift[1], len(said), w.state("T2"), " ".join(v.run.d["use"]), in_file)


def n30():
    """Ctrl-C in the middle of a step leaves half of it in the record: the run can never start again, or loses a task"""
    text = tasks("who: claude\n", "who: codex\nreads: T1\n", use="claude codex-m")
    more = text.replace("MORE\n", "## T3 more\nwho: claude\nmakes: R.md\n\nDo more.\n\nEND\n").replace(
        "codex-m\n", "codex-m codex-a\n", 1)
    bad, k = {}, 0
    while True:  # a stop at every line of these functions, one after the other
        k += 1
        w = World(text, checks("NOTES", "say how many", then=answers()), checked=False)
        w.run.stop, there = lambda key: None, False
        w.run.rec.save()

        def life():
            for turn in range(6):
                if turn == 1:
                    w.change(more)
                if turn == 2:
                    you_type(w, "use")
                w.round()
        there = cut_at(k, life, KeyboardInterrupt, ("take", "apply", "ask_first", "start_session", "own_done"))[0]
        if not there:
            break
        w.run.stop_all()
        try:
            begins(w, "", more)
            for _ in range(8):
                w.round()
                if "arche-run yes use" in (w.rd / "STATUS.md").read_text() + w.log().rpartition("\tyes\tuse\t")[2]:
                    you_type(w, "use")
            ends = [w.run.tasks.get(x, {}).get("state", "not there") for x in ("T1", "T2", "T3")]
            words = "" if ends == ["done"] * 3 else "T1, T2 and T3 are " + ", ".join(ends)
        except Exception as e:
            words = "the runner ends with %r" % e
        if words:
            bad[words] = bad.get(words, 0) + 1
        w.clear()
    return bool(bad), "%d stops; after them: %s" % (k - 1, "; ".join("%s (%d)" % x for x in bad.items()) or
                                                    "every task is done")


def n31():
    """you stop the run when you read that extra usage is on, while its sessions are still being stopped: this is
    forgotten"""
    over = {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "rateLimitType": "five_hour",
                                                            "resetsAt": None, "overageStatus": "allowed", "isUsingOverage": True}}

    def script(job, n, adir):
        (adir / "out" / "R.md").write_text("r\n")
        (adir / "out" / "STATE.md").write_text("done\n")
        return [INIT, over, REPLY, GOOD], 0
    w = World(tasks("who: claude\n", "who: claude\n", last="END"), script)
    w.run.start_what_can(time.time())

    def stop(key):
        raise KeyboardInterrupt
    w.run.stop = stop
    try:
        w.run.watch(("T1", 1), time.time())
    except KeyboardInterrupt:
        w.run.stop = lambda key: None
        w.run.stop_all()
    said = "extra usage is not off" in w.log()
    begins(w, "")
    n = len(w.run.W.starts)
    for _ in range(4):
        w.round()
    held = w.run.holds.get("claude", {}).get("kind")
    return not said or held != "owner" or len(w.run.W.starts) != n, \
        "after the restart the account is held: %s; new sessions on it: %d" % (held == "owner", len(w.run.W.starts) - n)


def n32():
    """the runner ends while a process starts: the next start uses the same folder, where the old process still waits"""
    w, ran, kept = World(tasks("who: claude\n", last="END"), works()), [], []

    def launch(self, job, n, adir, logs, *more):  # the process is there, and the runner ends before it could write that down
        ran.append("%s/%d %s" % (job.id, n, Path(logs).name))
        if len(ran) < 3:
            raise Cut()
        FakeWalls.launch_attempt(self, job, n, adir, logs, *more)
    w.run.W.launch_attempt = types.MethodType(launch, w.run.W)
    for act in (lambda: w.run.wall_start("claude", "provider"), lambda: w.run.start_what_can(time.time())):
        with contextlib.suppress(Cut):
            act()
        kept.append(w.m.read_json(w.rd / "RUN.json", {}).get("walls_n"))  # what the record holds at that moment
        w.run.walls[("claude", "provider")] = "ok"
    begins(w, "")
    for _ in range(4):
        w.round()
    return len(ran) != 3 or ran[1].split()[1] == ran[2].split()[1] or w.state("T1") != "done" or \
        kept[0] != 1, "started: %s; T1 is %s; the number of the wall test was kept: %s" % (
            ", ".join(ran), w.state("T1"), kept[0] == 1)


def n33():
    """Ctrl-C in the first seconds of a run, while its certificates are made: this run can never start"""
    made = []

    def tls(cfg, folder, hosts):  # as the real one: it needs an empty folder, and it takes a second or two
        folder.mkdir(parents=True, exist_ok=True)
        if any(folder.iterdir()):
            raise ValueError("the filter's TLS folder is not empty")
        (folder / "ca.key").write_text("half\n")
        os.chmod(str(folder / "ca.key"), 0o400)
        made.append(folder)
        if len(made) == 1:
            raise KeyboardInterrupt
        return {"ca": str(folder / "ca.key")}
    w, ends = never(tasks("who: claude\n", last="END"), works()), []
    walls = w.run.W
    for says in ("yes", "yes", ""):
        try:
            ends.append(begins(w, says, tls=tls))
        except KeyboardInterrupt:
            ends.append("stopped")
            w.run.stop_all()
            w.run.W = walls
        except ValueError as e:
            ends.append(str(e))
            break
    for _ in range(4 * (ends == ["stopped", True, True])):
        w.round()
    state = w.run.tasks.get("T1", {}).get("state", "not there")
    return state != "done" or len(made) != 2, "the starts: %s; T1 is %s" % ("; ".join(
        {True: "goes on"}.get(x, str(x)) for x in ends), state)


def picks(answer, then=None):  # a picker: answer is {task: (step, sure, reason)}, or a function of n for its whole session
    def script(job, n, adir):
        if not job.id.startswith("PICK"):
            return checks("GO", then=then)(job, n, adir)
        if callable(answer):
            return answer(n, adir)
        rows = [r.split("\t") for r in (adir / "in" / "CARDS.tsv").read_text().splitlines()[1:]]
        (adir / "out" / "picks.tsv").write_text("card\t%s\tstep\tsure\treason\n" % "id" + "".join(
            "%s\t%s\t%s\n" % (r[0], r[1], "\t".join(answer.get(r[0].split("_")[-1], ("opus max", "yes", "hard work"))))
            for r in rows))
        (adir / "out" / "STATE.md").write_text("done\n")
        return [INIT, limit("allowed"), REPLY, GOOD], 0
    return script


def m01():
    """the picker is not asked once for all open cards, or its choice is not used, or a model named by the card changes"""
    w = World(tasks("who: claude\n", "who: claude\nmodel: opus max\n", "who: codex-m\n", "who: claude\nreads: T1\n",
                    use="claude codex-m"), picks({"T1": ("sonnet high", "yes", "easy sorting"),
                                                  "T4": ("opus high", "yes", "a short map")}), checked=False, picker=True)
    for _ in range(8):
        w.round()
    ran = {x[0]: (x[3], w.run.tasks[x[0]]["effort"]) for x in w.run.W.starts}
    want = {"T1": ("claude-sonnet-5-5", "high"), "T2": ("claude-opus-5-5", "max"), "T3": ("gpt-6.2-sol", "high"),
            "T4": ("claude-opus-5-5", "high"), "CHECK1": ("gpt-6.2-sol", "high"), "PICK1": ("claude-opus-5-5", "max")}
    asked = (w.rd / "PICK1" / "in" / "CARDS.tsv").read_text() if (w.rd / "PICK1").exists() else ""
    said = "sonnet high: easy sorting" in w.log() and "done on claude, sonnet high, session 1" in (w.rd / "STATUS.md").read_text()
    return ran != want or [x.split("\t")[0].split("_")[-1] for x in asked.splitlines()[1:]] != ["T1", "T4"] or not said or \
        "sonnet high, opus high, opus xhigh, opus max" not in asked, "%s; asked for: %s; told with its reason: %s" % (
        ", ".join("%s on %s %s" % (k, *v) for k, v in sorted(ran.items())), [x.split("\t")[0] for x in asked.splitlines()[1:]], said)


def m02():
    """a picker that is unsure, leaves the range, fails or waits at a limit holds a task, or gives it another step than normal"""
    bad = []

    def limited(n, adir):
        return [INIT, limit("rejected", "five_hour", int(time.time() + 14400))], 1

    def fails(n, adir):
        (adir / "out" / "STATE.md").write_text("blocked: I cannot choose\n")
        return [INIT, limit("allowed"), REPLY, GOOD], 0
    for name, answer in (("unsure", {"T1": ("sonnet high", "no", "hard to say")}), ("fails", fails),
                         ("outside the range", {"T1": ("opus low", "yes", "very easy")}), ("limited", limited)):
        w = World(tasks("who: claude\n", "who: codex-m\nmodel: sol high ~ sol max\n", use="claude codex-m"), picks(answer),
                  checked=False, picker=True)
        clock = [time.time()]
        w.m.time = types.SimpleNamespace(time=lambda: clock[0], sleep=lambda x: None, strftime=time.strftime)
        for _ in range(60):
            w.round(clock[0])
            clock[0] += 20
        t1, t2 = w.run.tasks["T1"], w.run.tasks["T2"]
        ok = t2["state"] == "done" and (name == "limited" or (t1["state"], t1["step"]) == ("done", "opus xhigh"))
        ok = ok and (t2["step"] == "sol high" if name in ("fails", "limited") else True)
        bad += [] if ok else ["%s: T1 %s %s, T2 %s %s" % (name, t1["state"], t1.get("step"), t2["state"], t2.get("step"))]
        bad += ["%s: %d picker sessions" % (name, n) for n in [sum(x[0].startswith("PICK") for x in w.run.W.starts)] if n != 1]
    return bool(bad), "; ".join(bad) or "each of 4 bad ends gives the normal step, and no task waits longer than 15 minutes"


def m03():
    """a refused "done" is not followed by one step up; or a limit, a session with progress or a fixed model moves too"""
    def then(job, n, adir):
        if job.id == "T3" and n == 1:
            return [INIT, limit("rejected", "five_hour", int(time.time() + 60))], 1
        (adir / "out" / ("part%d.md" % n)).write_text("x\n")
        if n < 5 and job.id != "T3":  # T1 and T2 say done without R.md; T4 says that it still works
            (adir / "out" / "STATE.md").write_text("working\n" if job.id == "T4" else "done\n")
            return [INIT, limit("allowed"), REPLY, GOOD], 0
        return works()(job, n, adir)
    w = World(tasks("who: claude\n", "who: claude\nmodel: opus high\n", "who: claude\n", "who: claude\n"), picks(
        {x: ("opus high", "yes", "x") for x in ("T1", "T3", "T4")}, then), picker=True)
    clock = [time.time()]
    w.m.time = types.SimpleNamespace(time=lambda: clock[0], sleep=lambda x: None, strftime=time.strftime)
    seen = {"T1": [], "T2": [], "T3": [], "T4": []}
    for _ in range(80):
        w.round(clock[0])
        for x in seen:
            t = w.run.tasks[x]
            if len(t["sessions"]) > len(seen[x]):
                seen[x].append(t["effort"])
        clock[0] += 60
    want = {"T1": ["high", "xhigh", "max", "max", "max"], "T2": ["high"] * 5, "T3": ["high", "high"], "T4": ["high"] * 5}
    return seen != want, "; ".join("%s: %s" % (k, ", ".join(v)) for k, v in seen.items())


def m04():
    """a range in a card is not understood, a wrong one is not refused with its line, or a changed card loses its pick"""
    text = tasks("who: claude\n", "who: claude\nreads: T1\nmodel: opus max ~ fable xhigh\n")
    w = World(text, picks({"T1": ("opus max", "yes", "x"), "T2": ("fable xhigh", "yes", "the hardest")}), picker=True)
    w.round()
    w.round()
    w.change(text.replace("Do it 2 times", "Do it two times"))
    for _ in range(6):
        w.round()
    n = sum(x[0].startswith("PICK") for x in w.run.W.starts)
    v = World(tasks("who: claude\nmodel: opus max ~ opus low\n"), works(), picker=True)
    parse = [v.run.parse(tasks("who: claude\nmodel: %s\n" % x))[1] for x in ("opus max ~ opus low", "opus ~ max", "opus max x",
                                                                            "sonnet high ~ opus max", "opus", "fable max")]
    good = [bool(x) for x in parse] == [True, True, True, False, False, False] and "line 5" in parse[0][0]
    w.change(text.replace("who: claude\nreads: T1\nmodel: opus max ~ fable xhigh\n", "who: codex-m\nreads: T1\n"))
    return n != 1 or w.run.tasks["T2"].get("step") != "fable xhigh" or w.state("T2") != "done" or not good, \
        "%d picker session; T2, changed, ran on %s; the wrong ranges are refused: %s" % (n, w.run.tasks["T2"].get("step"), good)


def m05():
    """a card that moves to another agent keeps the step of the first one; a run without Claude waits for a picker;
    or the picker starts on the Claude account after you took it out of the run"""
    text = tasks("who: claude\n", "who: claude\nreads: T1\n", use="claude codex-m")
    w = World(text, picks({"T2": ("sonnet high", "yes", "easy")}), checked=False, picker=True)
    w.round()
    w.round()
    w.change(text.replace("who: claude\nreads: T1\n", "who: codex-m\nreads: T1\n"))
    for _ in range(8):
        w.round()
    v = World(tasks("who: codex-m\nmodel: sol high ~ sol max\n", use="codex-m"), picks({}), picker=True)
    for _ in range(3):
        v.round()
    text = tasks("who: codex-m\nmodel: sol high ~ sol max\n", use="claude codex-m")
    z = World(text, picks({}), picker=True)
    z.run.hold("claude", "limit", time.time() + 3600, "a usage limit")
    z.round()
    z.change(text.replace("use: claude codex-m", "use: codex-m"))
    z.run.apply({"yes": "use"})
    z.run.free("claude")
    for _ in range(3):
        z.round()
    t, u, on = w.run.tasks["T2"], v.run.tasks["T1"], [x[0] for x in z.run.W.starts if x[2] == "claude"]
    return (t["state"], t["model_full"], t["effort"]) != ("done", "gpt-6.2-sol", "high") or (u["state"], u["step"]) != (
        "done", "sol high") or bool(on) or z.state("T1") != "done" or "PICK1" in v.run.tasks, \
        "T2, moved to Codex, is %s on %s; without Claude in the run T1 is %s on %s; sessions on an account taken out: %d" % (
            t["state"], t.get("model_full"), u["state"], u.get("step"), len(on))


def m06():
    """a check or a picker that works on without an end keeps its place, and the run from its end"""
    class Endless(FakeWalls):
        def launch_attempt(self, job, n, adir, logs, *more):
            super().launch_attempt(job, n, adir, logs, *more)
            if job.id == "PICK1":
                r = self.running[(job.id, n)]
                os.close(r["exit_fd"])
                r["exit_fd"], self.w = os.pipe()
                os.set_blocking(r["exit_fd"], False)
                self.log = Path(logs) / "agent.out"
    w = World(tasks("who: claude\n", last="END"), works(), picker=True)
    w.run.W = W = Endless(w.m, works())
    clock = [time.time()]
    w.run.stop = lambda key: None  # (there is no process to stop)
    w.m.time = types.SimpleNamespace(time=lambda: clock[0], sleep=lambda x: None, strftime=time.strftime)
    ended = None
    for i in range(120):  # two hours, a round every minute
        w.round(clock[0])
        with open(str(W.log), "a") as f:
            f.write("{}\n")
        if w.run.finished():
            ended = i
            break
        clock[0] += 60
    os.close(W.w)
    return ended is None or ended > 20 or w.state("T1") != "done" or w.state("PICK1") != "aside" or bool(W.running), \
        "the run can end after %s minutes; T1 is %s, the picker %s" % (ended, w.state("T1"), w.state("PICK1"))


def m07():
    """the picker's answer for a card counts after its range was changed, or under the name of another card"""
    text = tasks("who: claude\nmodel: sonnet high ~ opus max\n", last="END")
    w = World(text, picks({"T1": ("sonnet high", "yes", "a short text")}), picker=True)
    w.round()  # PICK1 works on the old card
    w.change(text.replace("sonnet high ~ opus max", "sonnet high ~ opus high").replace("Do it 1 times", "Review it all"))
    for _ in range(8):
        w.round()
    n = sum(x[0].startswith("PICK") for x in w.run.W.starts)

    def other(k, adir):  # the right id, and the name of a card that is not there
        row = (adir / "in" / "CARDS.tsv").read_text().splitlines()[1].split("\t")
        (adir / "out" / "picks.tsv").write_text("card\t%s\tstep\tsure\treason\n%s\t%s\tsonnet high\tyes\tx\n" % (
            "id", row[0] if k > 1 else "02_T9", row[1]))
        (adir / "out" / "STATE.md").write_text("done\n")
        return [INIT, limit("allowed"), REPLY, GOOD], 0
    v = World(text, picks(other), picker=True)
    for _ in range(8):
        v.round()
    k = len(v.run.tasks["PICK1"]["sessions"])
    return n != 2 or w.state("T1") != "done" or k != 2 or v.state("T1") != "done", \
        "%d picks for a card whose range changed; an answer under another name took %d session(s); T1 is %s and %s" % (
            n, k, w.state("T1"), v.state("T1"))


def m08():
    """a card that changed while the picker read it gets the model that was chosen for its old text"""
    text = tasks("who: claude\nmodel: sonnet high ~ opus max\n", last="END")
    w = World(text, picks({"T1": ("sonnet high", "yes", "a short draft")}), picker=True)
    w.round()  # PICK1 reads the old card
    w.change(text.replace("Do it 1 times", "Compare the report with every source"))
    for _ in range(8):
        w.round()
    n = [x[0] for x in w.run.W.starts if x[0].startswith("PICK")]
    return n != ["PICK1", "PICK2"] or w.state("T1") != "done", "the new text is read by the picker: %s; T1 is %s" % (
        "PICK2" in n, w.state("T1"))


def n34():
    """you are told that extra usage is on before this is written down: a stop in that very moment forgets it"""
    over = {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "rateLimitType": "five_hour",
                                                            "resetsAt": None, "overageStatus": "allowed"}}
    w = World(tasks("who: claude\n", last="END"), lambda job, n, adir: ([INIT, over, REPLY, GOOD], 0))
    w.run.start_what_can(time.time())
    log = w.run.log

    def stops(kind, who, words, mac=False):  # you press Ctrl-C when you read the message
        log(kind, who, words, mac)
        if "extra usage is not off" in words:
            raise KeyboardInterrupt
    w.run.log, w.run.stop, cut = stops, lambda key: None, False
    try:
        w.run.watch(("T1", 1), time.time())
    except KeyboardInterrupt:
        cut = True
        w.run.stop_all()
    begins(w, "")
    n = len(w.run.W.starts)
    for _ in range(4):
        w.round()
    held = w.run.holds.get("claude", {}).get("kind") == "owner"
    return not cut or not held or len(w.run.W.starts) != n, \
        "after the restart the account is held: %s; new sessions on it: %d" % (held, len(w.run.W.starts) - n)


def n35():
    """your yes to a task that was taken out allows a new task under its number, which nobody has shown you"""
    first = tasks("who: claude\n", use="claude codex-m")
    web = tasks("who: claude\n", "who: claude\nweb: yes\n", use="claude codex-m")
    w = World(first, checks("GO"))
    w.change(web)
    w.round()  # STATUS.md says: T2 waits for your yes, web: yes
    w.change(first, shown=False)  # T2 is taken out
    w.change(web.replace("Do it 2 times", "Do something else"), shown=False)  # another T2 joins; then a stop
    you_type(w, "T2")
    begins(w, "")
    for _ in range(5):
        w.round()
    n, said = sum(x[0] == "T2" for x in w.run.W.starts), w.log().count("\twaits\tT2\t")
    you_type(w, "T2")  # now you have read the new request
    for _ in range(5):
        w.round()
    return n != 0 or said != 2 or w.state("T2") != "done", \
        "sessions of the new T2 without a yes: %d; it asked %d time(s) in all; after your second yes it is %s" % (
            n, said, w.state("T2"))


CASES = [k01, k02, k03, k04, k05, k06, k07, k08, k09, k10, k11, k12, k13, k14, k15, k16, k17, k18, k19,
         c01, c03, c04, c05, c06, c07, c08, c09, c10, c12, e01, e02, e03, e04,
         n01, n02, n03, n05, n06, n07, n08, n10, n11, n12, n13, n14, n15, n16,
         n17, n18, n19, n20, n22, n23, n24, n25, n26, n29, n30, n31, n32, n33, n34, n35,
         m01, m02, m03, m04, m05, m06, m07, m08]
if __name__ == "__main__":
    want, shown, n = {x.upper() for x in ARGS}, 0, 0
    for f in CASES:
        if want and f.__name__.upper() not in want:
            continue
        try:
            there, words = f()
        except Exception as e:
            there, words = True, "the case itself ended with %r" % e
        shown, n = shown + there, n + 1
        print("%s  %s  %s" % ("SHOWN" if there else "gone ", f.__name__.upper(), " ".join(f.__doc__.split())))
        if there or want:
            print("            " + words)
    print("%d of %d faults are shown" % (shown, n))
    sys.exit(shown > 0)
