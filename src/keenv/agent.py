"""A short-lived daemon holding the sealed password, one per database."""

import ctypes
import hashlib
import json
import os
import socket
import stat
import struct
import sys
import time
from collections import deque
from pathlib import Path

from .secret import hide, wipe

if sys.platform != 'win32':
    import fcntl
    import resource

VERSION = 1
TIMEOUT = 10.0

# How long a run waits for an agent still starting, and how long an empty
# lock file nobody holds is taken for one whose spawner has yet to flock it.
STARTUP = 5.0
GRACE = 30.0
POLL = 0.05

LINE = 65536
BACKLOG = 64

# This many failures inside the window and the agent forgets everything.
ATTEMPTS = 5
WINDOW = 300

MCL_CURRENT = 1
MCL_FUTURE = 2

READY = b'1'

MACOS = sys.platform == 'darwin'


def _refuse(path: Path, why: str) -> ValueError:
    return ValueError(f'{path}: {why}, keenv keeps no agent there')


def _private(home: Path) -> None:
    """Accept only a real directory of ours that no one else can enter."""
    info = home.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise _refuse(home, 'not a directory')
    if info.st_uid != os.getuid():
        raise _refuse(home, 'owned by another user')
    if info.st_mode & 0o077:
        raise _refuse(home, 'open to other users')


def _home() -> Path:
    runtime = os.environ.get('XDG_RUNTIME_DIR')
    if not runtime and MACOS:
        # macOS has no XDG_RUNTIME_DIR; TMPDIR is its per-user 0700 directory.
        runtime = os.environ.get('TMPDIR')
    if not runtime:
        raise ValueError(
            'no XDG_RUNTIME_DIR: keenv will not keep an agent anywhere '
            'that outlives the session',
        )
    info = os.stat(runtime)
    if info.st_uid != os.getuid():
        raise _refuse(Path(runtime), 'owned by another user')
    if info.st_mode & 0o022:
        raise _refuse(Path(runtime), 'writable by other users')
    home = Path(runtime) / 'keenv'
    if os.path.lexists(home):
        _private(home)
    return home


def paths(vault: Path) -> tuple[Path, Path]:
    """The lock file and socket of one database, named from its path."""
    digest = hashlib.sha256(str(vault.resolve()).encode()).hexdigest()
    home = _home()
    return home / f'{digest[:16]}.lock', home / f'{digest[:16]}.sock'


def _unlink(*targets: Path) -> None:
    for target in targets:
        try:
            target.unlink()
        except OSError:
            pass


def lock_memory() -> bool:
    """Keep every page of this process out of swap, where the limits allow."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        return libc.mlockall(MCL_CURRENT | MCL_FUTURE) == 0
    except (OSError, AttributeError):
        return False


def _harden() -> None:
    """Keep the blob out of core dumps, out of ptrace and out of swap."""
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    hide()
    lock_memory()


class _State:
    """What the agent holds: a blob, a deadline and recent failures."""

    def __init__(self, ttl: int) -> None:
        self.ttl = ttl
        self.deadline = time.monotonic() + ttl
        self.failures: deque[float] = deque()
        self.salt: bytearray | None = None
        self.blob: bytearray | None = None

    def touch(self) -> None:
        self.deadline = time.monotonic() + self.ttl

    def forget(self) -> None:
        if self.salt is not None:
            wipe(self.salt, self.blob)
        self.salt = self.blob = None

    def failed(self) -> bool:
        """Record a failure, and say whether the window has filled up."""
        now = time.monotonic()
        self.failures.append(now)
        while self.failures and now - self.failures[0] > WINDOW:
            self.failures.popleft()
        return len(self.failures) >= ATTEMPTS


def _handle(state: _State, request: dict) -> tuple[dict, bool]:
    """Answer one request, and say whether the agent should stop."""
    action = request.get('op')

    if action == 'put':
        if state.blob is not None:
            return {'held': True}, False
        state.salt = bytearray(bytes.fromhex(request['salt']))
        state.blob = bytearray(bytes.fromhex(request['blob']))
        state.touch()
        return {'ok': True}, False

    if action == 'get':
        if state.blob is None:
            return {'empty': True}, False
        return {
            'salt': bytes(state.salt).hex(),
            'blob': bytes(state.blob).hex(),
        }, False

    if action == 'ok':
        state.touch()
        return {'ok': True}, False

    if action == 'held':
        return {'held': state.blob is not None}, False

    if action == 'fail':
        return {'ok': True}, state.failed()

    if action == 'lock':
        if request.get('if_empty') and state.blob is not None:
            return {'ok': True, 'kept': True}, False
        return {'ok': True}, True

    return {'error': f'unknown op: {action}'}, False


def _readline(conn: socket.socket) -> bytes:
    chunks = bytearray()
    while b'\n' not in chunks:
        if len(chunks) > LINE:
            raise ValueError(f'a line longer than {LINE} bytes')
        chunk = conn.recv(4096)
        if not chunk:
            break
        chunks += chunk
    return bytes(chunks).split(b'\n', 1)[0]


def _peer_uid_macos(conn: socket.socket) -> int | None:
    uid, gid = ctypes.c_uint32(), ctypes.c_uint32()
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        failed = libc.getpeereid(
            conn.fileno(), ctypes.byref(uid), ctypes.byref(gid),
        )
    except (OSError, AttributeError):
        return None
    return None if failed else uid.value


def _ours(conn: socket.socket) -> bool:
    """Whether the peer runs as us. A different uid is never served."""
    if MACOS:
        return _peer_uid_macos(conn) == os.getuid()
    raw = conn.getsockopt(
        socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'),
    )
    _, uid, _ = struct.unpack('3i', raw)
    return uid == os.getuid()


def _exchange(conn: socket.socket, state: _State) -> bool:
    conn.settimeout(TIMEOUT)
    try:
        line = _readline(conn)
        if not line:
            return False
        reply, stop = _handle(state, json.loads(line))
    except (OSError, ValueError, KeyError) as exc:
        reply, stop = {'error': str(exc)}, False
    conn.sendall(json.dumps(reply).encode() + b'\n')
    return stop


def _loop(server: socket.socket, state: _State) -> None:
    while True:
        remaining = state.deadline - time.monotonic()
        if remaining <= 0:
            return
        server.settimeout(remaining)
        try:
            conn, _ = server.accept()
        except (socket.timeout, TimeoutError):
            return
        with conn:
            if _ours(conn) and _exchange(conn, state):
                return


def serve(vault: Path, ttl: int, ready: int | None = None) -> None:
    """Hold the blob until the idle deadline, then wipe it and go."""
    lock_path, sock_path = paths(vault)
    _harden()
    state = _State(ttl)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        _unlink(sock_path)
        mask = os.umask(0o177)
        try:
            server.bind(str(sock_path))
        finally:
            os.umask(mask)
        server.listen(BACKLOG)
        if ready is not None:
            os.write(ready, READY)
            os.close(ready)
        _loop(server, state)
    finally:
        state.forget()
        server.close()
        _unlink(sock_path, lock_path)


class Gone(ValueError):
    """The agent stopped listening between one request and the next."""


def _connect(conn: socket.socket, sock_path: Path) -> None:
    """Connect, waiting out a full backlog rather than failing on it."""
    deadline = time.monotonic() + TIMEOUT
    while True:
        try:
            conn.connect(str(sock_path))
            return
        except BlockingIOError:
            # Linux answers EAGAIN, not a wait, when the backlog is full.
            if time.monotonic() >= deadline:
                raise
            time.sleep(POLL)


class Client:
    """The other end of the socket: one request, one reply, one connect."""

    def __init__(self, sock_path: Path) -> None:
        self._path = sock_path

    def _call(self, request: dict) -> dict:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                conn.settimeout(TIMEOUT)
                _connect(conn, self._path)
                _check_peer(conn, self._path)
                conn.sendall(json.dumps(request).encode() + b'\n')
                reply = json.loads(_readline(conn) or b'{}')
        except OSError as exc:
            raise Gone(f'keenv agent: {exc}') from exc
        if 'error' in reply:
            raise ValueError(f'keenv agent: {reply["error"]}')
        return reply

    def put(self, salt: bytes, blob: bytearray) -> bool:
        """Fill the agent, false when another run filled it first."""
        reply = self._call({
            'op': 'put',
            'salt': bytes(salt).hex(),
            'blob': bytes(blob).hex(),
        })
        return not reply.get('held')

    def get(self) -> tuple[bytes, bytes] | None:
        """What the agent holds, or None while it holds nothing yet."""
        reply = self._call({'op': 'get'})
        if reply.get('empty'):
            return None
        return bytes.fromhex(reply['salt']), bytes.fromhex(reply['blob'])

    def held(self) -> bool:
        """Whether the agent holds a password, without handing it over."""
        return bool(self._call({'op': 'held'}).get('held'))

    def ok(self) -> None:
        self._call({'op': 'ok'})

    def fail(self) -> None:
        self._call({'op': 'fail'})

    def lock(self, if_empty: bool = False) -> None:
        self._call({'op': 'lock', 'if_empty': if_empty})


def _check_peer(conn: socket.socket, sock_path: Path) -> None:
    if not _ours(conn):
        raise _refuse(sock_path, 'served by another user')


def _open_lock(lock_path: Path) -> int | None:
    """The lock file, opened without following a link, or None."""
    try:
        handle = os.open(str(lock_path), os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _refuse(lock_path, 'not a plain lock file') from exc
    info = os.fstat(handle)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        os.close(handle)
        raise _refuse(lock_path, 'not a lock file of this user')
    return handle


def _probe(sock_path: Path) -> bool | None:
    """True when the agent answers, False when nothing listens, None when
    it is too busy to say."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(TIMEOUT)
        try:
            _connect(probe, sock_path)
        except (socket.timeout, TimeoutError, BlockingIOError):
            return None
        except OSError:
            return False
        _check_peer(probe, sock_path)
    return True


def _clear_stale(handle: int, lock_path: Path, sock_path: Path) -> bool:
    """Remove a lock no live agent holds, and say whether it was stale."""
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    info = os.fstat(handle)
    if info.st_size == 0 and time.time() - info.st_mtime < GRACE:
        return False
    try:
        current = os.lstat(lock_path)
    except FileNotFoundError:
        return True
    if current.st_ino == info.st_ino:
        _unlink(sock_path, lock_path)
    return True


def connect(vault: Path) -> Client | None:
    """This database's agent, or None when nothing is listening.

    The agent holds a flock on its lock file for as long as it lives. A lock
    nobody holds is stale, and clearing it here is what lets the next run
    put a fresh agent in its place; a held one is an agent still starting,
    worth waiting a moment for.
    """
    lock_path, sock_path = paths(vault)
    deadline = time.monotonic() + STARTUP
    while True:
        handle = _open_lock(lock_path)
        if handle is None:
            return None
        try:
            answered = _probe(sock_path)
            if answered:
                return Client(sock_path)
            if answered is None:
                return None
            if _clear_stale(handle, lock_path, sock_path):
                return None
        finally:
            os.close(handle)
        if time.monotonic() >= deadline:
            return None
        time.sleep(POLL)


def status(vault: Path) -> str:
    """What connect() would find, without waiting or clearing anything.

    One of none, starting, empty, holding, busy or stale. A runtime
    directory or lock file keenv refuses raises ValueError, as connect() does.
    """
    lock_path, sock_path = paths(vault)
    handle = _open_lock(lock_path)
    if handle is None:
        return 'none'
    try:
        answered = _probe(sock_path)
        if answered is None:
            return 'busy'
        if answered:
            try:
                return 'holding' if Client(sock_path).held() else 'empty'
            except Gone:
                return 'none'
            except ValueError:
                # An agent of an older keenv, which has no `held` to answer.
                return 'running'
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return 'starting'
        info = os.fstat(handle)
        if info.st_size == 0 and time.time() - info.st_mtime < GRACE:
            return 'starting'
        return 'stale'
    finally:
        os.close(handle)


def _detach() -> None:
    os.setsid()
    with open(os.devnull, 'r+b', buffering=0) as null:
        for stream in (0, 1, 2):
            os.dup2(null.fileno(), stream)


def spawn(vault: Path, ttl: int) -> bool:
    """Fork an empty agent, false when another process got there first.

    The fork happens before any password is read, so the plaintext is
    never in the agent's address space, not even inherited across it.
    """
    lock_path, sock_path = paths(vault)
    lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _private(lock_path.parent)
    try:
        handle = os.open(
            str(lock_path),
            os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600,
        )
    except FileExistsError:
        return False
    fcntl.flock(handle, fcntl.LOCK_EX)

    read_end, write_end = os.pipe()
    child = os.fork()
    if child == 0:
        os.close(read_end)
        _detach()
        if os.fork() == 0:
            _run(vault, ttl, handle, write_end, sock_path)
        os._exit(0)

    os.close(handle)
    os.close(write_end)
    os.waitpid(child, 0)
    started = os.read(read_end, 1) == READY
    os.close(read_end)
    if not started:
        _unlink(sock_path, lock_path)
    return started


def _run(vault: Path, ttl: int, handle: int, ready: int,
         sock_path: Path) -> None:
    """The grandchild: stamp the lock file, then serve until the TTL.

    The handle stays open, and with it the flock that marks the agent alive.
    """
    try:
        os.write(handle, json.dumps({
            'pid': os.getpid(),
            'socket': str(sock_path),
            'version': VERSION,
        }).encode())
        serve(vault, ttl, ready)
    finally:
        os._exit(0)


def lock(vault: Path, if_empty: bool = False) -> bool:
    """Drop this database's agent, false when there was none to drop.

    With if_empty, an agent another run has filled meanwhile is kept.
    """
    client = connect(vault)
    if client is None:
        return False
    try:
        client.lock(if_empty)
    except (OSError, ValueError):
        pass
    return True
