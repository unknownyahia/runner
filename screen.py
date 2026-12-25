#!/usr/bin/env python3
"""screen.py: a run as a dial in your browser. It only shows: it starts nothing, changes nothing and sends nothing away.

  arche-run screen [run]                  the run that started last, or the one that you name
  python3 screen.py --example night       a recorded example, without any account; the other one is: practice

It serves one page and the state of the run on this machine alone (127.0.0.1), until you press Ctrl-C. The state comes
from three files that the runner writes anyway: RUN.json, LOG.tsv and STATUS.md. The page is screen/page.html.
"""
import calendar, contextlib, http.server, json, os, re, shutil, subprocess, sys, time, webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORT = 4747
OWN = {"CHECK": "Check", "PICK": "Pick"}  # the runner's own two kinds of tasks, as the dial names them
TYPES = {".html": "text/html; charset=utf-8", ".woff2": "font/woff2", ".svg": "image/svg+xml"}
POLICY = "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; font-src 'self'; " \
         "connect-src 'self'; img-src 'self' data:"


# ------------------------------------------------------------------ the three files
def read(path):
    with contextlib.suppress(OSError):
        return Path(path).read_text(encoding="utf-8", errors="replace")
    return ""


def read_json(path):
    with contextlib.suppress(ValueError):
        obj = json.loads(read(path) or "{}")
        return obj if isinstance(obj, dict) else {}
    return {}


def utc(text):  # "2026-12-24T19:00:00Z" as seconds, or None
    with contextlib.suppress(ValueError, TypeError):
        return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))
    return None


def log_rows(rd):  # LOG.tsv as [seconds, kind, who, words]
    rows = [x.split("\t", 3) for x in read(rd / "LOG.tsv").splitlines()[1:]]
    return [[utc(r[0]), *r[1:]] for r in rows if len(r) == 4 and utc(r[0])]


def runner_works(home, rd):  # RUN.lock names the runner's process and its run; is that process still there?
    pid, _, name = read(home / "RUN.lock").strip().partition(" ")
    if not pid.isdigit() or name != rd.name:
        return False
    got = subprocess.run(["ps", "-ww", "-o", "command=", "-p", pid], capture_output=True, text=True).stdout
    return "arche_run.py" in got


# ------------------------------------------------------------------ what the page needs to know
def lane_name(lane):  # "codex-b" as "Codex B"
    return " ".join(w[:1].upper() + w[1:] for w in lane.split("-"))


def until_of(words, at):  # "until Fri 25 Dec 02:40: ..." as seconds; the year is the one of the row, or the next
    m = re.match(r"until \w+ (\d+ \w+ \d+:\d+): ", words)
    for year in (time.localtime(at).tm_year, time.localtime(at).tm_year + 1) if m else ():
        with contextlib.suppress(ValueError):
            t = time.mktime(time.strptime("%s %d" % (m.group(1), year), "%d %b %H:%M %Y"))
            if t > at - 3600:
                return t
    return None


def session_of(s, rd):  # one session as an arc: its start, its end, its account
    end, cut = s.get("end"), bool(s.get("cut")) or str(s.get("how", "")).startswith("stopped")
    if cut or end is None:  # the runner was stopped meanwhile: the shim's own note says when the agent ended
        logs = rd.joinpath(*Path(s["logs"]).parts[-3:])
        noted = [utc(read_json(logs / name).get("t")) for name in ("AGENT_END.json", "EXIT.json")]
        end = min([x for x in noted + [end] if x], default=None)
        end = max(end, s["started"]) if end else None
    return {"a": s["started"], "b": end, "lane": s["lane"], "cut": cut}


def spans(log, who, opens, closes):  # the stretches of time between a row of one kind and a row of another
    out = []
    for at, kind, name, words in log:
        if name != who:
            continue
        if kind in opens and not (out and out[-1]["b"] is None):
            out.append({"a": at, "b": None, "words": words})
        elif kind in closes and out and out[-1]["b"] is None:
            out[-1]["b"] = at
    return out


def is_codex(t):
    return str(t.get("account") or t["who"]).startswith("codex")


def task_of(tid, t, log, start, rd):
    when = {kind: next((r[0] for r in log if r[1:3] == [kind, tid]), None) for kind in ("joined", "done")}
    asides = spans(log, tid, ("aside",), ("again", "done"))
    for x in asides:  # "set aside: which color? To go on: arche-run again T7 ..." as the question alone
        x["words"] = reason(x["words"])
        x["asks"] = x["words"].endswith("?")
    yes = spans(log, tid, ("waits",), ("yes", "session", "done"))
    for x in yes:
        x["words"] = x["words"].partition(": ")[2] or x["words"]
    return {"id": tid, "title": t.get("title", ""), "own": OWN.get(re.sub(r"\d+$", "", tid), ""), "web": t["web"],
            "agent": "codex" if is_codex(t) else "claude", "who": lane_name(t.get("account") or t["who"]),
            "step": t.get("step") or t.get("model") or "", "reads": [r for r in t["reads"] if re.match(r"T\d+$", r)],
            "makes": [m[0] for m in t["makes"]], "joined": when["joined"] or start, "done": when["done"],
            "sessions": [session_of(s, rd) for s in t["sessions"]], "asides": asides, "yes": yes}


def reason(words):
    return words.partition("set aside: ")[2].partition(" To go on: ")[0].rstrip(".")


def sentence(kind, who, words, tasks):  # a row of LOG.tsv in plain words, or None: not every row is news
    own, name = OWN.get(re.sub(r"\d+$", "", who)), lane_name(who.split("/")[0])
    if kind == "session" and not own:
        n, on = re.match(r"session (\d+) on ([\w-]+),", words).groups()
        return "%s starts on %s." % (who, lane_name(on)) if n == "1" else "%s goes on, session %s." % (who, n)
    if kind == "held":
        why = words.partition(": ")[2] if words.startswith("until") else words
        return "%s reached its limit. Its tasks wait, their work is saved." % name if "usage limit" in why else \
            "%s waits: %s" % (name, why)
    if kind == "aside":
        why = reason(words)
        return "The run goes on without %s." % who if own else "%s asks: %s" % (who, why) if why.endswith("?") else \
            "%s is set aside: %s." % (who, why)
    if kind == "yes":
        return "You let %s in." % who if who in tasks else "Your yes for %s counts." % name
    if kind == "end":
        return "Everything is done. The runner ends by itself." if ", 0 set aside" in words else words
    if own and kind in ("session", "done"):
        return None
    return {"start": "You said yes.", "check": "Codex reads the new cards first.", "done": "%s is done." % who,
            "pick": "An AI picks a model for each task." if own else None,
            "notes": "Codex has a note for %s." % who.split("/")[-1],
            "back": "%s said done too early: %s." % (who, words.rstrip(".")), "again": "Your answer reaches %s." % who,
            "waits": "%s waits for your yes." % who, "joined": "%s joins the run." % who,
            "free": "%s goes on where it was." % name, "disk": words,
            "refused": "The new task file has a mistake. The last good one stays.",
            "idle": "Nothing left to do. The runner waits for more tasks."}.get(kind)


def holds_of(log):  # each time that an account waited: since when, until when, why
    out = []
    for key in dict.fromkeys(r[2] for r in log if r[1] == "held"):
        for x in spans(log, key, ("held",), ("free",)):
            timed = x["words"].startswith("until ") and not x["words"].startswith("until your yes")
            out.append(dict(x, lane=key.split("/")[0], limit="usage limit" in x["words"],
                            until=until_of(x["words"], x["a"]) if timed else None,
                            words=re.sub(r"^until (your yes|\w+ \d+ \w+ \d+:\d+): ", "", x["words"])))
    return out


def pauses_of(log, arcs, last):  # the runner was stopped: from the end of the sessions that it cut to its next row
    out = []
    for s in sorted((s for s in arcs if s["cut"] and s["b"]), key=lambda s: s["b"]):
        after = next((r[0] for r in log if r[0] > s["b"] + 1), last)
        if after > s["b"] and not (out and s["b"] < out[-1][1]):
            out.append([s["b"], after])
    return out


def state(home, rd, lanes, example=None):  # all that the page shows, at any moment of the run
    d, log, now = read_json(rd / "RUN.json"), log_rows(rd), time.time()
    title = rd.name.partition("_")[2] if re.match(r"\d{8}_", rd.name) else rd.name
    if not d.get("order"):
        return {"name": title, "ready": False}
    works = not example and runner_works(home, rd)
    start = next((r[0] for r in log if r[1] == "start"), None)
    first = start or (log[0][0] if log else now)
    tasks = [task_of(x, d["tasks"][x], log, first, rd) for x in d.get("checks", []) + d["order"] if x in d["tasks"]]
    arcs = [s for t in tasks for s in t["sessions"]]
    ended = next((r[0] for r in reversed(log) if r[1] == "end"), None)
    if ended and any(s["a"] > ended for s in arcs):  # the run went on after that end
        ended = None
    last = max([r[0] for r in log] + [s["b"] or s["a"] for s in arcs] + [first])
    pauses = pauses_of(log, arcs, last)
    if not works:  # it stands still, or it is at its end
        for s in arcs:
            s["b"] = s["b"] or last
    named = dict.fromkeys(d["use"] + [s["lane"] for s in arcs])
    news = [[r[0], sentence(*r[1:], d["tasks"])] for r in log]
    out = {"name": title, "folder": str(rd).replace(str(Path.home()), "~", 1), "ready": True, "example": bool(example),
           "works": works, "started": start is not None, "t0": first, "ended": ended, "last": last, "now": now,
           "offset": time.localtime(first).tm_gmtoff, "tasks": tasks, "holds": holds_of(log), "pauses": pauses,
           "news": [x for x in news if x[1]], "walls": any(r[1] == "wall" for r in log), "power": None, "free": None,
           "lanes": [{"id": x, "name": lane_name(x), "agent": "codex" if x.startswith("codex") else "claude",
                      "places": lanes.get(x, {}).get("max_parallel", 1)} for x in named]}
    if example:
        out.update(offset=example["offset"], folder=example["folder"], power=True)
    else:
        out["free"] = round(shutil.disk_usage(str(rd)).free / 1e9)
        if sys.platform == "darwin":
            got = subprocess.run(["/usr/bin/pmset", "-g", "batt"], capture_output=True, text=True).stdout
            out["power"] = "Battery Power" not in got
    return out


# ------------------------------------------------------------------ the server
class Handler(http.server.BaseHTTPRequestHandler):
    look = None  # a function that gives the state

    def do_GET(self):
        host = self.headers.get("Host", "")
        path = self.path.split("?", 1)[0]
        if host.rpartition(":")[0] not in ("127.0.0.1", "localhost"):  # no other site may ask, whatever name it uses
            return self.answer(403, "text/plain", b"This page is for this machine alone.\n")
        if path == "/state.json":
            return self.answer(200, "application/json", json.dumps(self.look()).encode())
        name = "page.html" if path == "/" else path.lstrip("/")
        file = HERE / "screen" / name
        if not re.match(r"(fonts/)?[\w-]+\.(html|woff2|svg)$", name) or not file.is_file():
            return self.answer(404, "text/plain", b"There is no such page.\n")
        self.answer(200, TYPES[file.suffix], file.read_bytes())

    def answer(self, code, kind, body):
        self.send_response(code)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                     ("Content-Security-Policy", POLICY), ("X-Content-Type-Options", "nosniff")):
            self.send_header(k, v)
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body)

    def log_message(self, *args):  # the Terminal stays quiet
        pass


def find_run(home, name):
    name = name or read(home / "LAST_RUN.txt").strip()
    hits = [home / name] if name and (home / name / "RUN.json").is_file() else sorted(
        p for p in home.glob("*_" + (name or "?*")) if (p / "RUN.json").is_file())
    if not hits:
        raise SystemExit("There is no run%s in %s that has begun. An example: python3 screen.py --example night"
                         % (" named " + name if name else "", home))
    return hits[-1]


def main(argv):
    args, opts = list(argv), {}
    for flag in ("--home", "--example", "--port"):
        if flag in args[:-1]:
            opts[flag] = args.pop(args.index(flag) + 1)
            args.remove(flag)
    if "--example" in opts:
        rd = HERE / "examples" / opts["--example"]
        example = read_json(rd / "EXAMPLE.json")
        if not example:
            raise SystemExit("The examples are: night, practice.")
        lanes = read_json(HERE / "SETTINGS.json")["walls"]["lanes"]
        os.environ["TZ"] = "UTC%+d" % -(example["offset"] // 3600)  # its times are read where it was made
        time.tzset()
        Handler.look = staticmethod(lambda: state(rd.parent, rd, lanes, example))
    else:
        home = Path(os.path.realpath(os.path.expanduser(opts.get("--home", "~/arche"))))
        rd, lanes = find_run(home, args[0] if args else ""), read_json(home / "SETTINGS.json")["walls"]["lanes"]
        Handler.look = staticmethod(lambda: state(home, rd, lanes))
    want = int(opts.get("--port", PORT))
    for port in (want, 0):  # the usual door, or any free one
        with contextlib.suppress(OSError):
            server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
    url = "http://127.0.0.1:%d/" % server.server_port
    print("The screen of %s: %s\nIt only shows. Ctrl-C ends the screen, not the run." % (rd.name, url), flush=True)
    if "--quiet" not in args:
        webbrowser.open(url)
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
