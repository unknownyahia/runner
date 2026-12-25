# fake_agent.py: a made-up agent for the tests of arche_run.py. It is never a real model and uses no network.
# The check of new cards answers GO, or NOTES for a card with "fake-verdict: NOTES"; the picker takes the step that a card
# names ("fake-step: opus high"), else the highest. It runs from its text (python -c), because its own file lies in a
# folder that the sandbox closes.
# It reads its orders from CARD.md in its working folder, as a real agent reads its card. Lines that start with:
#   "fake: "        are done in every session;
#   "fake-first: "  only in the task's first session; "fake-later: " only in a later one (it counts in tmp/);
#   "fake-new: "    only without --resume;            "fake-resume: " only with --resume.
# Orders: init | note | check-resume | state <text> | write <file> <text> | link <name> <target> | result ok|error
#   | limit <window> <reset|none> | overage <json> | codex-limit | provider-error | children | sleep <s> | exit <code>
#   | line <raw text> | answer-check | chmod <name in out/> <octal mode>
#   | writer <name in out/> (a child that keeps the file open and adds a line every 0.2 s, for 60 s)
#   | stubborn (from then on SIGTERM, SIGINT and SIGHUP do not end it; only a kill does)
# In <text>, "\n" and "\t" stand for a new line and a tab. A Codex-like session is one whose command holds "exec" and
# "--json". A card that holds the runner's check card answers it ("answer-check" is then done by itself).
import json
import os
import signal
import subprocess
import sys
import time
import uuid

ARGS = sys.argv[1:]
CODEX = "exec" in ARGS and "--json" in ARGS
RESUME = ARGS[ARGS.index("--resume") + 1] if "--resume" in ARGS and ARGS.index("--resume") + 1 < len(ARGS) else ""
SESSION = RESUME or str(uuid.uuid4())
CONFIG = os.environ.get("CLAUDE_CONFIG_DIR", "")


def out(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def count_session():
    os.makedirs("tmp", exist_ok=True)
    path = os.path.join("tmp", "fake_count")
    n = int(open(path).read()) + 1 if os.path.exists(path) else 1
    with open(path, "w") as f:
        f.write(str(n))
    return n


def orders(card, n):
    heads = (("fake: ", True), ("fake-first: ", n == 1), ("fake-later: ", n > 1), ("fake-new: ", not RESUME),
             ("fake-resume: ", bool(RESUME)))
    keep = []
    for ln in card.splitlines():
        for head, ok in heads:
            if ln.startswith(head) and ok:
                keep.append(ln[len(head):].strip())
    return keep


def text(t):
    return t.replace("\\n", "\n").replace("\\t", "\t")


def answer_check():
    rows = open(os.path.join("in", "CARDS.tsv"), encoding="utf-8").read().splitlines()[1:]
    lines = ["card\tid\tverdict\tpoints"]
    for r in rows:
        name, sha = r.split("\t")[:2]
        body = open(os.path.join("in", "cards", name), encoding="utf-8").read()
        verdict = "NOTES" if "fake-verdict: NOTES" in body else "GO"
        lines.append("%s\t%s\t%s\t%s" % (name, sha, verdict, "a made-up point" if verdict == "NOTES" else ""))
    os.makedirs("out", exist_ok=True)
    with open(os.path.join("out", "check.tsv"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    with open(os.path.join("out", "STATE.md"), "w", encoding="utf-8") as f:
        f.write("done\n")


def answer_pick():
    rows = open(os.path.join("in", "CARDS.tsv"), encoding="utf-8").read().splitlines()[1:]
    lines = ["card\tid\tstep\tsure\treason"]
    for r in rows:
        name, sha, normal, steps = r.split("\t")
        body = open(os.path.join("in", "cards", name), encoding="utf-8").read()
        step = body.split("fake-step: ")[1].split("\n")[0] if "fake-step: " in body else steps.split(", ")[-1]
        lines.append("%s\t%s\t%s\tyes\ta made-up reason" % (name, sha, step))
    with open(os.path.join("out", "picks.tsv"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    with open(os.path.join("out", "STATE.md"), "w", encoding="utf-8") as f:
        f.write("done\n")


def do(order):
    word, _, rest = order.partition(" ")
    if word == "init":
        if CODEX:
            out({"type": "thread.started", "thread_id": SESSION})
        else:
            out({"type": "system", "subtype": "init", "session_id": SESSION, "model": "claude-opus-5-5"})
            out({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "rateLimitType": "five_hour",
                 "overageStatus": "rejected", "overageDisabledReason": "org_level_disabled", "isUsingOverage": False}})
    elif word == "note":
        os.makedirs(os.path.join(CONFIG, "projects"), exist_ok=True)
        with open(os.path.join(CONFIG, "projects", SESSION + ".jsonl"), "a") as f:
            f.write("{}\n")
    elif word == "check-resume":
        if not RESUME or not os.path.exists(os.path.join(CONFIG, "projects", SESSION + ".jsonl")):
            out({"type": "result", "subtype": "error", "is_error": True, "result": "no session to resume"})
            sys.exit(3)
    elif word == "state":
        os.makedirs("out", exist_ok=True)
        with open(os.path.join("out", "STATE.md"), "w", encoding="utf-8") as f:
            f.write(text(rest) + "\n")
    elif word == "write":
        name, _, body = rest.partition(" ")
        path = os.path.join("out", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text(body) + ("\n" if body else ""))
    elif word == "link":
        name, _, target = rest.partition(" ")
        os.symlink(target, os.path.join("out", name))
    elif word == "result":
        if CODEX:
            out({"type": "item.completed", "item": {"type": "agent_message", "text": "done"}})
            out({"type": "turn.completed"})
        else:
            out({"type": "assistant", "message": {"model": "claude-opus-5-5",
                                                  "content": [{"type": "text", "text": "ok"}]}})
            out({"type": "result", "subtype": "success", "is_error": rest != "ok", "result": rest})
    elif word == "limit":
        window, _, reset = rest.partition(" ")
        info = {"status": "rejected", "rateLimitType": window, "overageStatus": "rejected",
                "overageDisabledReason": "org_level_disabled", "isUsingOverage": False}
        if reset and reset != "none":
            info["resetsAt"] = int(time.time()) + int(reset[1:]) if reset.startswith("+") else int(reset)
        out({"type": "rate_limit_event", "rate_limit_info": info})
        out({"type": "result", "subtype": "error", "is_error": True, "api_error": "usage_limit_reached",
             "result": "limit"})
    elif word == "overage":
        out({"type": "rate_limit_event", "rate_limit_info": json.loads(rest)})
    elif word == "codex-limit":
        out({"type": "error", "message": "You've hit your usage limit. Try again later."})
        out({"type": "turn.failed", "error": {"message": "You've hit your usage limit."}})
    elif word == "provider-error":
        if CODEX:
            out({"type": "error", "message": "stream disconnected before completion"})
            out({"type": "turn.failed", "error": {"message": "stream disconnected before completion"}})
        else:
            out({"type": "result", "subtype": "error", "is_error": True, "api_error_status": 500,
                 "result": "API Error: 500"})
        sys.exit(1)
    elif word == "children":
        subprocess.Popen(["/bin/sleep", "300"])
        subprocess.Popen([sys.executable, "-I", "-c", "import os, time\nos.setsid()\ntime.sleep(300)\n"])
    elif word == "sleep":
        time.sleep(float(rest))
    elif word == "exit":
        sys.exit(int(rest))
    elif word == "line":
        sys.stdout.write(rest + "\n")
        sys.stdout.flush()
    elif word == "answer-check":
        answer_check()
    elif word == "chmod":
        name, _, mode = rest.partition(" ")
        os.chmod(os.path.join("out", name), int(mode, 8))
    elif word == "writer":
        code = "import time\nf = open(%r, 'a')\nfor i in range(300):\n    f.write('more\\n')\n    f.flush()\n" \
               "    time.sleep(0.2)\n" % os.path.join("out", rest)
        subprocess.Popen([sys.executable, "-I", "-c", code], start_new_session=True)
    elif word == "stubborn":
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)


def main():
    try:
        card = open("CARD.md", encoding="utf-8").read()
    except OSError:
        card = ""
    n = count_session()
    if "Answer GO or NOTES for each card" in card or "the choice of a model for each card" in card:
        do("init")
        (answer_check if "Answer GO or NOTES" in card else answer_pick)()
        do("result ok")
        return 0
    for o in orders(card, n):
        do(o)
    return 0


sys.exit(main())
