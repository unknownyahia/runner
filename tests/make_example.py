#!/usr/bin/env python3
"""make_example.py: makes the two recorded runs in examples/, which the screen can show without any account.

The runner itself makes them: its real program works through the real TASKS.md, with made-up agents and a clock that runs
fast. So the record, the waits, the order and the words are the runner's own; what the agents "do" is made up.

Run it:  TZ=UTC python3 -I -B tests/make_example.py       (a few seconds)
"""
import contextlib, importlib.util, io, json, os, shutil, sys, time, types
from pathlib import Path

HERE = Path(__file__).resolve().parent
PACK = HERE.parent
sys.argv = ["cases.py", "--package", str(PACK)]
spec = importlib.util.spec_from_file_location("cases", str(HERE / "cases.py"))
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)
MINUTE = 60


class Agents(c.FakeWalls):  # made-up agents whose sessions last, on the fast clock
    def __init__(self, m, script, lasts, clock):
        super().__init__(m, script)
        self.lasts, self.clock, self.open = lasts, clock, {}

    def launch_attempt(self, job, n, adir, logs, model, effort, limit_, prepared):
        r, w = os.pipe()
        os.set_blocking(r, False)
        self.running[(job.id, n)] = {"exit_fd": r, "popen": types.SimpleNamespace(wait=lambda timeout=None: 0), "pid": 0,
                                     "start": ""}
        self.open[(job.id, n)] = [w, self.clock[0] + self.lasts(job.id, n), job, Path(adir), Path(logs)]
        self.report(job.lane, Path(logs), first=True)

    def report(self, lane, logs, first=False):  # a sign of life
        rows = ([c.INIT] * first + [c.limit("allowed"), c.REPLY]) if lane == "claude" else c.CODEX[:1 + (not first)]
        with open(str(logs / "agent.out"), "a") as f:
            f.write("".join(json.dumps(x) + "\n" for x in rows))

    def finish(self, key, stopped=False):
        w, _, job, adir, logs = self.open.pop(key)
        lines, code = ([], 143) if stopped else self.script(job, key[1], adir)
        with open(str(logs / "agent.out"), "a") as f:
            f.write("".join(json.dumps(x) + "\n" for x in lines))
        for name in ("AGENT_END.json", "EXIT.json"):
            (logs / name).write_text(json.dumps({"code": code, "t": self.m.LIB.utc_now(), "stopped": stopped}))
        os.close(w)

    def tick(self):
        for key in [k for k, x in self.open.items() if x[1] <= self.clock[0]]:
            self.finish(key)
        for _, _, job, _, logs in self.open.values() if self.clock[0] % 600 < 2 else []:
            self.report(job.lane, logs)


def words(card):  # what a made-up agent writes for a file with these columns, or for a text
    return "x\n" if card is None else "\t".join(card) + "\n" + "\t".join("x" for _ in card) + "\n"


def record(name, start, lasts, act=None, plan=(), end="END"):
    """One run: lasts(task, session) says how long a session goes on, act(run, job, n, adir) what it does in place of its
    work (or None), and plan holds what a person does: (seconds after the start, function)."""
    clock, plan = [start], list(plan)
    text = (PACK / "examples" / name / "TASKS.md").read_text()

    def script(job, n, adir):
        good = [c.REPLY, c.GOOD] if job.lane == "claude" else c.CODEX[1:]
        got = act and act(box["run"], job, n, adir)
        if got:
            return got
        rows = [x.split("\t") for x in (adir / "in" / "CARDS.tsv").read_text().splitlines()[1:]] if not job.id.startswith(
            "T") else []
        if job.id.startswith("CHECK"):
            (adir / "out" / "check.tsv").write_text("card\tid\tverdict\tpoints\n" + "".join(
                "%s\t%s\tGO\t\n" % (r[0], r[1]) for r in rows))
        elif job.id.startswith("PICK"):
            step = {"T1": "opus high", "T3": "opus high", "T4": "opus xhigh", "T5": "sonnet high"}
            (adir / "out" / "picks.tsv").write_text("card\tid\tstep\tsure\treason\n" + "".join(
                "%s\t%s\t%s\tyes\tenough for this card\n" % (r[0], r[1], step.get(r[0], r[2])) for r in rows))
        else:
            for file, columns, _ in box["run"].tasks[job.id]["makes"]:
                (adir / "out" / file).write_text(words(columns))
        (adir / "out" / "STATE.md").write_text("done\n")
        return good, 0

    w = c.World("use: claude\n\n## T1 x\nwho: claude\nmakes: R.md\n\nx\n\nMORE\n", script, checked=False, picker=True)
    m, box, quiet = w.m, {}, lambda: contextlib.redirect_stdout(io.StringIO())
    s = json.loads((PACK / "SETTINGS.json").read_text())
    w.s["walls"]["lanes"] = {"claude": s["walls"]["lanes"]["claude"], "codex": w.s["walls"]["lanes"]["codex-m"]}
    w.s.update(keep_awake=False, seconds=s["seconds"])
    rd = w.home / ("%s_%s" % (time.strftime("%Y%m%d", time.gmtime(start)), name))
    rd.mkdir()
    w.s["roots"] = [str(w.home / "input")]
    for path in ("ideas.md", "feedback/one.md"):
        (w.home / "input" / path).parent.mkdir(parents=True, exist_ok=True)
        (w.home / "input" / path).write_text("made-up\n")
    (rd / "public").mkdir()
    (rd / "public" / "apps.md").write_text("made-up\n")
    (rd / "TASKS.md").write_text(text)
    m.copy_open_file = lambda fd, dest: (Path(dest).parent.mkdir(parents=True, exist_ok=True), Path(dest).write_bytes(
        b"".join(iter(lambda: os.read(fd, 1 << 20), b""))), "clone")[2]
    m.time = types.SimpleNamespace(time=lambda: clock[0], sleep=lambda x: None, strftime=time.strftime)
    m.LIB.utc_now = lambda: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock[0]))
    W = Agents(m, script, lasts, clock)
    m.WALLS = lambda *a: W

    def begin():
        run = box["run"] = w.run = m.Run(w.s, rd, m.closed_rules((PACK / "CLOSED.txt").read_text()))
        run.launch, run.account_ok, run.d["filter_tls"] = (lambda: W.launch), (lambda lane: True), {}
        run.stop = lambda key: W.finish(key, stopped=True)

        def wall(lane, mode):
            run.walls[(lane, mode)] = "ok"
            run.log("wall", "%s %s" % (lane, mode), "every act as expected (19 acts)")
        run.wall_start = wall

        def yes():
            run.d["yes"].append({"t": m.LIB.utc_now(), "what": "start"})
            run.log("start", "run", "your yes at the start")
            return True
        run.start_screen = yes
        with quiet():
            run.begin()

    def stop():
        box["run"].stop_all()
        W.running.clear()

    def change(new):
        (rd / "TASKS.md").write_text(new)
        for _ in (0, 1):
            box["run"].look(clock[0])
            clock[0] += 5

    def types_in(*line):
        with quiet():
            m.command(w.s, list(line), rd.name)
    hands = types.SimpleNamespace(stop=stop, begin=begin, change=change, types_in=types_in, text=text, clock=clock)
    begin()
    off = False
    for _ in range(200000):
        if plan and clock[0] - start >= plan[0][0]:
            off = plan.pop(0)[1](hands) == "off"
            continue
        if not off:
            W.tick()
            w.round(clock[0])
            if box["run"].finished():
                break
        clock[0] += 2
    with quiet():
        box["run"].summary()
        box["run"].rec.save()
    dest = PACK / "examples" / name
    there = str(rd)
    d = json.loads((rd / "RUN.json").read_text().replace(there, "~/arche/" + rd.name))
    for key in ("signin", "filter_tls", "meta", "sessions", "applied", "files"):
        d.pop(key, None)
    for t in d["tasks"].values():
        for sess in t["sessions"]:
            sess.pop("before", None)
            if sess["how"].startswith("stopped"):  # the screen reads there when the agent ended
                logs = dest / t["id"] / "logs" / ("%02d" % sess["n"])
                logs.mkdir(parents=True, exist_ok=True)
                shutil.copy(str(rd / t["id"] / "logs" / logs.name / "AGENT_END.json"), str(logs / "AGENT_END.json"))
    (dest / "RUN.json").write_text(json.dumps(d, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    for file in ("LOG.tsv", "STATUS.md"):
        (dest / file).write_text((rd / file).read_text())
    made = {"offset": 0, "folder": "~/arche/" + rd.name,
            "made_by": "tests/make_example.py, with made-up agents and a clock that runs fast"}
    (dest / "EXAMPLE.json").write_text(json.dumps(made, indent=1) + "\n")
    print(name, box["run"].tasks and {k: t["state"] for k, t in box["run"].tasks.items()}, "%d minutes" % ((clock[0] - start) / 60))
    w.clear()


def night():
    reset = 1796956500  # 02:35, when the made-up limit of Claude ends; the runner adds five minutes
    long = {"CHECK1": [3], "CHECK2": [2], "PICK1": [2], "T1": [86], "T4": [184, 112], "T6": [88], "T2": [46], "T5": [98, 41],
            "T7": [97], "T3": [57], "T8": [88], "T9": [31, 6]}

    def act(run, job, n, adir):
        if job.id in ("T4", "T5") and n == 1:
            (adir / "out" / "STATE.md").write_text("working\nhalf of it stands in the file\n")
            return [c.limit("rejected", "five_hour", reset)], 1
        if job.id == "T9" and n == 1:  # "done", but a column is missing
            (adir / "out" / "verdict.tsv").write_text("point\tright\nx\tyes\n")
            (adir / "out" / "STATE.md").write_text("done\n")
            return c.CODEX[1:], 0
    record("night", 1796940000, lambda tid, n: long[tid][min(n, len(long[tid])) - 1] * MINUTE, act)


def practice():
    long = {"CHECK1": [48], "PICK1": [36], "T1": [170, 142], "T2": [170, 118], "T3": [118], "T4": [20, 24], "T5": [14, 17],
            "CHECK2": [16], "T6": [41]}

    def act(run, job, n, adir):
        state = adir / "out" / "STATE.md"
        if job.id == "T5" and n == 1:
            state.write_text("blocked: which color do you like most?\n")
            return [c.REPLY, c.GOOD], 0
        if job.id == "T4" and n == 1:
            (adir / "out" / "colors.tsv").write_text("id\tcolor\nC1\tred\n")
            state.write_text("done\n")
            return c.CODEX[1:], 0
    join = "## T6 A greeting\nwho: claude\nweb: yes\nmodel: sonnet high\nmakes: GREETING.md\n\nWrite one greeting for the end of the " \
           "practice run in five languages. Look up\nthe ones that you are not sure of.\n\nMORE\n"
    record("practice", 1796983200, lambda tid, n: long[tid][min(n, len(long[tid])) - 1], act, [
        (150, lambda h: (h.stop(), "off")[1]), (176, lambda h: h.begin()),
        (335, lambda h: h.change(h.text.replace("MORE\n", join))), (468, lambda h: h.types_in("yes", "T6")),
        (506, lambda h: h.types_in("again", "T5", "blue")),
        (560, lambda h: h.change(h.text.replace("MORE\n", join).replace("\nMORE\n", "\nEND\n")))])


if __name__ == "__main__":
    os.environ["TZ"] = "UTC"
    time.tzset()
    night()
    practice()
