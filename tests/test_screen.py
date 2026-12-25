#!/usr/bin/env python3
"""test_screen.py: what the screen shows, and that it only shows. It runs on any system: python3 -I -B tests/test_screen.py"""
import http.client, importlib.util, json, os, shutil, subprocess, sys, tempfile, threading, time, unittest
from pathlib import Path

PACK = Path(__file__).resolve().parent.parent
os.environ["TZ"] = "UTC"
time.tzset()
spec = importlib.util.spec_from_file_location("screen", str(PACK / "screen.py"))
screen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(screen)
LANES = json.loads((PACK / "SETTINGS.json").read_text())["walls"]["lanes"]


def example(name):
    rd = PACK / "examples" / name
    return screen.state(rd.parent, rd, LANES, screen.read_json(rd / "EXAMPLE.json"))


def clock(s, t):
    return time.strftime("%H:%M", time.gmtime(t + s["offset"]))


class T(unittest.TestCase):
    def test_a_night_with_a_limit(self):
        s = example("night")
        tasks = [t for t in s["tasks"] if not t["own"]]
        self.assertEqual([t["id"] for t in tasks], ["T%d" % n for n in range(1, 10)])
        self.assertTrue(all(t["done"] for t in tasks))
        self.assertEqual([(x["id"], x["agent"], x["places"]) for x in s["lanes"]], [("claude", "claude", 2), ("codex", "codex", 1)])
        (h,) = s["holds"]
        self.assertTrue(h["limit"])
        self.assertEqual((h["lane"], clock(s, h["a"]), clock(s, h["until"])), ("claude", "01:07", "02:40"))
        self.assertEqual((clock(s, s["t0"]), clock(s, s["ended"])), ("22:00", "06:37"))
        news = [words for _, words in s["news"]]
        for words in ("You said yes.", "Claude reached its limit. Its tasks wait, their work is saved.", "T4 goes on, session 2.",
                      "T9 said done too early: verdict.tsv: the column why is missing in the first row.",
                      "Everything is done. The runner ends by itself."):
            self.assertIn(words, news)

    def test_a_day_with_a_question_a_yes_and_a_stop(self):
        s = example("practice")
        t = {x["id"]: x for x in s["tasks"]}
        self.assertEqual(t["T5"]["asides"][0]["words"], "which color do you like most?")
        self.assertTrue(t["T5"]["asides"][0]["asks"])
        self.assertEqual(t["T6"]["yes"][0]["words"], "web: yes")
        self.assertGreater(t["T6"]["joined"], s["t0"] + 300)
        (a, b), = s["pauses"]
        self.assertEqual((a - s["t0"], b - s["t0"]), (150, 176))
        self.assertEqual([x["cut"] for x in t["T1"]["sessions"]], [True, False])
        self.assertEqual(t["CHECK1"]["own"], "Check")

    def test_no_two_sessions_share_a_place(self):  # an account never has more sessions at a time than places
        for name in ("night", "practice"):
            s = example(name)
            for lane in s["lanes"]:
                arcs = [x for t in s["tasks"] for x in t["sessions"] if x["lane"] == lane["id"]]
                for x in arcs:
                    self.assertLessEqual(sum(y["a"] <= x["a"] < y["b"] for y in arcs), lane["places"])

    def run_folder(self):
        home = Path(tempfile.mkdtemp(prefix="screen-"))
        self.addCleanup(shutil.rmtree, str(home), True)
        rd = home / "20261211_practice"
        shutil.copytree(str(PACK / "examples" / "practice"), str(rd))
        shutil.copy(str(PACK / "SETTINGS.json"), str(home / "SETTINGS.json"))
        return home, rd

    def test_a_run_that_works_and_one_that_stands_still(self):
        home, rd = self.run_folder()
        rows = (rd / "LOG.tsv").read_text().split("\n")
        (rd / "LOG.tsv").write_text("\n".join(rows[:16]) + "\n")  # up to the first session of T5
        self.assertFalse(screen.state(home, rd, LANES)["works"])
        runner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "arche_run.py"])
        self.addCleanup(runner.wait)
        self.addCleanup(runner.kill)
        (home / "RUN.lock").write_text("%d %s\n" % (runner.pid, rd.name))
        self.assertTrue(screen.state(home, rd, LANES)["works"])
        (home / "RUN.lock").write_text("%d another_run\n" % runner.pid)
        self.assertFalse(screen.state(home, rd, LANES)["works"])
        (home / "RUN.lock").write_text("%d %s\n" % (os.getpid(), rd.name))  # that number is another program's now
        self.assertFalse(screen.state(home, rd, LANES)["works"])

    def test_a_run_that_has_not_begun(self):
        home, rd = self.run_folder()
        (rd / "RUN.json").write_text("{}")
        self.assertEqual(screen.state(home, rd, LANES), {"name": "practice", "ready": False})

    def test_it_only_reads(self):
        home, rd = self.run_folder()
        before = {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in home.rglob("*")}
        screen.state(home, rd, LANES)
        self.assertEqual(before, {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in home.rglob("*")})

    def test_the_page_is_for_this_machine_alone(self):
        class Handler(screen.Handler):
            look = staticmethod(lambda: {"ready": False, "name": "x"})
        server = screen.http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_port

        def get(path, host="127.0.0.1:%d" % port, method="GET"):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.putrequest(method, path, skip_host=True)
            c.putheader("Host", host)
            c.endheaders()
            r = c.getresponse()
            return r.status, r.getheader("Content-Security-Policy") or "", r.read()
        self.assertEqual(get("/")[0], 200)
        self.assertIn("default-src 'none'", get("/")[1])
        self.assertEqual(json.loads(get("/state.json")[2]), {"ready": False, "name": "x"})
        self.assertEqual(get("/fonts/barlow-500.woff2")[0], 200)
        self.assertEqual(get("/", host="evil.example:%d" % port)[0], 403)
        for path in ("/../arche_run.py", "/fonts/../../SETTINGS.json", "/fonts/OFL.txt", "/SETTINGS.json", "//etc/passwd"):
            self.assertEqual(get(path)[0], 404, path)
        self.assertEqual(get("/state.json", method="POST")[0], 501)


if __name__ == "__main__":
    unittest.main()
