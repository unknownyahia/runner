#!/usr/bin/env python3
"""test_setup.py: setup.sh, typed through as on a new Mac.

It works in a home of its own, in a temporary folder. The programs claude and codex are stand-ins there: the one shows a
made-up sign-in line, the other has a made-up account. No account is used, and nothing outside that home is written.

Run it:  python3 -I -B tests/test_setup.py      (some seconds; where there is no Mac, uname is a stand-in too)
"""
import base64
import json
import os
import pty
import select
import shutil
import signal
import tempfile
import time
import unittest
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent
LINE = "sk-ant-oat01-" + "Made_up-" * 11 + "AA"
SECRETS = {"email": "someone@example.com", "number": "acct-made-up"}
BEGIN, PASTE = ("Press Enter to begin.", "\n"), "Never paste it into a chat."
YES = ("May the runner use it?", "yes\n")
CUT = (PASTE, LINE[:60] + " \n " + LINE[60:] + "\n\n")  # a window that is not wide cuts the long line in two


class Home:
    """A new home with stand-ins for the programs that a Mac needs for the runner."""

    def __init__(self, programs=("claude", "codex"), shell="/bin/zsh"):
        self.path = Path(os.path.realpath(tempfile.mkdtemp(prefix="arche-setup-")))
        self.shell = shell
        self.rc = self.path / (".bash_profile" if shell.endswith("bash") else ".zshrc")
        self.rc.write_text("# mine\n")
        bin_ = self.path / "bin"
        bin_.mkdir()
        words = {"claude": 'if [ "$1" = setup-token ]; then echo "Your sign-in line:"; echo "%s"; '
                           'else echo "2.1.350 (Claude Code)"; fi' % LINE,
                 "codex": 'echo "codex-cli 0.171.0"',
                 "uname": 'echo Darwin'}
        for name in tuple(programs) + (() if os.uname().sysname == "Darwin" else ("uname",)):
            (bin_ / name).write_text("#!/bin/sh\n%s\n" % words[name])
            os.chmod(str(bin_ / name), 0o755)
        said = {"email": SECRETS["email"], "https://api.openai.com/auth": {"chatgpt_plan_type": "plus"}}
        part = base64.urlsafe_b64encode(json.dumps(said).encode()).decode().rstrip("=")
        (self.path / ".codex").mkdir()
        auth = self.path / ".codex" / "auth.json"
        auth.write_text(json.dumps({"tokens": {"id_token": "a.%s.c" % part, "account_id": SECRETS["number"]}}))
        os.chmod(str(auth), 0o600)
        self.env = {"HOME": str(self.path), "PATH": "%s:/usr/bin:/bin:/usr/sbin:/sbin" % bin_, "SHELL": shell,
                    "TERM": "xterm", "USER": "someone", "LANG": "en_US.UTF-8"}

    def talk(self, *argv, answers=(), timeout=60):
        """Runs a command in a window of its own, and gives each answer when its question is there."""
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(str(self.path))
            os.execvpe(argv[0], list(argv), self.env)
        out, seen, answers, t0 = b"", 0, list(answers), time.monotonic()
        while True:
            if time.monotonic() - t0 > timeout:
                os.kill(pid, signal.SIGKILL)
                break
            if select.select([fd], [], [], 0.1)[0]:
                try:
                    part = os.read(fd, 65536)
                except OSError:  # the window is closed
                    part = b""
                if not part:
                    break
                out += part
            if answers and answers[0][0].encode() in out[seen:]:
                seen = len(out)
                time.sleep(0.3)  # a person is not faster either: the script turns the echo off after its words
                os.write(fd, answers.pop(0)[1].encode())
        code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
        os.close(fd)
        return code, " ".join(out.decode("utf-8", "replace").split())

    def setup(self, *answers):
        return self.talk("bash", str(PKG / "setup.sh"), answers=answers)

    def files(self):
        return {str(p.relative_to(self.path)): (p.stat().st_mode & 0o777, p.read_bytes() if p.is_file() else None)
                for p in sorted(self.path.rglob("*")) if not p.name.startswith(".zcompdump")}


class T(unittest.TestCase):
    def home(self, **k):
        h = Home(**k)
        self.addCleanup(shutil.rmtree, str(h.path), True)
        return h

    def test_1_a_new_mac_and_once_more(self):
        shells = [s for s in ("/bin/zsh", "/bin/bash") if os.path.exists(s)]
        for shell in shells:
            with self.subTest(shell=shell):
                h = self.home(shell=shell)
                code, out = h.setup(BEGIN, CUT, YES)
                self.assertEqual(code, 0, out)
                self.assertIn("The setup is complete. Open a NEW Terminal window and type: arche-run practice", out)
                self.assertIn("Codex is signed in as someone@example.com (plus).", out)
                for part in (LINE[:60], LINE[60:]):  # each once, by the stand-in itself
                    self.assertEqual(out.count(part), 1, "the pasted line is shown")
                f, runs = h.files(), "arche/%s_practice/TASKS.md" % time.strftime("%Y%m%d")
                self.assertEqual({x.split("/")[0] for x in f}, {"arche", ".arche", h.rc.name, ".codex", "bin"})
                for place, origin in (("arche/SETTINGS.json", "SETTINGS.json"), ("arche/CLOSED.txt", "CLOSED.txt"),
                                      ("arche/KINDS/CHECKED.tsv", "KINDS/CHECKED.tsv"),
                                      ("arche/input/README.md", "examples/INPUT.md"),
                                      (runs, "examples/practice/TASKS.md")):
                    self.assertEqual(f[place][1], (PKG / origin).read_bytes(), place)
                self.assertEqual(f[".arche/claude_token"], (0o600, (LINE + "\n").encode()))
                self.assertEqual(f[".arche"][0], 0o700)
                accounts = f["arche/ACCOUNTS.json"][1].decode()
                self.assertIn('"codex"', accounts)
                for secret in SECRETS.values():
                    self.assertNotIn(secret, accounts)
                rc = h.rc.read_text()
                self.assertTrue(rc.startswith("# mine\n"))
                self.assertEqual(rc.count("alias arche-run="), 1)

                # a new window knows the command, and the practice run can be used as it is
                code, out = h.talk(shell, "-l", "-i", "-c", "arche-run check practice")
                self.assertEqual(code, 0, out)
                self.assertIn("5 tasks", out)

                # once more: what is there stays, also what you changed
                with open(str(h.path / "arche" / "SETTINGS.json"), "a") as mine:
                    mine.write("\n")
                before = h.files()
                code, out = h.setup(("Type keep to keep it", "keep\n"))
                self.assertEqual(code, 0, out)
                self.assertIn("You confirmed it already.", out)
                self.assertEqual(h.files(), before)

    def test_2_a_wrong_line_is_not_saved(self):
        for pasted, says in (("hello", "does not begin with sk-ant-oat"),
                             ("sk-ant-oat01-short", "the pasted line is too short: 18 signs"),
                             (LINE + "$x", "holds signs that a sign-in line does not have")):
            with self.subTest(pasted=says):
                h = self.home()
                code, out = h.setup(BEGIN, (PASTE, pasted + "\n\n"))
                self.assertEqual(code, 1, out)
                self.assertIn(says, out)
                self.assertIn("Nothing was saved.", out)
                self.assertFalse((h.path / ".arche").exists())

    def test_3_without_your_yes_the_codex_account_stays_out(self):
        h = self.home()
        code, out = h.setup(BEGIN, CUT, (YES[0], "no\n"))
        self.assertEqual(code, 0, out)
        self.assertIn("It stays out until you confirm it: arche-run yes codex", out)
        self.assertFalse((h.path / "arche" / "ACCOUNTS.json").exists())

    def test_4_a_missing_program_is_named_and_nothing_is_written(self):
        h = self.home(programs=("claude",))
        before = h.files()
        code, out = h.setup()
        self.assertEqual(code, 1, out)
        self.assertIn("the program 'codex' is missing", out)
        self.assertEqual(h.files(), before)
        heading = out.split("see README.md, '")[1].split("'")[0]
        self.assertIn("\n## %s\n" % heading, (PKG / "README.md").read_text(encoding="utf-8"))

    def test_5_the_command_of_another_program_stays(self):
        h = self.home()
        h.rc.write_text("# mine\n# alias arche-run=an-old-one\nalias arche-run='python3 /another/program.py'\n")
        before = h.files()
        code, out = h.setup()
        self.assertEqual(code, 1, out)
        self.assertIn("the command arche-run is taken: line 3 of ", out)
        self.assertEqual(h.files(), before)
        h.rc.write_text("# mine\n# alias arche-run=an-old-one\n")  # a remark does not count
        self.assertEqual(h.setup(BEGIN, CUT, YES)[0], 0)


if __name__ == "__main__":
    unittest.main()
