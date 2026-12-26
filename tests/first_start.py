#!/usr/bin/env python3
"""first_start.py: the real Claude Code and the real Codex behind the walls of this Mac, without any account.

Both get a sign-in that is made up, so their services refuse it. Up to that word all is as in a real run: the settings
as they come, every act of the wall test, both programs as they are installed, and the network. It works in a home of
its own inside yours and takes it away again. No account and no limit is used.

Run it on a Mac that has both programs:  python3 -I -B tests/first_start.py      (about two minutes)
"""
import base64
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent
SERVICE = {"claude": {"api.anthropic.com"}, "codex": {"chatgpt.com", "auth.openai.com", "api.openai.com"}}
TASKS = """# Run: %s
use: %s

## T1 A greeting
who: %s
makes: HELLO.md

Write one sentence of greeting into HELLO.md.

END
"""


def made_up_token(**said):
    """A token in the right form, signed by nobody."""
    def part(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return ".".join((part({"alg": "RS256", "typ": "JWT"}), part(said), part("made up")))


def new_home():
    home = Path(tempfile.mkdtemp(prefix=".arche-first-", dir=os.path.realpath(os.path.expanduser("~"))))
    (home / ".arche").mkdir()
    (home / ".codex").mkdir()
    runs = home / "arche"
    for name in ("SETTINGS.json", "CLOSED.txt", "KINDS/CHECKED.tsv", "input/"):
        place = runs / name
        (place if name.endswith("/") else place.parent).mkdir(parents=True, exist_ok=True)
        if not name.endswith("/"):
            place.write_bytes((PKG / name).read_bytes())
    settings = json.loads((runs / "SETTINGS.json").read_text())
    settings["notify"] = False  # the one difference: no messages on this Mac's screen
    (runs / "SETTINGS.json").write_text(json.dumps(settings, indent=1))
    t = int(time.time())
    who = {"chatgpt_plan_type": "plus", "chatgpt_account_id": "made-up", "chatgpt_user_id": "made-up"}
    token = made_up_token(email="nobody@example.com", iat=t, exp=t + 864000, **{"https://api.openai.com/auth": who})
    for path, text in ((home / ".arche" / "claude_token", "sk-ant-oat01-" + "made-up_" * 12 + "\n"),
                       (home / ".codex" / "auth.json", json.dumps({
                           "auth_mode": "chatgpt", "OPENAI_API_KEY": None, "last_refresh":
                           time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)), "tokens": {
                               "id_token": token, "access_token": token, "refresh_token": "made-up",
                               "account_id": "made-up"}}))):
        path.write_text(text)
        os.chmod(str(path), 0o600)
    return home


def lines(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def first_start(home, agent, wrong):
    print("\n== %s: %s" % (agent, subprocess.run([agent, "--version"], capture_output=True, text=True).stdout.strip()))
    env = dict(os.environ, HOME=str(home))
    argv = ["/usr/bin/python3", "-I", "-B", str(PKG / "arche_run.py")]
    if agent == "codex":
        subprocess.run(argv + ["yes", "codex"], env=env, check=True, capture_output=True, timeout=60)
    rd = home / "arche" / ("%s_first-%s" % (time.strftime("%Y%m%d"), agent))
    rd.mkdir()
    (rd / "TASKS.md").write_text(TASKS % ("first-" + agent, agent, agent))
    p = subprocess.Popen(argv + ["first-" + agent], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True)
    p.stdin.write("yes\n")
    p.stdin.flush()
    rec, t0 = {}, time.monotonic()
    while not rec.get("holds") and p.poll() is None and time.monotonic() - t0 < 300:
        time.sleep(1)
        try:
            rec = json.loads((rd / "RUN.json").read_text())
        except (OSError, ValueError):
            pass
    if p.poll() is None:
        p.send_signal(signal.SIGINT)
    try:
        print(p.communicate(timeout=120)[0].strip())
    except subprocess.TimeoutExpired:
        wrong.append("%s: the runner, or something that it started, goes on after Ctrl-C" % agent)
        print(subprocess.run(["/bin/ps", "-axo", "pid,ppid,stat,etime,command"], capture_output=True, text=True).stdout)
        p.kill()
    log = [x.split("\t") for x in lines(rd / "LOG.tsv")[1:]]
    print("\n".join("   " + "  ".join(x) for x in log))
    walls = [x[3] for x in log if x[1] == "wall"]
    if not walls or any(not w.startswith("every act as expected") for w in walls):
        wrong.append("%s: the wall test" % agent)
    sessions = [s for t in rec.get("tasks", {}).values() for s in t["sessions"]]
    if not sessions:
        wrong.append("%s: no session started" % agent)
    for s in sessions:
        net = [json.loads(x) for x in lines(Path(s["logs"]) / "NET.jsonl")]
        for host in sorted({str(r.get("host")) for r in net}):
            rows = [r for r in net if str(r.get("host")) == host]
            print("   %s: %s" % (host, "reached" if all(r.get("allowed") is True for r in rows) else "refused"))
        for name in ("agent.out", "agent.err"):
            for x in lines(Path(s["logs"]) / name)[-4:]:
                print("   %s: %s" % (name, x[:400]))
        reached = {r.get("host") for r in net if r.get("allowed") is True}
        if not reached or not reached <= SERVICE[agent]:
            wrong.append("%s: it reached %s" % (agent, ", ".join(sorted(map(str, reached))) or "nothing"))
        if not str(s.get("how")).startswith("owner:"):
            wrong.append("%s: the end of the session was read as %s" % (agent, s.get("how")))
    if rec.get("holds", {}).get(agent, {}).get("kind") != "owner":
        wrong.append("%s: the account does not wait for its owner" % agent)


def main():
    sys.stdout.reconfigure(line_buffering=True)
    missing = [a for a in SERVICE if not shutil.which(a)]
    if sys.platform != "darwin" or missing:
        sys.exit("this needs a Mac with claude and codex")
    home, wrong = new_home(), []
    try:
        for agent in SERVICE:
            first_start(home, agent, wrong)
    finally:
        subprocess.run(["/bin/chmod", "-R", "u+w", str(home)])
        shutil.rmtree(str(home), ignore_errors=True)
    print("\n" + ("WRONG:\n  " + "\n  ".join(wrong) if wrong else
                  "Both programs start behind the walls and reach only their own service. It refuses the made-up "
                  "sign-in, and the account waits for its owner."))
    sys.exit(bool(wrong))


if __name__ == "__main__":
    main()
