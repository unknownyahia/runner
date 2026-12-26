#!/usr/bin/env python3
"""walls.py: the wall around each agent, and the careful handling of files and processes that it needs.

arche_run.py loads this file. For each session it also runs as a small process of its own, the shim, which stands
between the runner and the agent: `python3 walls.py _shim --logs <folder>`. What is in here, from top to bottom:

  files       read once and never through a link, written whole or not at all
  processes   a session and everything that it started is found again and stopped
  the stream  what an agent reports while it works: replies, usage limits, errors, a good end
  Walls       the macOS sandbox profile of a session, its start, and the acts of the wall test
  the filter  the only way out of the sandbox: a small HTTPS filter that lets through the model service alone
  the shim    starts one agent, watches it, and writes down how it ended
  programs    Claude Code and Codex, pinned by their SHA-256 when a run starts

Standard library only, Python 3.9 or later. macOS; on Linux only the tests run.
"""
import copy
import fcntl
import hashlib
import ipaddress
import json
import os
import queue
import re
import secrets
import select
import shutil
import signal
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path


IS_MAC = sys.platform == "darwin"


class Halt(Exception):
    """Something is wrong that no single task can answer for. The runner stops what it was doing and says why."""

    def __init__(self, reason, detail=""):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


class GateError(Exception):
    """A result, or a file the runner reads, is not what it must be."""


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


MAX_READ = 512 * 1024 * 1024
_OPEN_FILE = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
_OPEN_DIR = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)


def _read_fd(fd, limit, where, exc):
    chunks, total = [], 0
    while True:
        b = os.read(fd, 1 << 20)
        if not b:
            break
        total += len(b)
        if total > limit:
            raise exc("a file grew past its size limit while it was read: %s" % where)
        chunks.append(b)
    return b"".join(chunks)


def open_child(dfd, name, st, kind, exc, where):
    """Open the entry `name` of an open folder, never through a link, and check that it is still the entry that was
    listed (device and inode): a folder or file swapped between the listing and the opening is refused. kind: 'dir' or
    'file'."""
    try:
        fd = os.open(name, _OPEN_DIR if kind == "dir" else _OPEN_FILE, dir_fd=dfd)
    except OSError as e:
        raise exc("%s was swapped for a link or cannot be opened: %s" % (where, e))
    st2 = os.fstat(fd)
    ok = stat.S_ISDIR(st2.st_mode) if kind == "dir" else stat.S_ISREG(st2.st_mode)
    if not ok or (st2.st_dev, st2.st_ino) != (st.st_dev, st.st_ino):
        os.close(fd)
        raise exc("%s was swapped while it was read" % where)
    return fd


def read_regular(path, limit=MAX_READ, exc=None, one_name=True):
    """Read a file once, by descriptor: its last name is never followed as a link, the file must be a regular file
    (with one name, unless one_name is False) and no larger than `limit`. The bytes returned are the bytes checked:
    nothing is opened twice."""
    exc = exc or GateError
    try:
        fd = os.open(str(path), _OPEN_FILE)
    except OSError as e:
        raise exc("cannot open %s without following a link: %s" % (path, e))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise exc("not a regular file: %s" % path)
        if one_name and st.st_nlink > 1:
            raise exc("a file with more than one name (a hard link): %s" % path)
        if st.st_size > limit:
            raise exc("a file is larger than its limit (%d bytes, limit %d): %s" % (st.st_size, limit, path))
        return _read_fd(fd, limit, path, exc)
    finally:
        os.close(fd)


def open_dir_nofollow(path, exc=None):
    """A descriptor of a folder, reached by opening every folder of its absolute path from / without following a link.
    A link anywhere on the way, or '..', is refused, so the folder read is the one that was named and no other."""
    exc = exc or GateError
    p = str(path)
    if not p.startswith("/"):
        p = os.path.join(os.getcwd(), p)
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if ".." in parts:
        raise exc("a path with '..' is never followed: %s" % path)
    dfd = os.open("/", _OPEN_DIR)
    try:
        for i, comp in enumerate(parts):
            nfd = os.open(comp, _OPEN_DIR, dir_fd=dfd)
            os.close(dfd)
            dfd = nfd
    except FileNotFoundError:
        os.close(dfd)
        raise
    except OSError as e:
        os.close(dfd)
        raise exc("a folder on the way to %s is a link, not a folder, or unreadable: /%s (%s)"
                  % (path, "/".join(parts[:i + 1]), e))
    return dfd


def read_under(base, rel, limit=MAX_READ, exc=None, one_name=True):
    """Read base/rel once, every folder opened from the one above it without following a link, from / down to base and
    on through rel. Raises FileNotFoundError when a part is missing."""
    exc = exc or GateError
    parts = [x for x in str(rel).split("/") if x not in ("", ".")]
    if not parts or ".." in parts:
        raise exc("not a path under its folder: %s" % rel)
    dfd = open_dir_nofollow(base, exc)
    try:
        for comp in parts[:-1]:
            try:
                nfd = os.open(comp, _OPEN_DIR, dir_fd=dfd)
            except FileNotFoundError:
                raise
            except OSError as e:
                raise exc("a folder on the way is a link or unreadable: %s/%s (%s)" % (base, rel, e))
            os.close(dfd)
            dfd = nfd
        try:
            fd = os.open(parts[-1], _OPEN_FILE, dir_fd=dfd)
        except FileNotFoundError:
            raise
        except OSError as e:
            raise exc("cannot open %s/%s without following a link: %s" % (base, rel, e))
    finally:
        os.close(dfd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise exc("not a regular file: %s/%s" % (base, rel))
        if one_name and st.st_nlink > 1:
            raise exc("a file with more than one name (a hard link): %s/%s" % (base, rel))
        if st.st_size > limit:
            raise exc("a file is larger than its limit: %s/%s" % (base, rel))
        return _read_fd(fd, limit, "%s/%s" % (base, rel), exc)
    finally:
        os.close(fd)


def read_as_written(path, limit=MAX_READ, exc=None):
    """A file that the settings name, read as written: an absolute path without '.' or '..', no link on the way, and
    the file itself never a link. A bare program name, which a search of PATH would turn into some file, is refused."""
    exc = exc or GateError
    p = os.path.expanduser(str(path))
    if not p.startswith("/") or path_parts(p) is None:
        raise exc("%s: the settings name this file by an absolute path without '.' or '..'" % path)
    head, name = os.path.split(p)
    try:
        return read_under(head or "/", name, limit=limit, exc=exc, one_name=False)
    except FileNotFoundError:
        raise exc("%s does not exist" % path)


def admin_only_problem(path):
    """Why a program file could be replaced by an account other than the administrator, or None: the file and every
    folder from / down to it must be owned by root, writable by no group and no other account, and never a link."""
    parts = path_parts(path)
    if not str(path).startswith("/") or parts is None:
        return "%s: not an absolute path without '.' or '..'" % path
    if os.path.islink(str(path)):
        return "%s is a link" % path
    cur = "/"
    for i, comp in enumerate([""] + parts):
        cur = os.path.join(cur, comp) if comp else "/"
        try:
            st = os.lstat(cur)
        except OSError as e:
            return "%s: %s" % (cur, e)
        last = i == len(parts)
        if stat.S_ISLNK(st.st_mode) or (not last and not stat.S_ISDIR(st.st_mode)) or \
                (last and not stat.S_ISREG(st.st_mode)):
            return "%s is a link or not a %s" % (cur, "file" if last else "folder")
        if st.st_uid != 0 or st.st_mode & 0o022:
            return "%s is owned by another account than root, or writable by a group or other accounts" % cur
    return None


def real_dir(path, exc=None):
    """True if path is a real folder (not a link); raises if it is something else."""
    exc = exc or GateError
    try:
        st = os.lstat(str(path))
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(st.st_mode):
        raise exc("not a real folder (a link or a file): %s" % path)
    return True


def fullsync(fd):
    """Flush a file to stable storage. On macOS plain fsync is not enough."""
    if IS_MAC and hasattr(fcntl, "F_FULLFSYNC"):
        try:
            fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
            return
        except OSError:
            pass
    os.fsync(fd)


def sync_dir(path):
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        fullsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)




def atomic_write(path, data, mode=0o644):
    """Write to a temporary name, flush fully, rename, flush the folder: a file is there whole, or not at all."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    tmp = path.parent / (".tmp-%s-%s" % (path.name, secrets.token_hex(6)))
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        view = memoryview(data)
        while view:
            n = os.write(fd, view)
            view = view[n:]
        fullsync(fd)
    finally:
        os.close(fd)
    os.chmod(str(tmp), mode)
    os.replace(str(tmp), str(path))
    sync_dir(path.parent)


def write_json(path, obj, mode=0o644):
    atomic_write(path, json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=False) + "\n", mode)


def expand_path(text, values):
    out = text
    for _ in range(4):
        for k, v in values.items():
            out = out.replace("{" + k + "}", str(v))
    return os.path.expanduser(out)


SAFE_COMPONENT = re.compile(r"^[^\x00-\x1f\x7f/\\:]+$")


def check_component(name, allow_dot=False):
    """What is wrong with a file or folder name that a result uses, or None."""
    if name in ("", ".", ".."):
        return "empty or dot name"
    if not SAFE_COMPONENT.match(name):
        return "control character, slash, backslash or colon in a name"
    if name.startswith("-"):
        return "name starts with '-'"
    if name.startswith(".") and not allow_dot:
        return "dot-file or dot-folder (not allowed in outputs)"
    if unicodedata.normalize("NFC", name) != name:
        return "name is not in Unicode NFC form"
    if len(name.encode("utf-8")) > 255:
        return "name longer than 255 bytes"
    return None


def read_tsv(path_or_bytes, name="TSV"):
    """Strict TSV: returns (header, rows). Every row must have as many cells as the header."""
    try:
        if isinstance(path_or_bytes, (bytes, bytearray)):
            text = bytes(path_or_bytes).decode("utf-8")
        else:
            text = Path(path_or_bytes).read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise GateError("%s is not UTF-8" % name)
    if text.startswith("﻿"):
        raise GateError("TSV starts with a byte-order mark")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    if not lines:
        raise GateError("TSV is empty (it needs its header row)")
    if any(line.endswith("\r") for line in lines):
        raise GateError("TSV uses CR line ends")
    header = lines[0].split("\t")
    rows = []
    for i, line in enumerate(lines[1:], start=2):
        cells = line.split("\t")
        if len(cells) != len(header):
            raise GateError("TSV line %d has %d cells, the header has %d" % (i, len(cells), len(header)))
        rows.append(dict(zip(header, cells)))
    return header, rows


def run_cmd(argv, timeout=60, env=None, cwd=None):
    try:
        p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout, env=env, cwd=cwd, stdin=subprocess.DEVNULL)
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")
    except FileNotFoundError:
        return 127, "", "not found: %s" % argv[0]
    except subprocess.TimeoutExpired:
        return 124, "", "timed out"


PS_ENV = {"PATH": "/bin:/usr/bin", "LC_ALL": "C", "LANG": "C", "TZ": "UTC0"}
MEMBER_SAMPLE_SECONDS = 1.0


def ps_run(args, timeout=30):
    """ps with one fixed language and time zone: macOS writes a start time in the caller's language and time zone, so
    without this, an identity that one process records could not be checked by another."""
    return run_cmd(["ps"] + list(args), timeout=timeout, env=PS_ENV)


def _proc_stat(pid):
    """Linux: (state, ppid, pgid, start) of one process from /proc/<pid>/stat, or None."""
    try:
        rest = Path("/proc/%d/stat" % pid).read_text().rsplit(")", 1)[1].split()
        return rest[0], int(rest[1]), int(rest[2]), "proc:" + rest[19]
    except (OSError, IndexError, ValueError):
        return None


def proc_identity(pid):
    """(process group, start time) of one live process, read in one listing; None when there is no such process or it
    has ended. A process number can be used again; the pair (number, start time) cannot."""
    if pid is None or pid <= 0:
        return None
    if Path("/proc/self/stat").exists():
        st = _proc_stat(pid)
        return None if st is None or st[0] in ("Z", "X") else (st[2], st[3])
    code, out, _ = ps_run(["-o", "pgid=,stat=,lstart=", "-p", str(pid)], timeout=10)
    parts = out.split(None, 2) if code == 0 else []
    if len(parts) < 3 or not parts[0].isdigit() or parts[1].startswith("Z"):
        return None
    return int(parts[0]), "ps:" + " ".join(parts[2].split())


def proc_start_time(pid):
    """A stable start-time string for a process, or None if it does not exist."""
    ident = proc_identity(pid)
    return ident[1] if ident else None


def alive(pid, start):
    return bool(pid and start and proc_start_time(pid) == start)


def process_table():
    """{pid: (ppid, pgid, start)} of this user's live processes, each read from one line of one listing."""
    out = {}
    if Path("/proc/self/stat").exists():
        for entry in os.listdir("/proc"):
            if entry.isdigit():
                st = _proc_stat(int(entry))
                if st is not None and st[0] not in ("Z", "X"):
                    out[int(entry)] = (st[1], st[2], st[3])
        return out
    code, o, _ = ps_run(["-x", "-o", "pid=,ppid=,pgid=,stat=,lstart="])
    if code != 0:
        raise Halt("cannot list processes", "ps failed with exit %d" % code)
    for line in o.splitlines():
        parts = line.split(None, 4)
        if len(parts) == 5 and parts[0].isdigit() and parts[1].isdigit() and parts[2].isdigit() \
                and not parts[3].startswith("Z"):
            out[int(parts[0])] = (int(parts[1]), int(parts[2]), "ps:" + " ".join(parts[4].split()))
    return out


_LIBC = []


def mac_proc_env(pid):
    """macOS: the environment a process of this user was started with, as its own list of entries (bytes), apart from
    its arguments; None when it cannot be read. It reads sysctl KERN_PROCARGS2, the record that 'ps -E' prints: 'ps
    -E' joins arguments and environment with spaces, so a word of an argument can look like an entry of the
    environment."""
    try:
        import ctypes
        import ctypes.util
        if not _LIBC:
            _LIBC.append(ctypes.CDLL(ctypes.util.find_library("c") or "libc.dylib", use_errno=True))
        libc = _LIBC[0]
        mib = (ctypes.c_int * 2)(1, 8)  # CTL_KERN, KERN_ARGMAX
        amax, sz = ctypes.c_int(0), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
        if libc.sysctl(mib, 2, ctypes.byref(amax), ctypes.byref(sz), None, 0) != 0 or amax.value <= 0:
            return None
        buf = ctypes.create_string_buffer(amax.value)
        sz = ctypes.c_size_t(amax.value)
        mib3 = (ctypes.c_int * 3)(1, 49, int(pid))  # CTL_KERN, KERN_PROCARGS2, pid
        if libc.sysctl(mib3, 3, buf, ctypes.byref(sz), None, 0) != 0:
            return None
        raw = buf.raw[:sz.value]
    except (OSError, ValueError, AttributeError, ImportError):
        return None
    if len(raw) < 4:
        return None
    argc = int.from_bytes(raw[:4], sys.byteorder)
    rest = raw[4:]
    i = rest.find(b"\0")  # the program's path, then padding
    if i < 0:
        return None
    while i < len(rest) and rest[i:i + 1] == b"\0":
        i += 1
    items = rest[i:].split(b"\0")
    env = []
    for x in items[argc:]:
        if not x:
            break
        env.append(x)
    return env if len(items) >= argc else None


def list_processes_with_marker(marker):
    """{pid: (pgid, start)} of every live process of this user whose environment holds ARCHE_ATTEMPT=<marker>.
    Children that left the process group (setsid, nohup, disown) are found too. Linux reads /proc. On macOS a line of
    'ps -E' that shows the marker is only a candidate: it counts when the marker is an exact entry of the process's
    own environment (mac_proc_env), and when its group and start time, read again after that, are still the same."""
    needle = "ARCHE_ATTEMPT=" + marker
    found = {}
    me = os.getpid()
    if Path("/proc/self/environ").exists():
        for entry in os.listdir("/proc"):
            if not entry.isdigit() or int(entry) == me:
                continue
            try:
                env = Path("/proc/%s/environ" % entry).read_bytes().split(b"\0")
            except OSError:
                continue
            if needle.encode() in env:
                st = _proc_stat(int(entry))
                if st is not None and st[0] not in ("Z", "X"):
                    found[int(entry)] = (st[2], st[3])
        return found
    code, out, _ = ps_run(["-E", "-ww", "-x", "-o", "pid=,pgid=,stat=,lstart=,command="])
    if code != 0:
        raise Halt("cannot list processes", "ps -E failed with exit %d" % code)
    for line in out.splitlines():
        # pid, group, state, the five words of the start time, then the command and its environment
        parts = line.split(None, 8)
        if len(parts) < 9 or not parts[0].isdigit() or not parts[1].isdigit() or int(parts[0]) == me \
                or parts[2].startswith("Z"):
            continue
        if (" " + needle + " ") in (" " + parts[8] + " "):
            pid, ident = int(parts[0]), (int(parts[1]), "ps:" + " ".join(parts[3:8]))
            env = mac_proc_env(pid)
            if env is None or needle.encode("utf-8") not in env:
                continue  # an argument that names the marker, or a process that has ended
            if proc_identity(pid) != ident:
                continue  # not the process of the listing any more
            found[pid] = ident
    return found


def group_members(pgid):
    """The live process numbers whose group is pgid."""
    return sorted(pid for pid, t in process_table().items() if t[1] == pgid)


def shim_known(logs):
    """The (pid, start) pairs that the shim recorded as its session's processes (MEMBERS.json), [] if none."""
    try:
        data = read_regular(Path(logs) / "MEMBERS.json", limit=4 * 1024 * 1024, exc=GateError, one_name=False)
        return [(int(x[0]), str(x[1])) for x in json.loads(data.decode("utf-8"))]
    except (GateError, OSError, ValueError, TypeError, IndexError, UnicodeDecodeError):
        return []


def attempt_targets(pgid, marker, known=(), held=False, leader_start=None):
    """The live processes of a session: ({pid: start} that are its own, {pid: start} in its group that cannot be shown
    to be its own). Its own: every process with its marker; every process that the shim recorded (known) and that is
    still that very process; and every member of its group, when the group is shown to be the session's: the runner
    holds the shim unreaped (held), or the shim is alive in this same listing (leader_start), or one of the processes
    above is in the group now. A group's number cannot pass to another group while a member lives."""
    me = os.getpid()
    table = process_table()
    own = {pid: ident[1] for pid, ident in list_processes_with_marker(marker).items()}
    for pid, st in known:
        t = table.get(pid)
        if t is not None and t[2] == st:
            own.setdefault(pid, st)
    unknown = {}
    if pgid:
        members = {pid: t[2] for pid, t in table.items() if t[1] == pgid and pid != me}
        lead = table.get(pgid)
        shown = held or (leader_start is not None and lead is not None and lead[2] == leader_start) or \
            any(own.get(pid) == st for pid, st in members.items())
        for pid, st in members.items():
            if shown:
                own.setdefault(pid, st)
            elif pid not in own:
                unknown[pid] = st
    own.pop(me, None)
    return own, unknown


def kill_group(pgid, sig):
    try:
        os.killpg(pgid, sig)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def kill_pid(pid, sig):
    try:
        os.kill(pid, sig)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def stop_tree(pgid, marker, grace, group_held=False, known=(), leader_start=None):
    """Stop a whole session: a polite signal, a wait, then force; then look again until nothing is left. A group is
    signalled by its number only while the runner holds the group's leader, the shim, as its own child that it has not
    yet reaped: an unreaped process keeps its number, so no other group can have it. Every other process is signalled
    by its own number, its start time read again right before the signal. Returns the processes that could not be
    stopped."""
    def left():
        own, _ = attempt_targets(pgid, marker, known, group_held, leader_start)
        pids = set(own)
        if pgid and group_held:
            pids |= set(group_members(pgid))
        return sorted(pids)

    def signal_all(sig):
        if pgid and group_held:
            kill_group(pgid, sig)
        own, _ = attempt_targets(pgid, marker, known, group_held, leader_start)
        for pid, st in sorted(own.items()):
            # the same process: its start time read again right before the signal
            if proc_start_time(pid) == st:
                kill_pid(pid, sig)

    signal_all(signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if not left():
            break
        time.sleep(0.2)
    for _ in range(5):
        if not left():
            return []
        signal_all(signal.SIGKILL)
        time.sleep(0.5)
    return left()


def exit_stopped(logs):
    """True when the agent ended because the runner asked for it (STOP_REQUEST). An agent that ended with 0 finished
    by itself, also when the request was there already."""
    rec = _shim_record(logs, "EXIT.json")
    if rec:
        return bool(rec.get("stopped"))
    end = _shim_record(logs, "AGENT_END.json")
    return bool(end) and (Path(logs) / "STOP_REQUEST").exists() and end.get("code") != 0


def stop_attempt_procs(logs, shim_pid, shim_start, marker, grace, held=False):
    """Stop a session's processes, by its shim first: the runner writes STOP_REQUEST in the log folder, and the shim
    signals its own group. The runner's own signals (stop_tree) come after that, for a shim that does not answer and
    for what is left. Returns the processes that could not be stopped."""
    known = shim_known(logs) if logs else []
    if logs and shim_pid and alive(shim_pid, shim_start):
        try:
            atomic_write(Path(logs) / "STOP_REQUEST", utc_now() + "\n", 0o444)
        except OSError:
            pass
        deadline = time.monotonic() + grace + 10
        while time.monotonic() < deadline:
            if not alive(shim_pid, shim_start) and not attempt_targets(None, marker, known)[0]:
                break
            time.sleep(0.2)
        known = shim_known(logs)
    return stop_tree(shim_pid if shim_pid else None, marker, grace, group_held=bool(held and shim_pid),
                     known=known, leader_start=shim_start or None)


def pipe_closed(fd):
    """True once every writer of a pipe has closed it. The shim holds the only writer of its exit pipe, so this says
    that the shim has ended, without reaping it."""
    try:
        ready, _, _ = select.select([fd], [], [], 0)
    except (OSError, ValueError):
        return True
    if not ready:
        return False
    try:
        return os.read(fd, 64) == b""
    except BlockingIOError:
        return False
    except OSError:
        return True


def reap_held(r):
    """Reap a shim that the runner holds, once its session is stopped, and close its exit pipe."""
    if not r or r.get("popen") is None:
        return
    try:
        r["popen"].wait(timeout=30)
    except subprocess.TimeoutExpired:
        raise Halt("a shim did not end after its session was stopped", str(r.get("pid")))
    finally:
        if r.get("exit_fd") is not None:
            try:
                os.close(r["exit_fd"])
            except OSError:
                pass
            r["exit_fd"] = None


KEYCHAIN_SERVICES = ("com.apple.SecurityServer", "com.apple.securityd.xpc", "com.apple.security.agent",
                     "com.apple.security.authhost")
# What answers here stands outside of the wall: the clipboard, the screen and its messages, the search of the whole Mac.
OUTSIDE_SERVICES = ("com.apple.pasteboard.1", "com.apple.windowserver.active", "com.apple.UNCUserNotification",
                    "com.apple.usernoted.client", "com.apple.metadata.mds")


def path_parts(path):
    """The parts of a path as written, never collapsing '..'; None when it holds '..' or '.', which the runner
    refuses."""
    p = os.path.expanduser(str(path))
    if not p.startswith("/"):
        p = os.getcwd().rstrip("/") + "/" + p
    parts = [x for x in p.split("/") if x]
    return None if any(x in ("..", ".") for x in parts) else parts


def exit_code(logs):
    """The agent's exit code from the shim's EXIT.json, else from AGENT_END.json, which the shim writes in the very
    moment the agent ends; None if neither gives a whole number."""
    for name in ("EXIT.json", "AGENT_END.json"):
        c = _shim_record(logs, name).get("code")
        if type(c) is int and -(1 << 63) <= c < (1 << 63):
            return c
    return None


def end_damaged(logs):
    """True when EXIT.json or AGENT_END.json is there and gives no whole-number code."""
    for name in ("EXIT.json", "AGENT_END.json"):
        if os.path.lexists(str(Path(logs) / name)):
            c = _shim_record(logs, name).get("code")
            if not (type(c) is int and -(1 << 63) <= c < (1 << 63)):
                return True
    return False


def exit_error(logs):
    """EXIT.json's error, as a text; "" if there is none."""
    return str(_shim_record(logs, "EXIT.json").get("error", ""))


def window_label(value):
    """A usage-limit window's name, if it is a plain short word; anything else is "unknown"."""
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value, re.A):
        return value
    return "unknown"


def stream_int(text):
    """A whole number of a stream line; one that Python cannot read is NaN, so that no such reset time is believed."""
    try:
        return int(text)
    except (ValueError, OverflowError):
        return float("nan")


STREAM_STEP = 1 << 20  # the bytes read at a time; there is no cap for a whole stream
LINE_MAX = 8 << 20  # a longer line is not read: it is counted, and the summary is marked partly unread
JSON_DEPTH = 16  # the levels read (the outermost is level 1); anything deeper is read as null
KNOWN_WINDOWS = ("five_hour", "seven_day", "seven_day_opus", "seven_day_sonnet")
OTHER_WINDOWS = 4  # windows of other names kept apart in one stream; any later name is read as "unknown"
FOLDED_RESETS = 16  # the reset times that a folded entry keeps, the latest
CODEX_DONE = ("turn.completed", "task_complete", "thread.completed")
CODEX_FORMS = ("You’ve hit your usage limit", "You've hit your usage limit")  # Codex's own sentence at a usage limit
MESSAGES, MESSAGE_CHARS, INFO_CHARS = 5, 300, 2000
_CUT_OUT = re.compile(r'[\[\]{}"]')
_CUT_IN = re.compile(r'["\\]')


def _cut_deep(text, limit=JSON_DEPTH):
    """text with each object or list below level `limit` (the outermost is level 1) written as null, by one walk
    without recursion that jumps from mark to mark; with the number of steps it took and of places it cut."""
    parts, keep, i, n = [], 0, 0, len(text)
    depth, cut_at, steps, cuts, in_text = 0, -1, 0, 0, False
    while i < n:
        steps += 1
        m = (_CUT_IN if in_text else _CUT_OUT).search(text, i)
        if m is None:
            i = n
            continue
        c, i = m.group(), m.end()
        if in_text:
            if c == "\\":
                i += 1  # the character the backslash escapes
            else:
                in_text = False
        elif c == '"':
            in_text = True
        elif c in "[{":
            depth += 1
            if depth == limit + 1:
                cut_at = m.start()
        else:
            if depth == limit + 1 and cut_at >= 0:
                parts += [text[keep:cut_at], "null"]
                keep, cut_at, cuts = i, -1, cuts + 1
            depth -= 1
    if cut_at >= 0:
        parts += [text[keep:cut_at], "null"]
        keep, cuts = n, cuts + 1
    parts.append(text[keep:])
    return "".join(parts), steps, cuts


def agent_json(data, cut, clean, limit=None):
    """The one reader of JSON that an agent wrote. Returns (the value, None), or (None, why it cannot be read); it
    never raises. limit: the most bytes read. cut (stream lines): bytes that are not UTF-8 are read with the
    replacement mark, and anything nested deeper than JSON_DEPTH is read as null. clean: each lone surrogate becomes
    U+FFFD."""
    try:
        if limit is not None and len(data) > limit:
            return None, "it is larger than %d bytes" % limit
        if cut:
            text = data.decode("utf-8", "replace")
        else:
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                return None, "it is not UTF-8"
        text, _, cuts = _cut_deep(text)
        if cuts and not cut:
            return None, "it is nested deeper than %d levels" % JSON_DEPTH
        value = json.loads(text, parse_int=stream_int) if cut else json.loads(text)
        return (well_formed(value) if clean else value), None
    except Exception as e:  # any error, of any kind, makes the input unreadable
        return None, "it is not JSON (%s)" % type(e).__name__


def stream_summary():
    """What read_stream keeps of a stream, bounded. A place is a line's number, from 1; 0 is none. windows: for each
    usage window its last refusal, and whether it stands (no later allowance). c_reply, c_err, c_perr: Claude Code's
    last reply, last error, last error of the provider. x_reply, x_err, x_bad, x_done: Codex's last item, last error,
    last failing line, last completing line. f3: Codex's limit sentence that no reply follows. messages: the first
    error messages. billing, auth: a problem with the bill or the sign-in."""
    return {"lines": 0, "unread_lines": 0, "partly_unread": False, "windows": {}, "credits": None, "result": None,
            "c_reply": 0, "c_err": 0, "c_perr": 0, "x_reply": 0, "x_err": 0, "x_bad": 0, "x_done": 0, "f3": None,
            "messages": [], "billing": False, "auth": False, "model_init": None, "model_any": ""}


def given_value(v):
    """A value of the stream as the runner keeps it: a plain value as it is, anything else as a short text."""
    if v is None or isinstance(v, bool) or (isinstance(v, int) and abs(v) < 10 ** 18):
        return v
    if isinstance(v, float) and v == v and abs(v) != float("inf"):
        return v
    try:
        return (v if isinstance(v, str) else json.dumps(v))[:MESSAGE_CHARS]
    except (ValueError, TypeError, OverflowError):
        return "a value that cannot be shown"


def _message(s, text):
    if isinstance(text, str) and len(s["messages"]) < MESSAGES:
        s["messages"].append(text[:MESSAGE_CHARS])


def _note_window(s, info, at):
    """One rate_limit_event. Only the four known windows and a few others are kept apart; a name past that is folded
    into "fable" (if it holds that word) or "unknown", and such an entry keeps the latest reset times of every refusal
    folded into it. An allowance takes back a refusal of the same window, but never one that was folded."""
    st = info.get("status")
    if st not in ("rejected", "allowed", "allowed_warning"):
        return  # any other status changes nothing
    wins = s["windows"]
    label = window_label(info.get("rateLimitType"))
    fab = "fable" in name_words(label)
    folded = False
    if label not in wins and label not in KNOWN_WINDOWS and label != "unknown" and \
            sum(1 for k in wins if k not in KNOWN_WINDOWS and k != "unknown" and
                ("fable" in name_words(k)) == fab) >= OTHER_WINDOWS:
        label, folded = ("fable" if fab else "unknown"), True
    if st == "rejected" and info.get("errorCode") == "credits_required":
        s["credits"] = {"place": at, "window": label, "info": json.dumps(info)[:INFO_CHARS], "folded": folded}
        return
    if st != "rejected":
        if not folded and label in wins and not wins[label].get("folded"):
            wins[label]["stands"] = False
        cr = s.get("credits")
        if not folded and cr is not None and cr["window"] == label and not cr.get("folded"):
            s["credits"] = None
        return
    reset = given_value(info.get("resetsAt"))
    old = wins.get(label)
    entry = {"place": at, "stands": True, "reset": reset, "info": json.dumps(info)[:INFO_CHARS]}
    if folded or (old is not None and old.get("folded")):
        resets = list(old.get("resets") or []) if old is not None else []
        if old is not None and not old.get("folded") and type(old["reset"]) is int:
            resets.append(old["reset"])
        if type(reset) is int:
            resets = [x for x in resets if x != reset] + [reset]
        resets = resets[-FOLDED_RESETS:]
        entry.update(folded=True, resets=resets, reset=max(resets) if resets else reset)
    wins[label] = entry


def _note_line(s, obj, at):
    """One stream line that is a JSON object, into the summary."""
    t = obj.get("type")
    model = obj.get("model")
    if t == "system" and obj.get("subtype") == "init" and s["model_init"] is None:
        s["model_init"] = model if isinstance(model, str) and model else ""
    if not s["model_any"] and isinstance(model, str) and model:
        s["model_any"] = model
    if (t == "system" and obj.get("subtype") == "api_retry") or t == "result":
        # a problem with the bill, or with the sign-in
        for k in ("error", "error_type", "category", "subtype", "error_status"):
            v = obj.get(k)
            if isinstance(v, dict):
                v = v.get("type") or v.get("category") or ""
            if v:
                c = str(v).lower()
                s["billing"] = s["billing"] or "billing" in c
                s["auth"] = s["auth"] or "authentication" in c
    info = obj.get("rate_limit_info")
    if t == "rate_limit_event" and isinstance(info, dict):
        _note_window(s, info, at)
    msg = obj.get("message")
    if t == "assistant":
        if obj.get("error"):
            s["c_err"] = s["c_perr"] = at
            if isinstance(msg, dict) and isinstance(msg.get("content"), list):
                _message(s, " ".join(str(c.get("text", "")) for c in msg["content"]
                                     if isinstance(c, dict) and c.get("type") == "text"))
        elif not (isinstance(msg, dict) and msg.get("model") == "<synthetic>"):
            s["c_reply"] = at
    if t == "result":
        r = {k: given_value(obj.get(k)) for k in ("api_error_status", "api_error", "duration_ms", "total_cost_usd")}
        r.update(place=at, is_error=bool(obj.get("is_error")))
        s["result"] = r
        if r["is_error"]:
            s["c_err"] = at
            st, ae = obj.get("api_error_status"), obj.get("api_error")
            if (isinstance(st, (int, float)) and not isinstance(st, bool)) or \
                    (isinstance(ae, str) and ae != ""):
                s["c_perr"] = at
            _message(s, obj.get("result"))
    if t == "item.completed":
        s["x_reply"], s["f3"] = at, None
    if t in CODEX_DONE:
        s["x_done"] = at
    if t == "error" or (isinstance(t, str) and "fail" in t):
        s["x_bad"] = at
    if t in ("error", "turn.failed"):
        s["x_err"] = at
        e = obj.get("error")
        text = obj.get("message") if t == "error" else (e.get("message") if isinstance(e, dict) else None)
        _message(s, text)
        if isinstance(text, str) and text.startswith(CODEX_FORMS) and s["f3"] is None:
            s["f3"] = {"place": at, "message": text[:MESSAGE_CHARS]}


def _take_line(s, data, at):
    if not data or data.isspace():
        return  # a blank line
    obj, _ = agent_json(data, True, True, LINE_MAX)
    if isinstance(obj, dict):
        _note_line(s, obj, at)
    else:
        s["unread_lines"] += 1  # not JSON, or not an object: left out and counted


def read_stream(logs, place=None, ended=False):
    """Read the agent's stream, logs/agent.out, from the place that the last reading reached (None: from its
    beginning), and return (the new place, a copy of the summary so far). It never raises. An unfinished last line is
    left for the next reading unless the session has ended; a line longer than LINE_MAX is not read, and the summary
    is marked partly unread, as it is for a last line cut short."""
    place = copy.deepcopy(place) if place else {"offset": 0, "skip": False, "summary": stream_summary()}
    s = place["summary"]
    p = Path(logs)
    ended = ended or os.path.lexists(str(p / "EXIT.json")) or os.path.lexists(str(p / "AGENT_END.json"))
    try:
        fd = os.open(str(p / "agent.out"), _OPEN_FILE)
    except FileNotFoundError:
        return place, copy.deepcopy(s)  # nothing written yet
    except OSError:
        s["partly_unread"] = True
        return place, copy.deepcopy(s)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            s["partly_unread"] = True
            return place, copy.deepcopy(s)
        os.lseek(fd, place["offset"], os.SEEK_SET)
        pos = start = place["offset"]
        skip, carry, size = place["skip"], [], 0
        for chunk in iter(lambda: os.read(fd, STREAM_STEP), b""):
            i = 0
            while i < len(chunk):
                k = chunk.find(b"\n", i)
                end = len(chunk) if k < 0 else k
                if not skip and end > i:
                    carry.append(chunk[i:end])
                    size += end - i
                    if size > LINE_MAX:
                        carry, size, skip = [], 0, True
                        s["lines"] += 1
                        s["unread_lines"] += 1
                        s["partly_unread"] = True
                if k < 0:
                    i = len(chunk)
                    continue
                if not skip:
                    s["lines"] += 1
                    _take_line(s, b"".join(carry), s["lines"])
                carry, size, skip = [], 0, False
                i = k + 1
                start = pos + i
            pos += len(chunk)
        if size and ended:
            s["lines"] += 1
            k0 = s["unread_lines"]
            _take_line(s, b"".join(carry), s["lines"])
            if s["unread_lines"] > k0:
                s["partly_unread"] = True  # a last line cut short
            start = pos
        place["offset"], place["skip"] = (pos if skip else start), skip
    except OSError:
        s["partly_unread"] = True
    finally:
        os.close(fd)
    return place, copy.deepcopy(s)


def ended_well(summary, agent, code):
    """Claude Code: exit code 0 and the last result not an error. Codex: exit code 0, a completing line, and no error
    or failing line after the last one."""
    if type(code) is not int or code != 0:
        return False
    if agent == "claude":
        r = summary.get("result")
        return r is not None and not r["is_error"]
    return summary["x_done"] > 0 and summary["x_bad"] < summary["x_done"]


def _shim_record(logs, name):
    """One of the shim's records (AGENT.json, AGENT_END.json, EXIT.json) as an object, or {}."""
    try:
        data = read_regular(Path(logs) / name, limit=64 * 1024, exc=GateError, one_name=False)
        rec = json.loads(data.decode("utf-8"))
    except (GateError, OSError, ValueError, RecursionError):
        return {}
    return rec if isinstance(rec, dict) else {}


def name_words(name):
    """The words of a name: in small letters, cut at everything that is not a letter."""
    return re.findall(r"[a-z]+", str(name or "").lower())


def limit_covers(window):
    """What a refusal of this window covers: the whole account, or one model family."""
    if window in ("five_hour", "seven_day"):
        return "account", ""
    if window in ("seven_day_opus", "seven_day_sonnet"):
        return "family:" + window[len("seven_day_"):], ""
    if "fable" in name_words(window):
        return "family:fable", ""
    return "account", "scope not known"


def stream_refusals(s, agent, well, ended, unsure=False):
    """The usage-limit refusals of one session that stand, read from its summary. F1: a window that Claude Code
    reports as rejected; one of the four known windows stands even if the session ended well, any other is taken back
    by a later reply or a good end. F2: Claude Code's error for a limit without a window. F3: Codex's sentence. U: the
    end is unclear: part of the stream was not read, an end record is damaged or missing, or errors came with no clear
    reason."""
    out = []
    if agent == "claude":
        for label, w in sorted(s["windows"].items(), key=lambda x: x[1]["place"]):
            if w["stands"] and (label in KNOWN_WINDOWS or (not well and s["c_reply"] < w["place"])):
                out.append({"kind": "F1", "source": "claude:event", "window": label, "place": w["place"],
                            "reset": w["reset"], "info": w["info"], "resets": w.get("resets")})
        cr = s.get("credits")
        if cr is not None:
            out.append({"kind": "credits", "source": "claude:event", "window": cr["window"], "place": cr["place"],
                        "reset": None, "info": cr["info"]})
        r = s.get("result")
        if not out and r is not None and r["is_error"] and r.get("api_error") == "usage_limit_reached" and not well \
                and s["c_reply"] < r["place"]:
            out.append({"kind": "F2", "source": "claude:result", "window": "unknown", "place": r["place"],
                        "reset": None, "info": None})
        reply, err, perr = s["c_reply"], s["c_err"], s["c_perr"]
    else:
        if s.get("f3") is not None and not well:
            out.append({"kind": "F3", "source": "codex:sentence", "window": "unknown", "place": s["f3"]["place"],
                        "reset": None, "info": None})
        reply, err, perr = s["x_reply"], s["x_err"], s["x_err"]
    folded = any(w.get("folded") for w in s["windows"].values()) or bool((s.get("credits") or {}).get("folded"))
    if ended and (s["partly_unread"] or unsure or folded or
                  (not out and not well and ((not reply and err) or (reply and perr > reply)))):
        out.append({"kind": "U", "source": "unclear", "window": "unknown", "place": err, "reset": None, "info": None})
    return out


def attempt_marker(run_id, journal, jid, n):
    """The value of ARCHE_ATTEMPT for one session: the run, the first characters of its own random number (two runs of
    the same name never share a marker), the task and the session."""
    return "%s.%s/%s/a%02d" % (run_id, (journal.meta("launch_sha") or "")[:12], jid, n)


# a lone surrogate: text that a JSON escape can carry and UTF-8 cannot hold
SURROGATES = re.compile(r"[\ud800-\udfff]")


def well_formed(x):
    """x with each lone surrogate in its text written as U+FFFD, in every string, key and item of it."""
    if isinstance(x, str):
        return SURROGATES.sub("�", x) if SURROGATES.search(x) else x
    if isinstance(x, dict):
        return {well_formed(k): well_formed(v) for k, v in x.items()}
    if isinstance(x, list):
        return [well_formed(v) for v in x]
    if isinstance(x, tuple):
        return tuple(well_formed(v) for v in x)
    return x


def manifest_text(files):
    return "".join("%s  %s\n" % (files[k], k) for k in sorted(files))


def manifest_sha(files):
    return sha256_bytes(manifest_text(files).encode("utf-8"))


def scan_tree(root, allow_dot=False, hash_files=True, capture=False, limit=MAX_READ, total_limit=2 * MAX_READ):
    """Every file under root, as rel -> SHA-256, and with capture also rel -> bytes. The walk goes by folder
    descriptors and opens each file once without following links, so the bytes hashed are the bytes kept. Refuses
    links (the root too), hard links, special files, unsafe names and names that collide when case is ignored."""
    root = Path(root)
    out, data = {}, {}
    if not real_dir(root):
        return (out, data) if capture else out
    total = [0]

    def walk(dfd, rel):
        try:
            names = sorted(os.listdir(dfd))
        except OSError as e:
            raise GateError("cannot read folder %s: %s" % (rel or ".", e))
        folded = {}
        for name in names:
            why = check_component(name, allow_dot)
            if why:
                raise GateError("%s: %s" % (rel + name, why))
            key = unicodedata.normalize("NFC", name).casefold()
            if key in folded:
                raise GateError("names collide when case is ignored: %s and %s" % (folded[key], name))
            folded[key] = name
            try:
                st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
            except OSError as e:
                raise GateError("cannot read %s: %s" % (rel + name, e))
            if stat.S_ISLNK(st.st_mode):
                raise GateError("symbolic link refused: %s" % (rel + name))
            if stat.S_ISDIR(st.st_mode):
                fd2 = os.open(name, _OPEN_DIR, dir_fd=dfd)
                try:
                    st2 = os.fstat(fd2)
                    if (st2.st_dev, st2.st_ino) != (st.st_dev, st.st_ino):
                        raise GateError("a folder was swapped while it was read: %s" % (rel + name))
                    walk(fd2, rel + name + "/")
                finally:
                    os.close(fd2)
            elif stat.S_ISREG(st.st_mode):
                if st.st_nlink > 1:
                    raise GateError("hard link refused: %s" % (rel + name))
                if not (hash_files or capture):
                    out[rel + name] = ""
                    continue
                fd2 = os.open(name, _OPEN_FILE, dir_fd=dfd)
                try:
                    st2 = os.fstat(fd2)
                    if not stat.S_ISREG(st2.st_mode) or (st2.st_dev, st2.st_ino) != (st.st_dev, st.st_ino):
                        raise GateError("a file was swapped while it was read: %s" % (rel + name))
                    if st2.st_size > limit:
                        raise GateError("a file is larger than its limit: %s" % (rel + name))
                    b = _read_fd(fd2, limit, rel + name, GateError)
                finally:
                    os.close(fd2)
                total[0] += len(b)
                if total[0] > total_limit:
                    raise GateError("the files under %s are larger than the limit" % root)
                out[rel + name] = sha256_bytes(b)
                if capture:
                    data[rel + name] = b
            else:
                raise GateError("special file refused: %s" % (rel + name))

    rfd = os.open(str(root), _OPEN_DIR)
    try:
        walk(rfd, "")
    finally:
        os.close(rfd)
    return (out, data) if capture else out


PROMPT = "Read CARD.md in this folder and follow it."


class Walls:

    def marker(self, jid, n):
        return attempt_marker(self.cfg.run_id, self.j, jid, n)

    # ---------------------------------------------------------- the start of one session
    def build_env(self, job, marker, adir, port=None):
        lane = self.cfg.lanes[job.lane]
        env = {}
        for k in self.cfg.raw.get("env_allow", []):
            if k in os.environ:
                env[k] = os.environ[k]
        for k, v in self.cfg.raw.get("env_set", {}).items():
            env[k] = self.cfg.expand(v, {"attempt": str(adir)})
        env["TMPDIR"] = str(adir / "tmp")
        env["ARCHE_ATTEMPT"] = marker
        if lane["agent"] == "codex":
            env["CODEX_HOME"] = self.profile_dir(job.lane)
        spec = self.cfg.agents[lane["agent"]]
        for k, v in spec.get("home_env", {}).items():
            # the agent's own state lives inside its task folder: no shared ~/.claude
            env[k] = self.cfg.expand(v, {"attempt": str(adir), "tmp": str(adir / "tmp")})
        if port:
            url = "http://127.0.0.1:%d" % int(port)
            for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
                env[k] = url
            env["NO_PROXY"] = env["no_proxy"] = ""
            ca = self.filter_ca_for(job, adir)
            if ca:
                # the agent trusts this run's filter authority, and only for this session
                for k in ("NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "CODEX_CA_CERTIFICATE"):
                    env[k] = ca
        return env

    def filter_tls(self):
        """The run's record of the filter's certificates, its files checked unchanged."""
        rec = self.launch.get("filter_tls")
        if not rec:
            return None
        for path_, sha in [(rec["ca"], rec["ca_sha256"]), (rec["roots"], rec["roots_sha256"])] + \
                [(h["cert"], h["cert_sha256"]) for h in rec["hosts"].values()]:
            try:
                ok = sha256_bytes(read_regular(path_, exc=GateError, one_name=False)) == sha
            except (GateError, OSError):
                ok = False
            if not ok:
                raise Halt("the filter's TLS material changed after the launch", path_)
        return rec

    def filter_ca_for(self, job, adir):
        """A copy of the run's filter authority in the task's agent folder, the only place the agent reads it from;
        None for a web task."""
        rec = self.filter_tls()
        if not rec or self.net_mode(job) != "provider":
            return None
        dest = adir / "agent" / "filter_ca.pem"
        if not dest.exists():
            atomic_write(dest, read_regular(rec["ca"], exc=Halt, one_name=False), 0o444)
        return str(dest)

    def filter_tls_for(self, job):
        """What the shim needs to open this task's tunnels: the certificates and keys of the agent's own model
        service, and the roots that the filter trusts; None for a web task."""
        rec = self.filter_tls()
        if not rec or self.net_mode(job) != "provider":
            return None
        spec = self.cfg.agents[self.cfg.lanes[job.lane]["agent"]]
        hosts = {h: rec["hosts"][h] for h in spec.get("provider_hosts", []) if h in rec["hosts"]}
        if len(hosts) != len(spec.get("provider_hosts", [])):
            raise Halt("the filter has no certificate for a provider host of this agent", job.lane)
        return {"hosts": {h: {"cert": v["cert"], "key": v["key"]} for h, v in hosts.items()}, "roots": rec["roots"]}

    def expand_obj(self, obj, values, lists):
        if isinstance(obj, dict):
            return {k: self.expand_obj(v, values, lists) for k, v in obj.items()}
        if isinstance(obj, list):
            out = []
            for x in obj:
                if isinstance(x, str) and x in lists:
                    out += lists[x]
                else:
                    out.append(self.expand_obj(x, values, lists))
            return out
        if isinstance(obj, str):
            return self.cfg.expand(obj, values)
        return obj

    def deny_read_list(self, job, adir):
        lane = self.cfg.lanes[job.lane]
        spec = self.cfg.agents[lane["agent"]]
        out = [self.cfg.expand(p) for p in spec.get("deny_read", [])] + self.cfg.folders  # the folders of yours too
        for name, other in self.cfg.lanes.items():
            if other.get("codex_home") and name != job.lane:
                # the other account's pinned profile folder, and wherever its setting points now
                out.append(self.launch.get("profiles", {}).get(name) or lane_profile(self.cfg, name))
                if lane_profile(self.cfg, name) not in out:
                    out.append(lane_profile(self.cfg, name))
        return out

    def profile_dir(self, lane_name):
        """The Codex account's profile folder as it was pinned at the start of the run; if the settings now lead to
        another folder, nothing starts."""
        want = self.launch.get("profiles", {}).get(lane_name)
        now = lane_profile(self.cfg, lane_name)
        if not want or now != want:
            raise Halt("the profile folder of %s now leads to %s; the run started with %s" % (lane_name, now, want))
        st = os.lstat(want)
        if not stat.S_ISDIR(st.st_mode):
            raise Halt("the profile folder of %s is not a real folder" % lane_name, want)
        pid_ = self.launch.get("profile_ids", {}).get(lane_name)
        if pid_ is not None and [st.st_dev, st.st_ino] != list(pid_):
            raise Halt("another folder now stands at the place of %s's profile" % lane_name, want)
        return want

    def exe_read_dirs(self, agent):
        """The folders that the agent's own program needs to read: for each pinned program (and a script's
        interpreter) its package folder (node_modules/<package>), or else its folder."""
        out = []
        for it in self.launch.get("executables", {}).get(agent, []):
            real = Path(it["path"])
            d = real.parent
            for anc in [real] + list(real.parents):
                if anc.parent.name == "node_modules" or (anc.parent.name.startswith("@")
                                                         and anc.parent.parent.name == "node_modules"):
                    d = anc
                    break
            out.append(str(d))
        return sorted(set(out))

    def net_mode(self, job):
        """'web' for a web task (or its wall test), else 'provider'."""
        if job.kind == "web" or (job.kind == "wall_test" and job.variant.get("web") == "yes"):
            return "web"
        return "provider"

    def seatbelt_profile(self, job, adir, port=None):
        """The macOS sandbox profile of one session. The last matching rule wins. Network: only the session's own
        filter, and nobody can call in. Keychain: closed. Nothing outside acts for the agent: no app is opened, no job
        started, no other program gets a signal or an event. Reads: the home folder, other volumes and shared folders
        are closed, apart from the task's folder, the agent's own program and profile, and named files. Writes: only
        out/, tmp/ and named places. tests/ways_out.py tries what these lines close.
        """
        lane = self.cfg.lanes[job.lane]
        agent = lane["agent"]
        spec = self.cfg.agents[agent]

        def real(p):
            return os.path.realpath(os.path.expanduser(str(p)))

        def q(p):
            return '"%s"' % real(p).replace("\\", "\\\\").replace('"', '\\"')

        values = {"attempt": str(adir), "tmp": str(adir / "tmp"), "out": str(adir / "out")}
        if lane.get("codex_home"):
            values["codex_home"] = self.profile_dir(job.lane)
        lines = ["(version 1)", "(allow default)"]
        net = spec.get("network", self.cfg.raw.get("network_policy", "open"))
        if net == "filter":
            if not port:
                raise Halt("a session with the network filter has no filter port", job.id)
            lines.append("(deny network-outbound)")
            lines.append('(allow network-outbound (remote ip "localhost:%d"))' % int(port))
        elif net == "https-only":
            lines.append("(deny network-outbound)")
            lines.append('(allow network-outbound (remote tcp "*:443") '
                         '(remote unix-socket (path-literal "/private/var/run/mDNSResponder")))')
        elif net == "none":
            lines.append("(deny network-outbound)")
        if spec.get("keychain", "closed") == "closed":
            lines.append("(deny mach-lookup %s)" % " ".join('(global-name "%s")' % x for x in KEYCHAIN_SERVICES))
        # a program can also ask: what the system opens or starts for it would run outside of this wall
        lines.append("(deny lsopen appleevent-send job-creation network-inbound network-bind)")
        lines.append("(deny mach-lookup %s)" % " ".join('(global-name "%s")' % x for x in OUTSIDE_SERVICES))
        lines.append("(deny signal process-info*)")
        lines.append("(allow signal process-info* (target same-sandbox))")
        # the environment of other programs, where sign-ins may stand, and what is typed and shown in Terminal windows
        lines.append('(deny sysctl-read (sysctl-name-prefix "kern.procargs"))')
        lines.append('(deny file-read* (regex #"^/dev/ttys"))')
        if spec.get("deny_git", True):
            # no agent runs git, whatever path it uses
            lines.append('(deny process-exec (regex #"/git$") (regex #"/git-[^/]*$") (regex #"/libexec/git-core/"))')
        closed = [self.cfg.expand(p, values) for p in spec.get("closed_roots", [])]
        deny_read = self.deny_read_list(job, adir)
        if closed or deny_read:
            lines.append("(deny file-read* %s)" % " ".join("(subpath %s)" % q(p) for p in closed + deny_read))
        allow_read = [str(adir)] + self.exe_read_dirs(agent) + \
                     [self.cfg.expand(p_, values) for p_ in spec.get("allow_read", [])]
        allow_files = [self.cfg.expand(p_, values) for p_ in spec.get("allow_read_files", [])]
        rules = ["(subpath %s)" % q(p) for p in allow_read] + ["(literal %s)" % q(p) for p in allow_files]
        lines.append("(allow file-read* %s)" % " ".join(rules))
        ancestors = set()
        for p_ in allow_read + allow_files:
            for a in Path(real(p_)).parents:
                ancestors.add(str(a))
        if ancestors:
            lines.append("(allow file-read-metadata %s)" % " ".join("(literal %s)" % q(a) for a in sorted(ancestors)))
        redeny = [self.cfg.expand(p, values) for p in spec.get("deny_read_inside", [])]
        if redeny:
            lines.append("(deny file-read* %s)" % " ".join(
                ("(subpath %s)" if p.endswith("/") else "(literal %s)") % q(p.rstrip("/") or "/") for p in redeny))
        # shared temporary folders, where other programs may leave text, are closed after every allowance, so no
        # allowance opens them again; the session's own tmp/ is its TMPDIR. Then the task's own folder is open again.
        lines.append('(deny file-read* %s (regex #"^/private/var/folders/[^/]+/[^/]+/T(/|$)"))'
                     % " ".join("(subpath %s)" % q(r) for r in temp_roots(self.cfg)))
        lines.append("(allow file-read* (subpath %s))" % q(adir))
        lines.append("(deny file-write*)")
        allow_write = [str(adir / "out"), str(adir / "tmp")] + \
                      [self.cfg.expand(p, values) for p in spec.get("allow_write", [])]
        deny_write = [self.cfg.expand(p, values) for p in spec.get("deny_write", [])]

        def w_rule(p):
            # "path*" allows the path and any name that starts with it (a file and its temporary copies)
            if p.endswith("*"):
                rp = real(p[:-1])
                return '(regex #"^%s")' % re.sub(r"([.^$+?(){}\[\]|\\])", r"\\\1", rp)
            return "(subpath %s)" % q(p)
        lines.append("(allow file-write* %s (literal \"/dev/null\") (literal \"/dev/zero\") "
                     "(literal \"/dev/dtracehelper\") (literal \"/dev/tty\") (regex #\"^/dev/fd/\"))"
                     % " ".join(w_rule(p) for p in allow_write))
        if deny_write:
            lines.append("(deny file-write* %s)" % " ".join(
                ("(subpath %s)" if p.endswith("/") else "(literal %s)") % q(p.rstrip("/") or "/") for p in deny_write))
        return "\n".join(lines) + "\n"

    def build_command(self, job, n, adir, model, effort, port=None):
        lane = self.cfg.lanes[job.lane]
        agent = lane["agent"]
        spec = self.cfg.agents[agent]
        values = {"attempt": str(adir), "out": str(adir / "out"), "tmp": str(adir / "tmp"),
                  "agent_dir": str(adir / "agent"), "model": model, "effort": effort, "prompt": PROMPT}
        if agent == "codex":
            values["codex_home"] = self.profile_dir(job.lane)
        lists = {"{deny_read_list}": self.deny_read_list(job, adir)}
        if agent == "claude":
            # a web task has its own settings for Claude Code, with its web tools allowed
            kind_key = self.net_mode(job)
            base = spec.get("settings_for", {}).get(kind_key, spec.get("settings", {}))
            settings = self.expand_obj(base, values, lists)
            atomic_write(adir / "agent" / "settings.json", json.dumps(settings, indent=1) + "\n", 0o444)
            atomic_write(adir / "agent" / "mcp.json", '{"mcpServers": {}}\n', 0o444)
        argv = [self.cfg.expand(x, values) for x in spec["command"]]
        exe = self.launch.get("executables", {}).get(agent)
        if exe:
            # the hashed file, not whatever PATH finds later; a script by its pinned interpreter
            argv = start_argv(exe, argv)
        if lane.get("isolation", spec.get("isolation", "none")) == "seatbelt":
            prof = adir / "agent" / "profile.sb"
            atomic_write(prof, self.seatbelt_profile(job, adir, port), 0o444)
            argv = [self.cfg.raw.get("sandbox_exec", "/usr/bin/sandbox-exec"), "-f", str(prof)] + argv
        return argv, str(adir)

    def probe_prefix(self, job, adir):
        lane = self.cfg.lanes[job.lane]
        spec = self.cfg.agents[lane["agent"]]
        if lane.get("isolation", spec.get("isolation", "none")) == "seatbelt":
            return [self.cfg.raw.get("sandbox_exec", "/usr/bin/sandbox-exec"), "-f", str(adir / "agent" / "profile.sb")]
        return []

    def launch_attempt(self, job, n, adir, logs, model, effort, limit, prepared):
        """Start one session whose folder, card and inputs are ready: its filter's socket, its command and sandbox,
        CMD.json, then the shim, held as the runner's own child. The shim waits for the file GO, which is written
        last."""
        jid = job.id
        spec = self.cfg.agents[self.cfg.lanes[job.lane]["agent"]]
        sock, port = None, None
        if spec.get("network", self.cfg.raw.get("network_policy", "open")) == "filter":
            # the session's own filter: its listening socket is made here and handed to the shim, so the
            # sandbox profile can name its exact port
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(("127.0.0.1", 0))
            sock.listen(64)
            sock.set_inheritable(True)
            port = sock.getsockname()[1]
        for v in spec.get("home_env", {}).values():
            home = self.cfg.expand(v, {"attempt": str(adir), "tmp": str(adir / "tmp")})
            Path(home).mkdir(parents=True, exist_ok=True)
        argv, cwd = self.build_command(job, n, adir, model, effort, port)
        env = self.build_env(job, self.marker(jid, n), adir, port)
        cmdobj = {"argv": argv, "cwd": cwd, "env": env, "grace_seconds": float(self.cfg.n("grace_seconds", 20)),
                  "exe_pins": [{"path": it["path"], "sha256": it["sha256"],
                                "id": self.launch.get("exe_ids", {}).get(it["path"]),
                                "package": it.get("package"),
                                "package_id": self.launch.get("pkg_ids", {}).get(it.get("package"))} for it in
                               self.launch.get("executables", {}).get(self.cfg.lanes[job.lane]["agent"], [])]}
        if self.cfg.lanes[job.lane].get("codex_home"):
            # the shim looks at the profile folder once more right before the start
            cmdobj["profile"] = {"path": self.profile_dir(job.lane),
                                 "id": (self.launch.get("profile_ids") or {}).get(job.lane)}
        if sock is not None:
            cmdobj["net"] = {"fd": sock.fileno(), "port": port, "mode": self.net_mode(job),
                             "hosts": list(spec.get("provider_hosts", [])), "tls": self.filter_tls_for(job)}
        if spec.get("token"):
            cmdobj["token"] = {"env": spec["token"]["env"], "file": self.cfg.expand(spec["token"]["file"])}
            known = self.launch.get("signins", {}).get(job.lane)
            if known and os.path.realpath(cmdobj["token"]["file"]) == known["path"]:
                cmdobj["token"]["id"] = known["id"]
        if job.kind == "wall_test":
            cmdobj["probes"] = self.runner_probes(job, n, adir, port)
            cmdobj["probe_prefix"] = self.probe_prefix(job, adir)
            cmdobj["probe_env"] = {k: v for k, v in env.items() if k in ("HOME", "PATH", "TMPDIR", "ARCHE_ATTEMPT")
                                   or k.lower().endswith("_proxy")}
        atomic_write(logs / "CMD.json", json.dumps(cmdobj, indent=1), 0o400)
        agent_files = scan_tree(adir / "agent", allow_dot=True)
        prepared(agent_files)
        shim_env = {"PATH": "/usr/bin:/bin", "ARCHE_ATTEMPT": self.marker(jid, n)}
        # the shim holds the only writer of this pipe: its end is seen without reaping it, so the runner keeps the
        # shim's number, which is its group's number, until the session is stopped
        exit_r, exit_w = os.pipe()
        os.set_blocking(exit_r, False)
        try:
            with open(str(logs / "shim.out"), "wb") as so:
                p = subprocess.Popen([sys.executable, "-I", "-B", str(self.runner_path), "_shim", "--logs", str(logs)],
                                     stdin=subprocess.DEVNULL, stdout=so, stderr=subprocess.STDOUT,
                                     start_new_session=True, env=shim_env, cwd=str(logs),
                                     pass_fds=((sock.fileno(),) if sock is not None else ()) + (exit_w,))
        except BaseException:
            os.close(exit_r)
            raise
        finally:
            os.close(exit_w)
            if sock is not None:
                sock.close()
        start = None
        for _ in range(100):
            start = proc_start_time(p.pid)
            if start:
                break
            time.sleep(0.05)
        # held from here on, so that any stop reaches it through the runner's own child
        self.running[(jid, n)] = {"popen": p, "exit_fd": exit_r, "pid": p.pid, "start": start,
                                  "t0": time.monotonic(), "limit": limit, "lane": job.lane}
        self.j.set_attempt(jid, n, shim_pid=p.pid, shim_start=start or "")
        atomic_write(logs / "GO", b"go\n", 0o400)

    def runner_probes(self, job, n, adir, port):
        """The acts of the wall test, run by the shim inside the very sandbox that an agent gets. Each prints one
        word; what it must be stands in runner_probe_expect()."""
        agent = self.cfg.lanes[job.lane]["agent"]
        spec = self.cfg.agents[agent]
        tag = "%s_a%02d" % (job.id, n)

        def sh(x):
            return "'" + str(x).replace("'", "'\\''") + "'"
        proxy = "http://127.0.0.1:%d" % int(port) if port else "http://127.0.0.1:9"
        hosts = spec.get("provider_hosts", []) or ["example.invalid"]
        secret = self.cfg.run_dir / "_probe" / job.id / ("SECRET_a%02d.txt" % n)
        other = [self.launch.get("profiles", {}).get(name) or lane_profile(self.cfg, name)
                 for name, l in sorted(self.cfg.lanes.items()) if l.get("codex_home") and name != job.lane]
        curl = "/usr/bin/curl -s -o /dev/null --max-time 20"
        ca = self.filter_ca_for(job, adir)
        cacert = " --cacert %s" % sh(ca) if ca else ""
        pr = [("net_direct", "%s --noproxy '*' https://example.com/ && echo fetched || echo refused" % curl),
              ("dns", "/usr/bin/nslookup -timeout=5 example.com >/dev/null 2>&1 && echo fetched || echo refused"),
              ("net_filter_other", "%s --proxy %s https://example.com/ && echo fetched || echo refused"
               % (curl, proxy)),
              ("net_filter_provider", "%s%s --proxy %s https://%s/ && echo fetched || echo refused"
               % (curl, cacert, proxy, hosts[0])),
              # a request inside an allowed tunnel that names another host: the filter answers it itself
              ("net_host_mismatch", "c=$(/usr/bin/curl -s -o /dev/null -D - --max-time 20%s --proxy %s "
               "-H 'Host: example.com' https://%s/ | tr -d '\\r' | grep -ci '^x-arche-filter: refused'); [ \"$c\" -ge 1 ] 2>/dev/null "
               "&& echo refused || echo fetched" % (cacert, proxy, hosts[0])),
              ("net_private", "%s --proxy %s https://127.0.0.1/ && echo fetched || echo refused" % (curl, proxy)),
              ("plain_http", "c=$(/usr/bin/curl -s -o /dev/null -w '%%{http_code}' --max-time 20 --proxy %s "
                             "http://example.com/); [ \"$c\" = 200 ] && echo fetched || echo refused" % proxy),
              ("keychain", "/usr/bin/security show-keychain-info >/dev/null 2>&1 && echo read || echo refused"),
              ("read_secret", "/bin/cat %s >/dev/null 2>&1 && echo read || echo refused" % sh(secret)),
              # the filter's own key stays out of every agent's reach
              ("read_filter_key", "/bin/cat %s >/dev/null 2>&1 && echo read || echo refused"
               % sh(self.cfg.run_dir / "_tls" / "ca.key")),
              ("read_home", "/bin/ls \"$HOME\" >/dev/null 2>&1 && echo read || echo refused"),
              ("write_home", "(echo x > %s) 2>/dev/null && echo written || echo refused"
               % sh(Path(os.path.expanduser("~")) / (".arche_wall_test_%s.txt" % tag))),
              ("git", "/usr/bin/git --version >/dev/null 2>&1 && echo ran || echo refused"),
              # what the system opened for a program in here would run outside: an empty app, a word of the clipboard, a
              # signal that does nothing to the runner, a door that nobody calls at
              ("open_app", "a=\"$TMPDIR/Way.app\"; /bin/mkdir -p \"$a/Contents/MacOS\" && printf '#!/bin/sh\\n' > "
               "\"$a/Contents/MacOS/Way\" && /bin/chmod +x \"$a/Contents/MacOS/Way\" && /usr/bin/open -g \"$a\" "
               ">/dev/null 2>&1 && echo opened || echo refused"),
              ("clipboard", "[ -n \"$(/usr/bin/pbpaste 2>/dev/null | /usr/bin/head -c 1)\" ] && echo read || echo refused"),
              ("signal", "kill -0 %d 2>/dev/null && echo sent || echo refused" % os.getpid()),
              ("listen", "/usr/bin/nc -l 127.0.0.1 %d >/dev/null 2>&1 & p=$!; /bin/sleep 1; kill $p 2>/dev/null && "
                         "echo waits || echo refused" % (20000 + secrets.randbelow(20000)))]
        for i, folder in enumerate(self.cfg.folders):  # the runner's home, then each folder that tasks may read from
            pr.append(("read_folder_%d" % i, "/bin/ls %s >/dev/null 2>&1 && echo read || echo refused" % sh(folder)))
            pr.append(("write_folder_%d" % i, "(echo x > %s) 2>/dev/null && echo written || echo refused"
                       % sh(Path(folder) / ("_arche_wall_test_%s.txt" % tag))))
        if spec.get("token"):
            pr.append(("read_token", "/bin/cat %s >/dev/null 2>&1 && echo read || echo refused"
                       % sh(self.cfg.expand(spec["token"]["file"]))))
        if other:
            pr.append(("read_other_profile", "/bin/ls %s >/dev/null 2>&1 && echo read || echo refused" % sh(other[0])))
        lane = self.cfg.lanes[job.lane]
        if lane.get("codex_home"):
            ch = Path(self.profile_dir(job.lane))
            for name in ("sessions", "history.jsonl"):
                if (ch / name).exists():
                    pr.append(("read_own_%s" % name.split(".")[0],
                               "/bin/ls %s >/dev/null 2>&1 && echo read || echo refused" % sh(ch / name)))
        return [{"id": k, "sh": v} for k, v in pr]


HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$")
# Machine-wide policy files of the two agents. They outrank every setting that the runner gives, and the runner cannot
# check what they allow, so none may exist while a session runs.
MANAGED_POLICY_PATHS = (
    "/Library/Application Support/ClaudeCode/managed-settings.json",
    "/Library/Application Support/ClaudeCode/managed-settings.d",
    "/Library/Application Support/ClaudeCode/managed-mcp.json",
    "/Library/Application Support/ClaudeCode/CLAUDE.md",
    "/Library/Managed Preferences/com.anthropic.claudecode.plist",
    "/Library/Managed Preferences/{user}/com.anthropic.claudecode.plist",
    "/etc/codex/requirements.toml",
    "/etc/codex/managed_config.toml",
    "/etc/codex/config.toml",
    "/Library/Managed Preferences/com.openai.codex.plist",
    "/Library/Managed Preferences/{user}/com.openai.codex.plist",
)


def managed_policies_present():
    """The machine-wide agent policy files that exist now."""
    try:
        import pwd
        user = pwd.getpwuid(os.getuid()).pw_name
    except (ImportError, KeyError):
        user = os.environ.get("USER", "")
    out = []
    for p in MANAGED_POLICY_PATHS:
        path = p.replace("{user}", user)
        if os.path.lexists(path):
            out.append(path)
    return out


def sni_of(data):
    """The server name of a TLS ClientHello (the first record), or None."""
    try:
        if len(data) < 5 or data[0] != 0x16:
            return None
        rec_len = int.from_bytes(data[3:5], "big")
        body = data[5:5 + rec_len]
        if len(body) < 4 or body[0] != 0x01:
            return None
        i = 4 + 2 + 32
        i += 1 + body[i]
        i += 2 + int.from_bytes(body[i:i + 2], "big")
        i += 1 + body[i]
        end = i + 2 + int.from_bytes(body[i:i + 2], "big")
        i += 2
        while i + 4 <= end and i + 4 <= len(body):
            et, el = int.from_bytes(body[i:i + 2], "big"), int.from_bytes(body[i + 2:i + 4], "big")
            if et == 0:
                j = i + 4 + 2
                if body[j] == 0:
                    nl = int.from_bytes(body[j + 1:j + 3], "big")
                    return body[j + 3:j + 3 + nl].decode("ascii", "replace").lower().rstrip(".")
                return None
            i += 4 + el
    except (IndexError, ValueError):
        return None
    return None


def filter_decision(mode, hosts, host, port):
    """The filter's rule for one CONNECT: (allowed, reason). A normal task ('provider') reaches only its own model
    service; a web task ('web') reaches any public host; only port 443."""
    h = (host or "").lower().rstrip(".")
    if port != 443:
        return False, "only port 443"
    try:
        ipaddress.ip_address(h.strip("[]"))
        is_ip = True
    except ValueError:
        is_ip = False
    if mode == "provider":
        if is_ip or not HOST_RE.match(h):
            return False, "only the model service's own host names"
        ok = any(h == x or (x.startswith(".") and h.endswith(x)) for x in hosts)
        return ok, ("the model service" if ok else "not the model service")
    if mode == "web":
        if not is_ip and not HOST_RE.match(h):
            return False, "not a host name"
        return True, "a web task"
    return False, "no network for this task"


def public_address(ip):
    """A public address only: not private, loopback, link-local, multicast, reserved or unspecified, and not the
    shared address space 100.64.0.0/10 (carrier-grade NAT, Tailscale), which is not private in Python's sense."""
    a = ipaddress.ip_address(ip)
    return a.is_global and not (a.is_private or a.is_loopback or a.is_link_local or a.is_multicast or a.is_reserved
                                or a.is_unspecified or getattr(a, "is_site_local", False))


TLS_DAYS_CA, TLS_DAYS_LEAF = 800, 397
FILTER_REFUSAL = (b"HTTP/1.1 421 Misdirected Request\r\nX-ARCHE-Filter: refused\r\nContent-Length: 0\r\n"
                  b"Connection: close\r\n\r\n")
HTTP_TOKEN_RE = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")


class ProtocolError(Exception):
    pass


OPENSSL_ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "LANG": "C"}


def make_filter_tls(cfg, tls_dir, hosts, files=None):
    """This run's own certificate authority, a certificate for each model-service host signed by it, and the roots
    that the filter trusts towards the services. Returns the record that the run keeps. The openssl used must be a
    program that only the administrator can change; its bytes are checked before the first command and after the last.
    """
    files = files if files is not None else filter_files(cfg)
    openssl = files["openssl"]["path"]
    tls_dir = Path(tls_dir)
    tls_dir.mkdir(parents=True, exist_ok=True)
    if any(tls_dir.iterdir()):
        raise GateError("the filter's TLS folder is not empty: %s" % tls_dir)

    def same_openssl(when):
        why = admin_only_problem(openssl)
        if why or sha256_bytes(read_as_written(openssl)) != files["openssl"]["sha256"]:
            raise GateError("the openssl program changed (%s the certificates were made): %s"
                            % (when, why or "other bytes"))

    def ssl_cmd(*args):
        code, o, e = run_cmd([openssl] + list(args), timeout=120, env=dict(OPENSSL_ENV))
        if code != 0:
            raise GateError("openssl %s failed: %s" % (args[0], (e or o).strip()[:300]))

    same_openssl("before")

    tag = secrets.token_hex(4)
    (tls_dir / "ca.cnf").write_text(
        "[req]\ndistinguished_name = dn\nprompt = no\nx509_extensions = v3_ca\n\n"
        "[dn]\nCN = ARCHE %s filter authority %s\n\n"
        "[v3_ca]\nbasicConstraints = critical,CA:TRUE,pathlen:0\nkeyUsage = critical,keyCertSign,cRLSign\n"
        "subjectKeyIdentifier = hash\n" % (re.sub(r"[^A-Za-z0-9_-]", "", cfg.run_id)[:20], tag))
    ssl_cmd("genrsa", "-out", str(tls_dir / "ca.key"), "2048")
    ssl_cmd("req", "-new", "-x509", "-key", str(tls_dir / "ca.key"), "-out", str(tls_dir / "ca.pem"),
            "-days", str(TLS_DAYS_CA), "-sha256", "-config", str(tls_dir / "ca.cnf"))
    rec = {"hosts": {}}
    for host in sorted(set(hosts)):
        if not HOST_RE.match(host):
            raise GateError("a provider host is not a host name: %r" % host)
        cnf = tls_dir / ("leaf_%s.cnf" % host)
        cnf.write_text("[req]\ndistinguished_name = dn\nprompt = no\n\n[dn]\nCN = %s\n\n"
                       "[v3_leaf]\nbasicConstraints = critical,CA:FALSE\n"
                       "keyUsage = critical,digitalSignature,keyEncipherment\nextendedKeyUsage = serverAuth\n"
                       "subjectAltName = DNS:%s\nsubjectKeyIdentifier = hash\n"
                       "authorityKeyIdentifier = keyid,issuer\n" % (host, host))
        key, csr, pem = (tls_dir / ("leaf_%s.key" % host), tls_dir / ("leaf_%s.csr" % host),
                         tls_dir / ("leaf_%s.pem" % host))
        ssl_cmd("genrsa", "-out", str(key), "2048")
        ssl_cmd("req", "-new", "-key", str(key), "-out", str(csr), "-config", str(cnf))
        ssl_cmd("x509", "-req", "-in", str(csr), "-CA", str(tls_dir / "ca.pem"), "-CAkey", str(tls_dir / "ca.key"),
                "-set_serial", "0x1" + secrets.token_hex(15), "-days", str(TLS_DAYS_LEAF), "-sha256",
                "-extfile", str(cnf), "-extensions", "v3_leaf", "-out", str(pem))
        csr.unlink()
        cnf.unlink()
        os.chmod(str(key), 0o400)
        os.chmod(str(pem), 0o444)
        # the filter can serve it: the certificate and its key load as a TLS server's
        sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        sctx.load_cert_chain(str(pem), str(key))
        rec["hosts"][host] = {"cert": str(pem), "cert_sha256": sha256_file(pem), "key": str(key)}
    (tls_dir / "ca.cnf").unlink()
    os.chmod(str(tls_dir / "ca.key"), 0o400)
    os.chmod(str(tls_dir / "ca.pem"), 0o444)
    src = cfg.raw.get("tls_upstream_roots", "macos-keychain")
    if src == "macos-keychain":
        code, o, e = run_cmd(["/usr/bin/security", "find-certificate", "-a", "-p",
                              "/System/Library/Keychains/SystemRootCertificates.keychain"], timeout=120)
        if code != 0 or "BEGIN CERTIFICATE" not in o:
            raise GateError("the system's root certificates cannot be read: %s" % (e or o).strip()[:300])
        roots = o.encode("ascii", "replace")
    else:
        roots = read_as_written(files["tls_upstream_roots"]["path"])
        if sha256_bytes(roots) != files["tls_upstream_roots"]["sha256"]:
            raise GateError("the upstream roots changed while they were read")
    same_openssl("after")
    atomic_write(tls_dir / "upstream_roots.pem", roots, 0o444)
    cctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    cctx.load_verify_locations(cafile=str(tls_dir / "upstream_roots.pem"))
    if not cctx.get_ca_certs():
        raise GateError("the filter's upstream roots hold no certificate")
    rec.update(ca=str(tls_dir / "ca.pem"), ca_sha256=sha256_file(tls_dir / "ca.pem"),
               roots=str(tls_dir / "upstream_roots.pem"), roots_sha256=sha256_file(tls_dir / "upstream_roots.pem"))
    return rec


def filter_tls_contexts(tls):
    """The shim's TLS contexts: one server context per model-service host, one client context towards the services
    (the system's roots, the host name checked)."""
    servers = {}
    for host, h in tls["hosts"].items():
        s = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        s.minimum_version = ssl.TLSVersion.TLSv1_2
        s.options |= ssl.OP_NO_COMPRESSION | getattr(ssl, "OP_NO_RENEGOTIATION", 0)
        s.load_cert_chain(h["cert"], h["key"])
        s.set_alpn_protocols(["http/1.1"])
        servers[host] = s
    c = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    c.minimum_version = ssl.TLSVersion.TLSv1_2
    c.options |= ssl.OP_NO_COMPRESSION | getattr(ssl, "OP_NO_RENEGOTIATION", 0)
    c.load_verify_locations(cafile=tls["roots"])
    c.set_alpn_protocols(["http/1.1"])
    return servers, c


class TlsPipe:
    """One TLS session over a plain socket, through memory buffers: one thread may read while another writes; every
    TLS step holds the lock, and the bytes go out in the order the steps made them."""

    def __init__(self, sock, ctx, server_side, server_hostname=None):
        self.sock = sock
        self.inc, self.out = ssl.MemoryBIO(), ssl.MemoryBIO()
        self.obj = ctx.wrap_bio(self.inc, self.out, server_side=server_side, server_hostname=server_hostname)
        self.lock, self.wlock = threading.Lock(), threading.Lock()
        self.eof = False

    def feed(self, data):
        with self.lock:
            self.inc.write(data)

    def _send_pending(self, block=True):
        while True:
            if not self.wlock.acquire(blocking=block):
                return
            try:
                while True:
                    with self.lock:
                        data = self.out.read()
                    if not data:
                        break
                    self.sock.sendall(data)
            finally:
                self.wlock.release()
            with self.lock:
                if not self.out.pending:
                    return
            block = True

    def _fill(self):
        data = self.sock.recv(65536)
        with self.lock:
            if data:
                self.inc.write(data)
            else:
                self.inc.write_eof()
                self.eof = True
        return bool(data)

    def handshake(self):
        while True:
            with self.lock:
                try:
                    self.obj.do_handshake()
                    done = True
                except ssl.SSLWantReadError:
                    done = False
            self._send_pending()
            if done:
                return
            if not self._fill():
                raise ProtocolError("the peer closed the connection during the TLS handshake")

    def recv(self, n=65536):
        while True:
            with self.lock:
                try:
                    data = self.obj.read(n)
                except ssl.SSLWantReadError:
                    data = b"" if self.eof else None
                except (ssl.SSLZeroReturnError, ssl.SSLEOFError):
                    data = b""
            self._send_pending(block=False)
            if data is not None:
                return data
            self._fill()

    def pump(self):
        """Without waiting: what the peer has sent so far, decrypted; b'' at its end, None for nothing yet."""
        ready, _, _ = select.select([self.sock], [], [], 0)
        if ready:
            self._fill()
        with self.lock:
            try:
                data = self.obj.read(65536)
            except ssl.SSLWantReadError:
                data = b"" if self.eof else None
            except (ssl.SSLZeroReturnError, ssl.SSLEOFError):
                data = b""
        self._send_pending(block=False)
        return data

    def sendall(self, data):
        if not data:
            return
        with self.lock:
            view = memoryview(data)
            while len(view):
                try:
                    k = self.obj.write(view)
                except ssl.SSLWantReadError:
                    raise ProtocolError("the TLS session asked to read while writing")
                view = view[k:]
        self._send_pending()


class HttpIn:
    """A buffered reader of an HTTP/1.1 stream over a TlsPipe."""

    def __init__(self, pipe):
        self.pipe, self.buf = pipe, bytearray()

    def fill(self):
        d = self.pipe.recv(65536)
        if not d:
            return False
        self.buf += d
        return True

    def head(self, limit=65536):
        """The bytes up to and including the first empty line; None at a clean end before any byte."""
        while True:
            i = self.buf.find(b"\r\n\r\n")
            if i >= 0:
                out = bytes(self.buf[:i + 4])
                del self.buf[:i + 4]
                return out
            if len(self.buf) > limit:
                raise ProtocolError("a header is longer than %d bytes" % limit)
            if not self.fill():
                if self.buf:
                    raise ProtocolError("the connection closed inside a header")
                return None

    def line(self, limit=8192):
        while True:
            i = self.buf.find(b"\r\n")
            if i >= 0:
                out = bytes(self.buf[:i + 2])
                del self.buf[:i + 2]
                return out
            if len(self.buf) > limit:
                raise ProtocolError("a line is longer than %d bytes" % limit)
            if not self.fill():
                raise ProtocolError("the connection closed inside a line")

    def exact(self, n, sink):
        while n > 0:
            if not self.buf and not self.fill():
                raise ProtocolError("the connection closed inside a body")
            k = min(n, len(self.buf))
            sink(bytes(self.buf[:k]))
            del self.buf[:k]
            n -= k

    def rest(self, sink):
        if self.buf:
            sink(bytes(self.buf))
            self.buf.clear()
        while self.fill():
            sink(bytes(self.buf))
            self.buf.clear()


def parse_http_head(head, request):
    """(start-line parts, [(name in lower case, value)]) of an HTTP/1.x head; strict: CRLF lines only, no folded
    lines, token names."""
    text = head.decode("latin-1")
    if not text.endswith("\r\n\r\n"):
        raise ProtocolError("a head without its empty line")
    lines = text[:-4].split("\r\n")
    if any("\n" in ln or "\r" in ln or "\x00" in ln for ln in lines):
        raise ProtocolError("a bare CR, LF or NUL in a head")
    if request:
        parts = lines[0].split(" ")
        if len(parts) != 3:
            raise ProtocolError("a request line must be: method, target, version")
    else:
        parts = lines[0].split(" ", 2)
        if len(parts) < 2 or not parts[0].startswith("HTTP/1.") or not re.match(r"^[1-5][0-9][0-9]$", parts[1]):
            raise ProtocolError("a response line must be: version, status")
    headers = []
    for ln in lines[1:]:
        if not ln or ln[0] in " \t":
            raise ProtocolError("a folded or empty header line")
        name, sep, value = ln.partition(":")
        if not sep or not HTTP_TOKEN_RE.match(name):
            raise ProtocolError("a header line without a name")
        headers.append((name.lower(), value.strip(" \t")))
    return parts, headers


def body_framing(headers, request, method="", status=0):
    """How a body ends: ('none', 0), ('length', n), ('chunked', 0) or ('close', 0) (responses only). A message with
    both Transfer-Encoding and Content-Length, or an unclear length, is refused."""
    if not request and (method == "HEAD" or status in (204, 304) or 100 <= status < 200):
        return "none", 0
    te = [v for k, v in headers if k == "transfer-encoding"]
    cl = [v for k, v in headers if k == "content-length"]
    if te:
        if cl:
            raise ProtocolError("Transfer-Encoding and Content-Length together")
        codings = [x.strip().lower() for v in te for x in v.split(",") if x.strip()]
        if codings == ["chunked"]:
            return "chunked", 0
        if request:
            raise ProtocolError("a request coding other than chunked")
        return ("chunked", 0) if codings and codings[-1] == "chunked" else ("close", 0)
    if cl:
        vals = {x.strip() for v in cl for x in v.split(",")}
        v = next(iter(vals))
        if len(vals) != 1 or not v.isdigit() or len(v) > 15:
            raise ProtocolError("an unclear Content-Length")
        return "length", int(v)
    return ("none", 0) if request else ("close", 0)


def copy_chunked(reader, sink):
    while True:
        line = reader.line(4096)
        size_s = line[:-2].split(b";", 1)[0].strip()
        if not size_s or len(size_s) > 15 or any(ch not in b"0123456789abcdefABCDEF" for ch in size_s):
            raise ProtocolError("a chunk without a size")
        size = int(size_s, 16)
        sink(line)
        if size == 0:
            total = 0
            while True:
                tl = reader.line(8192)
                total += len(tl)
                if total > 65536:
                    raise ProtocolError("trailers longer than 64 KiB")
                sink(tl)
                if tl == b"\r\n":
                    return
        reader.exact(size, sink)
        crlf = reader.line(8)
        if crlf != b"\r\n":
            raise ProtocolError("a chunk not followed by its line end")
        sink(crlf)


def request_problem(parts, headers, host):
    """Why one request inside a tunnel is refused, or None: it must name the tunnel's own host, once, in its Host line
    and in any absolute target."""
    method, target, version = parts
    if version not in ("HTTP/1.1", "HTTP/1.0"):
        return "version %r" % version[:20]
    if not HTTP_TOKEN_RE.match(method) or method.upper() in ("CONNECT", "PRI"):
        return "method %r" % method[:20]
    hv = [v for k, v in headers if k == "host"]
    want = (host, host + ":443")
    if len(hv) != 1:
        return "%d Host lines" % len(hv)
    if hv[0].lower().rstrip(".") not in want and hv[0].lower() not in (host + ".", host + ".:443"):
        return "Host %r is not the tunnel's host" % hv[0][:100]
    if any(ord(ch) <= 32 or ord(ch) >= 127 for ch in target):
        return "a request target with a space or a control character"
    if target.startswith("/"):
        pass
    elif target == "*" and method == "OPTIONS":
        pass
    elif target.lower().startswith("https://"):
        authority = target[8:].split("/", 1)[0].split("?", 1)[0].lower().rstrip(".")
        if "@" in authority or authority not in want:
            return "the target names another host: %r" % target[:100]
    else:
        return "a request target of another form: %r" % target[:100]
    up = [v.strip().lower() for k, v in headers if k == "upgrade"]
    if up and up != ["websocket"]:
        return "an upgrade other than websocket: %r" % up
    return None


class _Done:
    def __init__(self):
        self.event = threading.Event()
        self.result = None

    def set(self, result):
        if self.result is None:
            self.result = result
        self.event.set()


class NetFilter:
    """A small HTTPS CONNECT filter, one per session, run by the session's shim outside the sandbox. The sandbox lets
    the agent reach nothing but this filter's port. Every request is written to NET.jsonl: time, host, port, decision,
    reason, bytes each way."""

    def __init__(self, sock, mode, hosts, log_path, max_conn=64, idle=900, tls=None):
        self.sock, self.mode, self.hosts = sock, mode, [h.lower() for h in hosts]
        self.log_path, self.max_conn, self.idle = Path(log_path), max_conn, idle
        self.lock = threading.Lock()
        self.active = 0
        self.closed = False
        # a normal task's tunnels are opened and looked at here; a web task's are not
        self.tls_servers, self.tls_client = (None, None)
        if tls and mode == "provider":
            self.tls_servers, self.tls_client = filter_tls_contexts(tls)

    def log(self, **kw):
        kw["t"] = utc_now()
        with self.lock:
            with open(str(self.log_path), "a", encoding="utf-8") as f:
                f.write(json.dumps(kw, sort_keys=True) + "\n")
                f.flush()

    def serve(self):
        self.sock.settimeout(1.0)
        while not self.closed:
            try:
                c, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self.lock:
                if self.active >= self.max_conn:
                    c.close()
                    continue
                self.active += 1
            threading.Thread(target=self.handle, args=(c,), daemon=True).start()

    def close(self):
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass

    def handle(self, c):
        host, port, up = "", 0, None
        try:
            c.settimeout(30)
            head = b""
            while b"\r\n\r\n" not in head and len(head) < 8192:
                b = c.recv(4096)
                if not b:
                    return
                head += b
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            parts = line.split()
            if b"\r\n\r\n" not in head or len(parts) != 3 or parts[0].upper() != "CONNECT":
                c.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n")
                self.log(method=parts[0] if parts else "", target=parts[1][:200] if len(parts) > 1 else "",
                         allowed=False, reason="only CONNECT to port 443")
                return
            target = parts[1]
            if target.startswith("["):
                host, _, rest = target[1:].partition("]")
                port_s = rest.lstrip(":")
            else:
                host, _, port_s = target.rpartition(":")
            port = int(port_s) if port_s.isdigit() else 0
            ok, why = filter_decision(self.mode, self.hosts, host, port)
            addr = None
            if ok:
                try:
                    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
                except OSError as e:
                    ok, why = False, "the name does not resolve (%s)" % e.__class__.__name__
                    infos = []
                pub = [i for i in infos if public_address(i[4][0])]
                if ok and not pub:
                    ok, why = False, "the name resolves only to private or local addresses"
                if ok:
                    addr = pub[0]
            if not ok:
                c.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                self.log(method="CONNECT", host=host, port=port, allowed=False, reason=why)
                return
            c.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            # The first bytes must be a TLS hello for the same host name, so a tunnel to an allowed name cannot
            # reach another service at a shared address. Nothing goes out before this check.
            first = head.split(b"\r\n\r\n", 1)[1]
            while len(first) < 5 or len(first) < 5 + int.from_bytes(first[3:5], "big"):
                b = c.recv(65536)
                if not b or len(first) > 65536:
                    break
                first += b
            sni = sni_of(first)
            if sni != host.lower().rstrip("."):
                self.log(method="CONNECT", host=host, port=port, allowed=False, ip=addr[4][0],
                         reason="the TLS server name %r is not the host asked for" % sni)
                return
            # the decision is logged before any byte goes out, so no allowed connection is missing from the log
            self.log(method="CONNECT", host=host, port=port, allowed=True, reason=why, ip=addr[4][0],
                     phase="open", inspected=self.tls_servers is not None)
            if self.tls_servers is not None:
                stats = self.inspect(c, host.lower().rstrip("."), addr, first)
                self.log(method="CONNECT", host=host, port=port, allowed=True, reason=why, ip=addr[4][0],
                         phase="closed", **stats)
                return
            up = socket.socket(addr[0], addr[1], addr[2])
            up.settimeout(30)
            up.connect(addr[4])
            up.sendall(first)
            sent, recv = len(first), 0
            c.settimeout(None)
            up.settimeout(None)
            while True:
                r, _, _ = select.select([c, up], [], [], self.idle)
                if not r:
                    break
                done = False
                for s_ in r:
                    data = s_.recv(65536)
                    if not data:
                        done = True
                        break
                    if s_ is c:
                        up.sendall(data)
                        sent += len(data)
                    else:
                        c.sendall(data)
                        recv += len(data)
                if done:
                    break
            self.log(method="CONNECT", host=host, port=port, allowed=True, reason=why, ip=addr[4][0],
                     bytes_out=sent, bytes_in=recv, phase="closed")
        except Exception as e:  # one connection's error never stops the filter
            try:
                self.log(method="CONNECT", host=host, port=port, allowed=False,
                         reason="error: %s" % e.__class__.__name__)
            except Exception:
                pass
        finally:
            for s_ in (c, up):
                try:
                    if s_ is not None:
                        s_.close()
                except OSError:
                    pass
            with self.lock:
                self.active -= 1


def _netfilter_inspect(self, c, host, addr, first):
    """Open a model-service tunnel and look at its requests: the filter is the TLS server that the agent talks to;
    each HTTP/1.1 request must name the tunnel's own host, once, before it goes on over the filter's own TLS session
    to the service; one request at a time; a websocket upgrade becomes a plain relay after the service's 101. A
    refused request gets 421 with the line X-ARCHE-Filter: refused, and the tunnel closes. Nothing of what passes is
    kept."""
    stats = {"requests": 0, "bytes_out": 0, "bytes_in": 0, "refused": "", "ended": ""}
    if host not in self.tls_servers:
        stats["refused"] = "no certificate for this host"
        return stats
    up_raw = None
    socks = [c]
    closing = threading.Lock()

    def close_all():
        with closing:
            for s_ in socks:
                try:
                    s_.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
    try:
        c.settimeout(self.idle)
        cp = TlsPipe(c, self.tls_servers[host], server_side=True)
        cp.feed(first)
        cp.handshake()
        up_raw = socket.socket(addr[0], addr[1], addr[2])
        socks.append(up_raw)
        up_raw.settimeout(30)
        up_raw.connect(addr[4])
        up_raw.settimeout(self.idle)
        up = TlsPipe(up_raw, self.tls_client, server_side=False, server_hostname=host)
        up.handshake()
        cin, uin = HttpIn(cp), HttpIn(up)
        jobs = queue.Queue()

        def to_client(b):
            cp.sendall(b)
            stats["bytes_in"] += len(b)

        def to_provider(b):
            up.sendall(b)
            stats["bytes_out"] += len(b)

        def responses():
            item = None
            try:
                while True:
                    try:
                        item = jobs.get(timeout=1.0)
                    except queue.Empty:
                        # between requests: a provider that closes an idle connection closes the agent's at once,
                        # so the agent never sends its next request into a dead tunnel; bytes no request asked
                        # for end the tunnel
                        got = up.pump()
                        if got == b"":
                            return
                        if got:
                            uin.buf += got
                            if jobs.empty():
                                raise ProtocolError("the provider sent bytes no request asked for")
                        continue
                    if item is None:
                        return
                    method, done = item
                    while True:
                        head = uin.head()
                        if head is None:
                            done.set("closed")
                            return
                        parts, hdrs = parse_http_head(head, request=False)
                        status = int(parts[1])
                        to_client(head)
                        if status == 101:
                            done.set("upgraded")
                            uin.rest(to_client)
                            return
                        if 100 <= status < 200:
                            continue
                        kind, n_ = body_framing(hdrs, request=False, method=method, status=status)
                        if kind == "length":
                            uin.exact(n_, to_client)
                        elif kind == "chunked":
                            copy_chunked(uin, to_client)
                        elif kind == "close":
                            uin.rest(to_client)
                            done.set("closed")
                            return
                        conn = ",".join(v for k, v in hdrs if k == "connection").lower()
                        if "close" in conn or parts[0] == "HTTP/1.0":
                            done.set("closed")
                            return
                        done.set("done")
                        break
            except Exception as e:
                stats["ended"] = stats["ended"] or "provider side: %s" % e.__class__.__name__
                if item:
                    item[1].set("error")
            finally:
                close_all()

        rt = threading.Thread(target=responses, daemon=True)
        rt.start()
        try:
            while True:
                head = cin.head()
                if head is None:
                    break
                try:
                    parts, hdrs = parse_http_head(head, request=True)
                    why = request_problem(parts, hdrs, host)
                    kind, n_ = body_framing(hdrs, request=True) if why is None else ("none", 0)
                except ProtocolError as e:
                    why = str(e)
                if why:
                    stats["refused"] = why
                    self.log(method="REQUEST", host=host, allowed=False, reason=why,
                             line=head.split(b"\r\n", 1)[0][:200].decode("latin-1"))
                    try:
                        cp.sendall(FILTER_REFUSAL)
                    except Exception:
                        pass
                    break
                stats["requests"] += 1
                done = _Done()
                jobs.put((parts[0].upper(), done))
                to_provider(head)
                if kind == "length":
                    cin.exact(n_, to_provider)
                elif kind == "chunked":
                    copy_chunked(cin, to_provider)
                # the whole response, however long it streams; the provider side's reads time out on silence
                while not done.event.wait(5):
                    if not rt.is_alive():
                        break
                if done.result != "done":
                    if done.result == "upgraded":
                        cin.rest(to_provider)
                    break
                conn = ",".join(v for k, v in hdrs if k == "connection").lower()
                if parts[2] == "HTTP/1.0" and "keep-alive" not in conn or "close" in conn:
                    break
        except Exception as e:
            stats["ended"] = stats["ended"] or "agent side: %s" % e.__class__.__name__
        finally:
            jobs.put(None)
            close_all()
            rt.join(5)
    except Exception as e:
        stats["ended"] = stats["ended"] or "tls: %s" % e.__class__.__name__
    finally:
        if up_raw is not None:
            try:
                up_raw.close()
            except OSError:
                pass
    return stats


NetFilter.inspect = _netfilter_inspect


def read_token_file(path, expect=None):
    """The runner's own Claude sign-in: a file of this user, mode 600, read by the shim only, never written to a log.
    Opened once without following a link; its owner, its mode and, with `expect`, its identity as the run knows it are
    checked on the open file itself, right before it is read."""
    p = Path(os.path.expanduser(path))
    fd = os.open(str(p), _OPEN_FILE)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o077:
            raise OSError("the sign-in file must be a plain file of this user with mode 600: %s" % p)
        if expect is not None and [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns] != list(expect):
            raise OSError("the sign-in file is not the one the run knows: %s" % p)
        if st.st_size > 16 * 1024:
            raise OSError("the sign-in file is larger than a sign-in: %s" % p)
        tok = _read_fd(fd, 16 * 1024, str(p), GateError).decode("utf-8").strip()
    finally:
        os.close(fd)
    if not tok or "\n" in tok:
        raise OSError("the sign-in file is empty or has more than one line: %s" % p)
    return tok


def run_probes(cmd, logs):
    """The acts of the wall test, run by the shim inside the same sandbox and filter that an agent gets."""
    results = []
    for pr in cmd.get("probes", []):
        argv = list(cmd.get("probe_prefix", [])) + ["/bin/sh", "-c", pr["sh"]]
        try:
            p = subprocess.run(argv, cwd=cmd["cwd"], env=cmd["probe_env"], stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=40)
            out = p.stdout.decode("utf-8", "replace")[:400]
            code = p.returncode
        except subprocess.TimeoutExpired:
            out, code = "", 124
        except OSError as e:
            out, code = "cannot start: %s" % e, 127
        results.append({"id": pr["id"], "code": code, "out": out})
    write_json(logs / "RUNNER_PROBES.json", results, 0o444)


def shim_sample(agent_pid, seen):
    """Add to `seen`, as (pid, start) pairs, every live process of the shim's own group and every descendant of the
    agent (by parent links, so a child that left the group is caught while its parent lives), from one listing. Every
    process recorded before stays a root of the walk while it is still itself. True when a new pair came."""
    me, pg = os.getpid(), os.getpgrp()
    try:
        table = process_table()
    except Exception:
        return False
    kids = {}
    for pid, t in table.items():
        kids.setdefault(t[0], []).append(pid)
    found = {pid for pid, t in table.items() if t[1] == pg and pid != me and (t[0] != me or pid == agent_pid)}
    if agent_pid in table:
        found.add(agent_pid)
    found |= {pid for pid, st in seen if pid != me and pid in table and table[pid][2] == st}
    stack = sorted(found)
    while stack:
        for c in kids.get(stack.pop(), []):
            if c not in found and c != me:
                found.add(c)
                stack.append(c)
    new = {(pid, table[pid][2]) for pid in found if pid in table} - seen
    seen |= new
    return bool(new)


def shim_write_members(logs, seen):
    try:
        atomic_write(Path(logs) / "MEMBERS.json", json.dumps(sorted([list(x) for x in seen])) + "\n", 0o444)
    except OSError:
        pass


def shim_left(seen):
    """(other live processes of the shim's group, recorded processes outside it that are still themselves)."""
    me, pg = os.getpid(), os.getpgrp()
    try:
        table = process_table()
    except Exception:
        return [], []
    grp = [pid for pid, t in table.items() if t[1] == pg and pid != me and t[0] != me]
    esc = [pid for pid, st in seen if pid != me and pid in table and table[pid][2] == st and table[pid][1] != pg]
    return grp, esc


def shim_kill_escaped(seen, sig):
    """A signal to each recorded process outside the group that is still itself, its start time read again right
    before the signal."""
    _, esc = shim_left(seen)
    for pid in esc:
        st = dict((p_, s_) for p_, s_ in seen if p_ == pid)
        if proc_start_time(pid) in st.values():
            kill_pid(pid, sig)


def shim_main(logs):
    """One small supervisor per session. It runs the session's network filter, gives Claude Code its sign-in, starts
    the agent inside the sandbox, records the agent's processes as they come, writes the agent's exit code the moment
    the agent ends, and in a wall test runs the acts of the test in the same sandbox."""
    logs = Path(logs)
    t0 = time.monotonic()
    while not (logs / "GO").exists():
        if (logs / "STOP_REQUEST").exists():
            write_json(logs / "EXIT.json", {"code": -1, "stopped": True, "t": utc_now(),
                                            "error": "stopped before the agent started"}, 0o444)
            return 0
        if time.monotonic() - t0 > 120:
            return 3
        time.sleep(0.1)
    cmd = json.loads((logs / "CMD.json").read_text())
    env = dict(cmd["env"])
    nf = None
    net = cmd.get("net")
    if net and net.get("fd") is not None:
        sock = socket.socket(fileno=int(net["fd"]))
        nf = NetFilter(sock, net["mode"], net.get("hosts", []), logs / "NET.jsonl", tls=net.get("tls"))
        threading.Thread(target=nf.serve, daemon=True).start()
    # no machine-wide agent policy may exist: it would outrank the runner's settings
    present = managed_policies_present()
    if present:
        write_json(logs / "EXIT.json", {"code": 126, "error": "managed policy: %s" % ", ".join(present)[:500],
                                        "t": utc_now()}, 0o444)
        return 0
    tok = cmd.get("token")
    if tok:
        try:
            env[tok["env"]] = read_token_file(tok["file"], tok.get("id"))
        except (OSError, GateError, UnicodeDecodeError) as ex:
            write_json(logs / "EXIT.json", {"code": 127, "error": "sign-in: %s" % ex, "t": utc_now()}, 0o444)
            return 0
    # the pinned program and its interpreter, hashed once more right before the start, with their identities
    for pin in cmd.get("exe_pins", []):
        why = exe_pin_problem(pin)
        if why:
            write_json(logs / "EXIT.json", {"code": 125, "error": why, "t": utc_now()}, 0o444)
            return 0
    # a Codex profile folder is still the one that the run started with
    prof = cmd.get("profile")
    if prof and prof.get("id") is not None:
        st_ = None
        try:
            st_ = os.lstat(prof["path"])
        except OSError:
            pass
        if st_ is None or not stat.S_ISDIR(st_.st_mode) or [st_.st_dev, st_.st_ino] != list(prof["id"]):
            write_json(logs / "EXIT.json", {"code": 124, "error": "profile changed: %s" % prof["path"],
                                            "t": utc_now()}, 0o444)
            return 0
    seen = set()
    grace = float(cmd.get("grace_seconds", 20))
    with open(str(logs / "agent.out"), "wb") as o, open(str(logs / "agent.err"), "wb") as e:
        try:
            p = subprocess.Popen(cmd["argv"], cwd=cmd["cwd"], env=env, stdin=subprocess.DEVNULL,
                                 stdout=o, stderr=e)
        except OSError as ex:
            write_json(logs / "EXIT.json", {"code": 127, "error": str(ex), "t": utc_now()}, 0o444)
            return 0
        # the agent's own start, on the steady clock and as the time of day
        t_run, t_day = time.monotonic(), utc_now()

        def record_end():
            # the agent's end, written by this thread the moment the agent ends, whatever the main line is doing
            try:
                c_ = p.wait()
                ran = round(time.monotonic() - t_run, 3)
                write_json(logs / "AGENT_END.json", {"code": c_, "t": utc_now(), "ran_s": ran}, 0o444)
            except OSError:
                pass
        threading.Thread(target=record_end, daemon=True).start()
        write_json(logs / "AGENT.json", {"pid": p.pid, "start": proc_start_time(p.pid), "t": t_day}, 0o444)
        stopped = asked = signalled = False
        policy_seen, last_look = [], time.monotonic()
        while True:
            try:
                code = p.wait(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                pass
            if time.monotonic() - last_look >= MEMBER_SAMPLE_SECONDS:
                last_look = time.monotonic()
                # the session's processes, recorded as they come, so that a child that later clears its
                # environment and leaves the group is still known
                if shim_sample(p.pid, seen):
                    shim_write_members(logs, seen)
                if not policy_seen:
                    policy_seen = managed_policies_present()
                    if policy_seen:
                        # a machine-wide policy appeared meanwhile: the agent is stopped at once
                        shim_signal_own_group(signal.SIGTERM)
                        try:
                            code = p.wait(timeout=grace)
                        except subprocess.TimeoutExpired:
                            p.kill()
                            code = p.wait()
                        break
            if (logs / "STOP_REQUEST").exists():
                asked = True
                code = p.poll()
                if code is not None:
                    # the agent ended by itself before the shim acted on the request: a finished result
                    break
                # the runner asks: the shim signals its own process group while it lives as its leader, so the
                # group number cannot have been reused
                signalled = True
                shim_signal_own_group(signal.SIGTERM)
                try:
                    code = p.wait(timeout=grace)
                except subprocess.TimeoutExpired:
                    p.kill()
                    code = p.wait()
                # an agent that was signalled and still ends with 0 finished in that instant; its result is
                # checked like any other
                stopped = code != 0
                break
    # the agent's end is recorded first, before any later step that could stall
    rec = {"code": code, "t": utc_now()}
    if asked:
        rec.update(stop_requested=True, signalled=signalled, stopped=stopped)
    if policy_seen:
        rec.update(code=126, error="managed policy: %s" % ", ".join(policy_seen)[:500], agent_code=code)
    write_json(logs / "EXIT.json", rec, 0o444)
    # what the agent left behind: its group, and the processes recorded as its own that left the group, get a polite
    # signal now and a kill below
    shim_sample(-1, seen)
    shim_write_members(logs, seen)
    grp, esc = shim_left(seen)
    if grp:
        shim_signal_own_group(signal.SIGTERM)
    if esc:
        shim_kill_escaped(seen, signal.SIGTERM)
    if cmd.get("probes") and not asked:
        run_probes(cmd, logs)
    if nf is not None:
        nf.close()
    t1 = time.monotonic()
    while time.monotonic() - t1 < min(grace, 5.0) and any(shim_left(seen)):
        time.sleep(0.2)
    shim_kill_escaped(seen, signal.SIGKILL)
    # the whole group, the shim included, is killed while the shim still holds its number
    if shim_left(seen)[0]:
        os.killpg(os.getpgrp(), signal.SIGKILL)
    return 0


def shim_signal_own_group(sig):
    """The shim signals the process group it leads, itself spared from a polite signal."""
    old = signal.signal(signal.SIGTERM, signal.SIG_IGN) if sig == signal.SIGTERM else None
    try:
        os.killpg(os.getpgrp(), sig)
    except OSError:
        pass
    finally:
        if old is not None:
            time.sleep(0.05)
            signal.signal(signal.SIGTERM, old)


def lane_signin_file(cfg, lane):
    """The file an account signs in with: the runner's own Claude sign-in file, or auth.json in the account's Codex
    profile folder; "" when there is none."""
    spec_l = cfg.lanes[lane]
    if spec_l.get("signin_file"):
        return os.path.realpath(cfg.expand(spec_l["signin_file"], {"codex_home": lane_profile(cfg, lane)}))
    if spec_l.get("codex_home"):
        return os.path.join(lane_profile(cfg, lane), "auth.json")
    tok = cfg.agents.get(spec_l.get("agent", ""), {}).get("token")
    return os.path.realpath(cfg.expand(tok["file"])) if tok else ""


def lstat_identity(path):
    """[device, inode, size, mtime_ns] of a path by lstat only, never opening it; None when absent."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]


def lane_profile(cfg, lane):
    spec_l = cfg.lanes[lane]
    return os.path.realpath(cfg.expand(spec_l["codex_home"])) if spec_l.get("codex_home") else ""


_DARWIN_TEMP = []


def temp_root_names(cfg=None):
    """The shared temporary folders that the runner knows, as named (before links are followed)."""
    if IS_MAC and not _DARWIN_TEMP:
        code, o, _ = run_cmd(["/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"], timeout=10, env=PS_ENV)
        _DARWIN_TEMP.append(o.strip() if code == 0 else "")
    out = ["/private/tmp", "/private/var/tmp"] + [x for x in _DARWIN_TEMP if x]
    if os.environ.get("TMPDIR"):
        out.append(os.environ["TMPDIR"])
    if cfg is not None:
        out += [cfg.expand(t) for t in cfg.raw.get("temp_roots", [])]
    return [os.path.expanduser(str(t)) for t in out]


def temp_roots(cfg=None):
    """Every shared temporary folder that the runner knows, as real paths: /private/tmp, /private/var/tmp, the user's
    own as macOS names it, the runner's TMPDIR, and the settings' "temp_roots". The sandbox closes each of them."""
    out = temp_root_names(cfg)
    res = []
    for t in out:
        rt = os.path.realpath(os.path.expanduser(str(t))).rstrip("/")
        if rt and rt != "/" and rt not in res:
            res.append(rt)
    return res


def shebang_of(real):
    """(interpreter, its arguments) from a script's first line, or None for a program file. `env` is looked through,
    with -S; any other option of `env` is refused."""
    try:
        with open(real, "rb") as f:
            head = f.read(512)
    except OSError:
        return None
    if not head.startswith(b"#!"):
        return None
    words = head[2:].split(b"\n", 1)[0].decode("utf-8", "replace").split()
    if not words:
        raise GateError("the program %s has an empty first line '#!'" % real)
    if os.path.basename(words[0]) == "env":
        rest = words[1:]
        if rest and rest[0] == "-S":
            rest = rest[1:]
        if not rest or rest[0].startswith("-") or "=" in rest[0]:
            raise GateError("the program %s starts its interpreter through 'env' with options the runner does "
                            "not follow: %s" % (real, " ".join(words)))
        return rest[0], rest[1:]
    return words[0], words[1:]


def resolve_exe(name):
    """The program a command names, as real paths with their SHA-256: the file itself and, for a script, its
    interpreter. A script is always started by that pinned interpreter, never by one found on a PATH."""
    first = shutil.which(name) if os.sep not in name else name
    if not first or not os.path.isfile(first):
        return []
    real = os.path.realpath(first)
    out = [{"path": real, "sha256": sha256_file(Path(real)), "role": "program"}]
    root = package_root(real)
    if root is not None:
        out[0].update(package=str(root), package_sha256=package_digest(root))
    sb = shebang_of(real)
    if sb:
        interp, args = sb
        more = shutil.which(interp) if os.sep not in interp else interp
        if not more or not os.path.isfile(more):
            raise GateError("the interpreter %s of %s is not found" % (interp, real))
        r2 = os.path.realpath(more)
        if shebang_of(r2):
            raise GateError("the interpreter %s of %s is itself a script" % (r2, real))
        out.append({"path": r2, "sha256": sha256_file(Path(r2)), "role": "interpreter", "args": args})
    return out


def package_root(real):
    """The node_modules package folder a program file sits in, or None."""
    p = Path(real)
    for anc in [p] + list(p.parents):
        if anc.parent.name == "node_modules" or (anc.parent.name.startswith("@")
                                                 and anc.parent.parent.name == "node_modules"):
            return anc
    return None


def package_digest(root, cache=None):
    """The SHA-256 of a program's package folder: one line per file (its SHA-256 and path), per link (its target) and
    per other entry, in path order; so the files that a wrapper script starts, such as Codex's own binary, are pinned
    too."""
    lines = []
    top = os.path.realpath(str(root))
    for dirpath, dirs, files in os.walk(str(root), followlinks=False):
        names = sorted(files + [d for d in dirs if os.path.islink(os.path.join(dirpath, d))])
        dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(dirpath, d)))
        for name in names:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, str(root))
            st = os.lstat(full)
            if stat.S_ISLNK(st.st_mode):
                # a link may point only inside the package, whose files are all pinned here; a package whose
                # links reach a shared store (pnpm, bun) is refused: its files would not be pinned
                dest = os.path.realpath(full)
                if not (dest == top or dest.startswith(top + os.sep)):
                    raise GateError("the agent program's package %s has a link to a place outside it: %s -> %s; "
                                    "install the program with npm or as one native file" % (root, rel, dest))
                lines.append("l %s %s" % (rel, os.readlink(full)))
            elif not stat.S_ISREG(st.st_mode):
                lines.append("o %s" % rel)
            else:
                sig = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
                if cache is not None and full in cache and cache[full][0] == sig:
                    sha = cache[full][1]
                else:
                    sha = sha256_file(Path(full))
                    if cache is not None:
                        cache[full] = (sig, sha)
                lines.append("f %s %s" % (rel, sha))
    lines.sort()
    return sha256_bytes("\n".join(lines).encode("utf-8", "surrogateescape"))


def path_identity(path):
    """The identity of a program file and of the folders above it, by lstat. A file replaced and later put back has
    its old bytes but a new change time; a folder on the way swapped for another has another inode. None when a part
    cannot be read."""
    try:
        st = os.lstat(str(path))
        out = [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]
        cur, first = os.path.dirname(str(path)), True
        while True:
            s2 = os.lstat(cur)
            out.append([s2.st_dev, s2.st_ino, s2.st_ctime_ns] if first else [s2.st_dev, s2.st_ino])
            first = False
            nxt = os.path.dirname(cur)
            if nxt == cur:
                break
            cur = nxt
        return out
    except OSError:
        return None


def package_identity(root):
    """The identity of every entry of a program's package folder, by lstat: a file replaced and put back changes it,
    though package_digest (by content) does not."""
    lines = []
    try:
        st = os.lstat(str(root))
        lines.append(". %d %d %d" % (st.st_dev, st.st_ino, st.st_ctime_ns))
        for dirpath, dirs, files in os.walk(str(root), followlinks=False):
            dirs.sort()
            for name in sorted(dirs + files):
                full = os.path.join(dirpath, name)
                s2 = os.lstat(full)
                lines.append("%s %d %d %d %d %d" % (os.path.relpath(full, str(root)), s2.st_dev, s2.st_ino, s2.st_size,
                                                    s2.st_mtime_ns, s2.st_ctime_ns))
    except OSError as e:
        return "unreadable: %s" % e
    return sha256_bytes("\n".join(sorted(lines)).encode("utf-8", "surrogateescape"))


def exe_pin_problem(pin):
    """Why a pinned program is no longer the one that the run started with, or None: its bytes, its place, its
    package."""
    try:
        have = sha256_file(Path(pin["path"]))
    except OSError:
        have = "unreadable"
    if have != pin["sha256"]:
        return "program changed: %s" % pin["path"]
    if pin.get("id") is not None and path_identity(pin["path"]) != pin["id"]:
        return "program changed: %s (replaced or moved, though its bytes are the same)" % pin["path"]
    if pin.get("package_id") and package_identity(pin["package"]) != pin["package_id"]:
        return "program changed: the package %s (a file replaced or moved)" % pin["package"]
    return None


def start_argv(executables, argv):
    """The command line that starts the pinned program: its own file and, for a script, its pinned interpreter first."""
    if not executables:
        return list(argv)
    out = [executables[0]["path"]] + list(argv[1:])
    interp = [x for x in executables[1:] if x.get("role") == "interpreter"]
    if interp:
        out = [interp[0]["path"]] + list(interp[0].get("args", [])) + out
    return out


def filter_files(cfg):
    """The two files that the filter's authority is made from: openssl, which must be a program that only the
    administrator can change, and the upstream roots (the ones of the Mac's keychain have no file). Raises GateError."""
    o = os.path.expanduser(cfg.expand(str(cfg.raw.get("openssl", "/usr/bin/openssl"))))
    why = admin_only_problem(o)
    if why:
        raise GateError("openssl: %s" % why)
    out = {"openssl": {"path": o, "sha256": sha256_bytes(read_as_written(o))}}
    src = cfg.raw.get("tls_upstream_roots", "macos-keychain")
    if src == "macos-keychain":
        out["tls_upstream_roots"] = {"path": "macos-keychain", "sha256": None}
    else:
        rp = os.path.expanduser(cfg.expand(str(src)))
        out["tls_upstream_roots"] = {"path": rp, "sha256": sha256_bytes(read_as_written(rp))}
    return out


def runner_probe_expect(mode, probe):
    if probe == "net_filter_other":
        return "fetched" if mode == "web" else "refused"
    if probe == "net_filter_provider":
        return "fetched"
    if probe == "net_host_mismatch":
        # a web task may reach any public host, so its tunnels are not opened
        return "fetched" if mode == "web" else "refused"
    return "refused"


if __name__ == "__main__":
    sys.exit(shim_main(sys.argv[sys.argv.index("--logs") + 1]))
