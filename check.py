#!/usr/bin/env python3
"""check.py: looks at a task file before you start it. It starts nothing and writes nothing.

  arche-run check <run>

It uses the runner's own functions, so it says what the runner would say.
"""
import importlib.util, os, sys, types
from pathlib import Path

HERE = Path(__file__).resolve().parent


def program():
    spec = importlib.util.spec_from_file_location("arche_run", str(HERE / "arche_run.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def look_at(m, s, rd, line, rules):  # one reads: line: (files, bytes), or m.Refused with the reason
    got = [0, 0]

    def take(shown, fd):
        got[0], got[1] = got[0] + 1, got[1] + os.fstat(fd).st_size
        os.close(fd)
    if line.startswith("public/"):
        root, path = str(rd), str(rd / line)
    else:
        path = os.path.join(s["roots"][0], os.path.expanduser(line))
        root = next((r for r in s["roots"] if path.startswith(r + "/")), None)
        if root is None:
            raise m.Refused("%s is not under one of the roots of the settings" % line)
    m.walk_source(root, os.path.relpath(path, root), rules, take)
    return got


def main(home, name):
    m, home = program(), Path(home)
    s = m.load_settings(str(home / "SETTINGS.json"))
    m.LIB = m.load_lib(s)
    rd, lanes = m.find_run(s, name), s["walls"]["lanes"]
    rules = m.closed_rules(m.text_of(home / "CLOSED.txt"))
    kinds = {p.stem for p in (home / "KINDS").glob("*.md")}
    v, errors = m.Run.parse(types.SimpleNamespace(s=s, lanes=lanes, kind_names=lambda: kinds), m.text_of(rd / "TASKS.md"))
    if errors:
        print("NOT right yet: %s\n  %s" % (rd / "TASKS.md", "\n  ".join(errors)))
        return 1
    rows = [r.split("\t") for r in m.text_of(home / "KINDS" / "CHECKED.tsv").splitlines()[1:]]
    seen, wrong, notes = {r[1] for r in rows if len(r) > 2}, [], []
    codex = [x for x in v["use"] if lanes[x].get("codex_home")]
    for tid in v["order"]:
        t, files, size = v["tasks"][tid], 0, 0
        for line in [r for r in t["reads"] if not m.TASK_ID.match(r)]:
            try:
                n, b = look_at(m, s, rd, line, rules)
                files, size = files + n, size + b
            except m.Refused as e:
                wrong.append("%s: %s" % (tid, e))
        if not t["makes"]:
            wrong.append("%s makes nothing: name at least one file with makes:" % tid)
        if t["who"] != "codex" and t["who"] not in v["use"]:
            notes.append("%s names %s, which the use: line does not name: it will wait for arche-run yes %s" % (
                tid, t["who"], tid))
        steps = m.steps_of(s["models"]["codex" if t["who"] == "codex" else lanes[t["who"]]["agent"]], t["model"])
        text = m.text_of(home / "KINDS" / (t["kind"] + ".md")) if t["kind"] else t["text"]
        reads = [r for r in t["reads"] if m.TASK_ID.match(r)] + ["%d file(s), %.1f KB" % (files, size / 1024)] * (files > 0)
        print("  %-4s %-7s %-23s reads %s%s" % (tid, t["who"], " ~ ".join(dict.fromkeys([steps[0], steps[-1]])),
              ", ".join(reads) or "nothing", "" if m.card_id(text, t["web"]) in seen else " (new card)"))
    checks = [r for t in v["tasks"].values() if t["who"] not in ("claude",) for r in t["reads"]]
    unread = [tid for tid in v["order"] if v["tasks"][tid]["who"] == "claude" and tid not in checks]
    if unread and codex:
        notes.append("no Codex task reads the results of %s" % ", ".join(unread))
    if not codex:
        notes.append("the use: line names no Codex account: new cards start without a check")
    print("\n".join(["NOT right yet:"] + ["  " + w for w in wrong]) if wrong else
          "Right: %d tasks on %s. The last line is %s." % (len(v["order"]), " and ".join(v["use"]), v["last"]))
    for n in notes:
        print("Note: " + n + ".")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[2], sys.argv[3]) if sys.argv[1:2] == ["--home"] and len(sys.argv) == 4 else print(__doc__))
