"""A real shell in the browser.

One reader thread per session owns the pty master and writes into a ring buffer.
Streams read the ring, never the fd: anything else loses output written while no
tab is connected, and makes two tabs race for the same bytes.
"""
import base64
import errno
import fcntl
import getpass
import json
import os
import pty
import re
import secrets
import select
import shutil
import signal
import socket
import struct
import termios
import threading
import time
import warnings
from collections import deque
from pathlib import Path

import company
import store

RING_BYTES = 64 * 1024
HEARTBEAT_S = 15
IDLE_CLOSE_S = 3600
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
QUICK = store.DATA / "quick-commands.json"
_sessions = {}
_guard = threading.Lock()


def _interpreter(runtime):
    """argv for a runtime. Everything else is a 400 before anything is forked."""
    shell = os.environ.get("SHELL") or "/bin/bash"
    if runtime == "shell":
        return [shell, "-l"]
    if runtime == "bash":
        return ["/bin/bash", "-l"]
    if runtime == "python":
        return [shutil.which("python3") or "python3", "-q"]
    if runtime == "node":
        found = shutil.which("node") or next(iter(sorted(Path.home().glob(".hermes/tools/node-*/bin/node"))), None)
        return [str(found)] if found else None
    return None


class Session:
    def __init__(self, sid, runtime, argv, cols, rows):
        self.id, self.runtime = sid, runtime
        self.cols, self.rows = cols, rows
        self.created = self.last_stream = time.time()
        self.ring = deque()
        self.ring_size = 0
        self.seq = 0
        self.cond = threading.Condition()
        self.alive = True
        self.exit_code = None
        env = dict(company.env(), TERM="xterm-256color", COLORTERM="truecolor",  # no TERM, no colour in xterm.js
                   COLUMNS=str(cols), LINES=str(rows))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # fork in a threaded process: the child only ever execs
            # pty.fork(), not os.fork() plus openpty: otherwise the shell has no
            # controlling terminal and job control is silently off.
            pid, fd = pty.fork()
        if pid == 0:
            try:
                os.chdir(Path.home())
                os.execvpe(argv[0], argv, env)
            finally:
                os._exit(127)
        self.pid, self.fd = pid, fd
        self.resize(cols, rows)
        threading.Thread(target=self._reader, daemon=True, name="pty-" + sid).start()

    def _reader(self):
        while True:
            try:
                r, _, _ = select.select([self.fd], [], [], 1.0)
                if not r:
                    continue
                data = os.read(self.fd, 4096)
                if not data:
                    break
            except OSError as e:
                # EIO is the normal end of a shell when the child exits, not an error.
                if e.errno not in (errno.EIO, errno.EBADF):
                    import traceback
                    traceback.print_exc()
                break
            with self.cond:
                self.seq += 1
                self.ring.append((self.seq, data))
                self.ring_size += len(data)
                while self.ring_size > RING_BYTES and len(self.ring) > 1:
                    self.ring_size -= len(self.ring.popleft()[1])
                self.cond.notify_all()
        self._reap()
        with self.cond:
            self.alive = False
            self.cond.notify_all()

    def _reap(self):
        """waitpid every child, or zombies collect for the life of the process."""
        for _ in range(50):
            try:
                pid, status = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                return
            if pid:
                self.exit_code = os.waitstatus_to_exitcode(status)
                return
            time.sleep(0.1)
        self.kill()

    def write(self, data):
        view = memoryview(data)
        while view:  # os.write to a pty can be short; loop or a long paste arrives half typed
            try:
                n = os.write(self.fd, view)
            except BlockingIOError:
                select.select([], [self.fd], [], 1.0)
                continue
            view = view[n:]

    def resize(self, cols, rows):
        self.cols, self.rows = cols, rows
        try:
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except OSError:
            pass

    def kill(self):
        """Signal the process GROUP, not the pid, or the shell's own children outlive it."""
        for sig, wait in ((signal.SIGHUP, 0.4), (signal.SIGTERM, 0.4), (signal.SIGKILL, 0.2)):
            try:
                os.killpg(self.pid, sig)
            except (ProcessLookupError, PermissionError):
                break
            time.sleep(wait)
            try:
                if os.waitpid(self.pid, os.WNOHANG)[0]:
                    break
            except ChildProcessError:
                break
        try:
            os.close(self.fd)
        except OSError:
            pass

    def frames(self, last_id):
        """SSE frames. No event name on data frames: the page uses es.onmessage,
        which never fires for a named event."""
        want = (last_id or 0) + 1
        sent_gap = False
        while True:
            with self.cond:
                first = self.ring[0][0] if self.ring else self.seq + 1
                if want < first and not sent_gap and last_id is not None:
                    sent_gap = True
                    yield "event: gap\ndata: %s\n\n" % json.dumps({"dropped": first - want})
                    want = first
                chunks = [(s, d) for s, d in self.ring if s >= want]
                if not chunks and not self.alive:
                    yield "event: exit\ndata: %s\n\n" % json.dumps({"code": self.exit_code})
                    return
                if not chunks:
                    if not self.cond.wait(HEARTBEAT_S):
                        yield ": hb\n\n"  # an idle shell must not look like a dead proxy
                    continue
            self.last_stream = time.time()
            for s, d in chunks:
                yield "id: %d\ndata: %s\n\n" % (s, base64.b64encode(d).decode())
                want = s + 1

    def info(self):
        return {"id": self.id, "pid": self.pid, "runtime": self.runtime, "user": getpass.getuser(),
                "host": socket.gethostname(), "home": str(Path.home()), "cols": self.cols, "rows": self.rows,
                "alive": self.alive, "created": self.created}


def _reaper():
    while True:
        time.sleep(30)
        now = time.time()
        with _guard:
            items = list(_sessions.items())
        for sid, s in items:
            if not s.alive and now - s.last_stream > 60:
                with _guard:
                    _sessions.pop(sid, None)
            elif s.alive and now - s.last_stream > IDLE_CLOSE_S:
                # Nobody has streamed from this in an hour.
                s.kill()
                with _guard:
                    _sessions.pop(sid, None)


def _quick():
    try:
        return [c for c in json.loads(QUICK.read_text()) if isinstance(c, dict)]
    except (OSError, ValueError):
        return []


def register(route, ApiError):
    from server import Stream
    threading.Thread(target=_reaper, daemon=True, name="pty-reaper").start()

    def get(sid):
        s = _sessions.get(sid) if isinstance(sid, str) else None
        if not s:
            raise ApiError(404, "No such terminal session")
        return s

    def dim(v, default, lo, hi):
        try:
            return max(lo, min(hi, int(v)))
        except (TypeError, ValueError):
            return default

    @route("POST", "/api/terminal/open")
    def open_(req, query, body):
        runtime = body.get("runtime", "shell")
        argv = _interpreter(runtime)
        if runtime not in ("shell", "bash", "python", "node"):
            raise ApiError(400, "runtime must be one of: shell, bash, python, node")
        if argv is None:
            raise ApiError(400, "%s is not installed on this machine" % runtime)
        sid = body.get("id")
        if sid is not None and not (isinstance(sid, str) and ID_RE.match(sid)):
            raise ApiError(400, "Invalid session id")
        cols, rows = dim(body.get("cols"), 80, 20, 500), dim(body.get("rows"), 24, 5, 200)
        with _guard:
            s = _sessions.get(sid) if sid else None
            if s and s.alive:
                s.resize(cols, rows)
                return {"resumed": True, "session": s.info()}
            s = Session(secrets.token_hex(8), runtime, argv, cols, rows)
            _sessions[s.id] = s
        return {"resumed": False, "session": s.info()}

    @route("GET", "/api/terminal/stream")
    def stream(req, query, body):
        s = get(query.get("id"))
        last = req.headers.get("Last-Event-ID")
        try:
            last = int(last) if last is not None else None
        except ValueError:
            last = None
        return Stream(s.frames(last))

    @route("POST", "/api/terminal/input")
    def input_(req, query, body):
        s = get(body.get("id"))
        data = body.get("data")
        if not isinstance(data, str):
            raise ApiError(400, "data must be text")
        if not s.alive:
            raise ApiError(410, "That session has ended")
        s.write(data.encode())
        return {}

    @route("POST", "/api/terminal/resize")
    def resize(req, query, body):
        s = get(body.get("id"))
        s.resize(dim(body.get("cols"), s.cols, 20, 500), dim(body.get("rows"), s.rows, 5, 200))
        return {}

    @route("POST", "/api/terminal/close")
    def close(req, query, body):
        s = get(body.get("id"))
        s.kill()
        with _guard:
            _sessions.pop(s.id, None)
        return {}

    @route("GET", "/api/terminal/list")
    def list_(req, query, body):
        with _guard:
            return {"sessions": [s.info() for s in _sessions.values()]}

    @route("GET", "/api/terminal/commands")
    def commands_get(req, query, body):
        return {"commands": _quick()}

    @route("POST", "/api/terminal/commands")
    def commands_post(req, query, body):
        cmds = _quick()
        if body.get("remove") is not None:
            cmds = [c for c in cmds if c.get("id") != body["remove"]]
        else:
            label, command = body.get("label"), body.get("command")
            if not isinstance(label, str) or not isinstance(command, str) or not label.strip() or not command.strip():
                raise ApiError(400, "label and command are required")
            if "\n" in label or "\n" in command or "\r" in command:
                raise ApiError(400, "One line each")
            if len(label) > 40:
                raise ApiError(400, "label is limited to 40 characters")
            if len(command) > 500:
                raise ApiError(400, "command is limited to 500 characters")
            if len(cmds) >= 30:
                raise ApiError(400, "At most 30 quick commands")
            cmds.append({"id": secrets.token_hex(4), "label": label.strip(), "command": command.strip()})
        QUICK.parent.mkdir(parents=True, exist_ok=True)
        QUICK.write_text(json.dumps(cmds, indent=1))
        return {"commands": cmds}
