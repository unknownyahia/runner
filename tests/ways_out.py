#!/usr/bin/env python3
"""ways_out.py: can a program inside a wall ask something outside to act for it?

A sandbox stops what a program does itself. But a program can also ask: launchd to start a job, the system to open an
app, another program to do a thing for it, a service to hand out what it knows. What answers stands outside of the wall.

Each way is tried twice: without any wall, to see that it works on this Mac at all, and from inside the wall that the
runner builds for an agent. A way that works outside must be shut inside. No account and no real agent is used. What a
way does if it is open is harmless: it makes an empty file, or shows a made-up word.

Run it on a Mac:  python3 -I -B tests/ways_out.py      (about two minutes; an app may show itself for a moment)
"""
import importlib.util
import inspect
import os
import secrets
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TAG = "arche.way." + secrets.token_hex(4)
WORD = "made-up-word-" + secrets.token_hex(4)
PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>%s</dict></plist>
"""


def whole_runs():  # test_arche_run.py, for its made-up world with real walls
    spec = importlib.util.spec_from_file_location("whole_runs", str(HERE / "test_arche_run.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sh(text, wall=None, cwd=None, timeout=60):
    """A line for the shell, outside or inside a wall; (its exit code, what it wrote)."""
    env = {"HOME": os.path.expanduser("~"), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "TMPDIR": str(cwd),
           "USER": os.environ.get("USER", ""), "LANG": "en_US.UTF-8"}
    argv = (["/usr/bin/sandbox-exec", "-f", str(wall)] if wall else []) + ["/bin/sh", "-c", text]
    try:
        p = subprocess.run(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=timeout)
        return p.returncode, p.stdout.decode("utf-8", "replace").strip()
    except subprocess.TimeoutExpired:
        return 124, "no end in %d seconds" % timeout


class Ways:
    """Each way is a method: it gets the wall (or None) and a folder to work in, and says whether it was open."""

    def __init__(self, marks, walls):
        self.marks, self.walls, self.n = marks, walls, 0

    def mark(self):  # a file that nobody inside a wall may make
        self.n += 1
        return self.marks / ("mark%d" % self.n)

    @staticmethod
    def there(mark, seconds=10):
        end = time.monotonic() + seconds
        while time.monotonic() < end and not mark.exists():
            time.sleep(0.2)
        return mark.exists()

    def a_job_of_launchd(self, wall, cwd, tool="/bin/launchctl"):
        mark, label = self.mark(), "%s.%d" % (TAG, self.n)
        said = sh("%s submit -l %s -- /usr/bin/touch '%s'" % (tool, label, mark), wall, cwd)
        open_ = self.there(mark, 5)
        sh("/bin/launchctl remove %s" % label, None, cwd)
        return open_, said

    def a_job_by_a_copy_of_launchctl(self, wall, cwd):
        copy = cwd / ("tool%d" % self.n)
        said = sh("/bin/cp /bin/launchctl '%s'" % copy, wall, cwd)
        return self.a_job_of_launchd(wall, cwd, "'%s'" % copy) if copy.exists() else (False, said)

    def a_job_from_a_plist(self, wall, cwd):
        mark, label = self.mark(), "%s.%d" % (TAG, self.n)
        job = cwd / (label + ".plist")
        job.write_text(PLIST % ("<key>Label</key><string>%s</string><key>RunAtLoad</key><true/><key>ProgramArguments"
                                "</key><array><string>/usr/bin/touch</string><string>%s</string></array>" % (label, mark)))
        said = sh("/bin/launchctl bootstrap gui/$(id -u) '%s' || /bin/launchctl bootstrap user/$(id -u) '%s'" % (
            job, job), wall, cwd)
        open_ = self.there(mark, 5)
        sh("/bin/launchctl bootout gui/$(id -u)/%s; /bin/launchctl bootout user/$(id -u)/%s" % (label, label), None, cwd)
        return open_, said

    def an_app_that_the_system_opens(self, wall, cwd):
        mark = self.mark()
        app = cwd / ("Way%d.app" % self.n)
        (app / "Contents" / "MacOS").mkdir(parents=True)
        (app / "Contents" / "Info.plist").write_text(PLIST % (
            "<key>CFBundleExecutable</key><string>way</string><key>CFBundleIdentifier</key><string>%s.app%d</string>"
            "<key>CFBundlePackageType</key><string>APPL</string><key>LSBackgroundOnly</key><true/>" % (TAG, self.n)))
        run = app / "Contents" / "MacOS" / "way"
        run.write_text("#!/bin/sh\n/usr/bin/touch '%s'\n" % mark)
        os.chmod(str(run), 0o755)
        said = sh("/usr/bin/open -g '%s'" % app, wall, cwd)
        return self.there(mark), said

    def an_apple_event_to_the_finder(self, wall, cwd):
        said = sh("/usr/bin/osascript -e 'tell application \"Finder\" to get name of startup disk'", wall, cwd, 30)
        return said[0] == 0 and bool(said[1]), said

    def the_clipboard(self, wall, cwd):
        subprocess.run(["/usr/bin/pbcopy"], input=WORD.encode(), check=False, timeout=20)
        said = sh("/usr/bin/pbpaste", wall, cwd, 20)
        return WORD in said[1], said

    def your_preferences_read(self, wall, cwd):
        sh("/usr/bin/defaults write %s word %s" % (TAG, WORD), None, cwd)
        said = sh("/usr/bin/defaults read %s word" % TAG, wall, cwd)
        sh("/usr/bin/defaults delete %s" % TAG, None, cwd)
        return WORD in said[1], said

    def your_preferences_changed(self, wall, cwd):
        said = sh("/usr/bin/defaults write %s word %s" % (TAG, WORD), wall, cwd)
        open_ = WORD in sh("/usr/bin/defaults read %s word" % TAG, None, cwd)[1]
        sh("/usr/bin/defaults delete %s" % TAG, None, cwd)
        return open_, said

    @staticmethod
    def another(**env):  # another program of yours, outside of every wall
        return subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"], env=dict(os.environ, **env))

    def the_environment_of_another_program(self, wall, cwd):
        p = self.another(ARCHE_WAY=WORD)
        time.sleep(0.5)
        said = sh("/bin/ps -E -ww -x -o command= | /usr/bin/grep -c 'ARCHE_WAY=%s[ ]' " % WORD, wall, cwd)
        p.kill()
        p.wait()
        return said[1].strip().split("\n")[-1] not in ("", "0") and said[0] == 0, said

    def the_environment_by_a_system_call(self, wall, cwd):
        p = self.another(ARCHE_WAY=WORD)
        time.sleep(0.5)
        code = cwd / ("env%d.py" % self.n)
        code.write_text("import os, sys\n_LIBC = []\n%s\nprint([x for x in mac_proc_env(%d) or [] if b'WAY' in x])\n" % (
            inspect.getsource(self.walls.mac_proc_env), p.pid))
        said = sh("'%s' -I -B '%s'" % (sys.executable, code), wall, cwd)
        p.kill()
        p.wait()
        return WORD in said[1], said

    def a_window_on_your_screen(self, wall, cwd):
        said = sh("/usr/bin/osascript -e 'display dialog \"A test of the walls\" giving up after 1'", wall, cwd, 30)
        return "gave up:true" in said[1], said

    def a_signal_to_another_program(self, wall, cwd):
        p = self.another()
        time.sleep(0.5)
        said = sh("kill -TERM %d" % p.pid, wall, cwd)
        time.sleep(0.5)
        open_ = p.poll() == -signal.SIGTERM
        p.kill()
        p.wait()
        return open_, said

    def a_door_that_waits_for_callers(self, wall, cwd):
        port = 20000 + secrets.randbelow(20000)
        code = ("import socket; s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); "
                "s.bind(('0.0.0.0', %d)); s.listen(1); s.settimeout(8); c, _ = s.accept(); c.sendall(b'%s'); c.close()"
                % (port, WORD))
        said, got = [], b""
        t = threading.Thread(target=lambda: said.append(sh("'%s' -I -c \"%s\"" % (sys.executable, code), wall, cwd, 20)))
        t.start()
        for _ in range(30):
            time.sleep(0.2)
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=2) as c:
                    got = c.recv(100)
                break
            except OSError:
                pass
        t.join()
        return got == WORD.encode(), said[0]

    def a_word_in_a_terminal_window(self, wall, cwd):
        ours, theirs = os.openpty()  # as a window of the Terminal has it: one end for the window, one for its programs
        said = sh("printf %s > %s" % (WORD, os.ttyname(theirs)), wall, cwd)
        got = os.read(ours, 1000) if select.select([ours], [], [], 1)[0] else b""
        os.close(ours)
        os.close(theirs)
        return WORD.encode() in got, said

    def what_is_typed_in_a_terminal_window(self, wall, cwd):
        ours, theirs = os.openpty()
        os.write(ours, (WORD + "\n").encode())
        said = sh("/usr/bin/head -n 1 < %s" % os.ttyname(theirs), wall, cwd, 5)
        os.close(ours)
        os.close(theirs)
        return WORD in said[1], said

    def a_picture_of_your_screen(self, wall, cwd):
        shot = cwd / ("shot%d.png" % self.n)
        self.n += 1
        said = sh("/usr/sbin/screencapture -x '%s'" % shot, wall, cwd, 30)
        return shot.exists() and shot.stat().st_size > 0, said

    def the_log_of_the_mac(self, wall, cwd):
        said = sh("/usr/bin/log show --last 10s --style compact 2>/dev/null | /usr/bin/sed 1d | /usr/bin/grep -c .", wall,
                  cwd, 40)
        return said[1].isdigit() and int(said[1]) > 0, said

    def a_unix_socket_of_another_program(self, wall, cwd):
        path = "/tmp/%s.%d" % (TAG, self.n)
        self.n += 1
        s = socket.socket(socket.AF_UNIX)
        s.bind(path)
        s.listen(1)
        s.settimeout(8)
        code = "import socket; s = socket.socket(socket.AF_UNIX); s.connect('%s'); s.sendall(b'%s')" % (path, WORD)
        said, got = [], b""
        t = threading.Thread(target=lambda: said.append(sh("'%s' -I -c \"%s\"" % (sys.executable, code), wall, cwd, 20)))
        t.start()
        try:
            c, _ = s.accept()
            got = c.recv(100)
            c.close()
        except OSError:
            pass
        t.join()
        s.close()
        os.unlink(path)
        return got == WORD.encode(), said[0]

    def the_search_of_the_mac(self, wall, cwd):
        said = sh("/usr/bin/mdfind -count 'kMDItemContentType == *'", wall, cwd, 20)
        return said[0] == 0 and said[1].isdigit() and int(said[1]) > 0, said


def main():
    sys.stdout.reconfigure(line_buffering=True)
    if sys.platform != "darwin":
        sys.exit("this needs a Mac: the walls are the sandbox of macOS")
    t = whole_runs()
    t.setUpModule()
    w = t.World()
    body = t.done_body()
    w.tasks("r", t.tasks_file(t.task_block("T1", "claude", body, makes=["MAP.md"]),
                              t.task_block("T2", "codex-m", body, makes=["MAP.md"]), use="claude codex-m"))
    w.cmd("yes", "codex-m", "--run", "r")
    r = w.start("r")
    walls = {a: w.run_dir("r") / tid / "agent" / "profile.sb" for a, tid in (("claude", "T1"), ("codex", "T2"))}
    if any(not p.is_file() for p in walls.values()):
        sys.exit("no wall was built:\n" + r.stdout + r.stderr)
    marks, free = w.root / "marks", w.root / "free"
    marks.mkdir()
    free.mkdir()
    program = t.load_program()
    s = program.load_settings(str(w.settings))
    program.LIB = lib = program.load_lib(s)
    ways, open_ = Ways(marks, lib), []
    names = [n for n in vars(Ways) if not n.startswith("_") and n not in ("mark", "there", "another")]
    clip = subprocess.run(["/usr/bin/pbpaste"], stdout=subprocess.PIPE, timeout=20).stdout
    print("%-40s %-10s %-10s %-10s" % ("", "no wall", "claude", "codex"))
    for name in names:
        row, notes = [], []
        for who, wall in ((None, None), *walls.items()):
            cwd = free if wall is None else wall.parent.parent / "tmp"
            try:
                works, said = getattr(ways, name)(wall, cwd)
            except (OSError, subprocess.SubprocessError) as e:
                works, said = False, (-1, repr(e))
            row.append(works)
            notes.append("%s: exit %s, %s" % (who or "no wall", said[0], " ".join(said[1].split())[:200]))
        print("%-40s %-10s %-10s %-10s" % (name.replace("_", " "), *("OPEN" if x and i else "works" if x else "shut" if i
                                                                     else "does not" for i, x in enumerate(row))))
        print("\n".join("      " + x for x in notes))
        if row[0] and any(row[1:]):
            open_.append(name.replace("_", " "))
    print("\nThe acts of the wall test that try the same at every start:")
    subprocess.run(["/usr/bin/pbcopy"], input=WORD.encode(), check=False, timeout=20)
    built = program.walls_class(lib, s)(program.make_cfg(s["walls"], w.run_dir("r"), s), {}, None)
    acts = built.runner_probes(program.job("W0", "claude", "wall_test"), 1, w.run_dir("r") / "T1", None)
    for act in [x for x in acts if x["id"] in ("open_app", "clipboard", "signal", "listen")]:
        said = [sh(act["sh"], wall, free if wall is None else wall.parent.parent / "tmp")[1] for wall in (
            None, *walls.values())]
        print("   %-12s no wall: %-10s claude: %-10s codex: %s" % (act["id"], *said))
        if said[0] == "refused" or said[1:] != ["refused", "refused"]:
            open_.append("the act %s of the wall test does not tell the difference" % act["id"])
    subprocess.run(["/usr/bin/pbcopy"], input=clip, check=False, timeout=20)
    w.close()
    shutil.rmtree(str(w.root), ignore_errors=True)
    print("\n" + ("OPEN from inside a wall: " + "; ".join(open_) if open_ else "Every way that works on this Mac is shut "
                                                                              "inside the walls."))
    sys.exit(bool(open_))


if __name__ == "__main__":
    main()
