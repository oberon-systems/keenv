import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from keenv import agent

SALT = b'0123456789abcdef'
BLOB = bytes(range(128))
OTHER = bytes(reversed(range(128)))
TIMEOUT = 10.0
RUNS = 8

# What `keenv run` does with a ttl: use the agent, or start one if none is up.
CLAIM = '''
import sys
from pathlib import Path
from keenv import agent
database = Path(sys.argv[1])
client = agent.connect(database)
spawned = False
if client is None:
    spawned = agent.spawn(database, 60)
    client = agent.connect(database)
print(int(spawned), int(client is not None))
'''


@pytest.fixture(name='runtime')
def runtime_fixture(tmp_path, monkeypatch):
    if sys.platform == 'darwin':
        # A socket path is capped at 104 bytes there; tmp_path runs longer.
        home = Path(tempfile.mkdtemp(dir='/tmp'))
    else:
        home = tmp_path / 'run'
        home.mkdir(mode=0o700)
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(home))
    yield home
    if sys.platform == 'darwin':
        shutil.rmtree(home, ignore_errors=True)


@pytest.fixture(name='database')
def database_fixture(tmp_path):
    path = tmp_path / 'shared.kdbx'
    path.write_bytes(b'not a real database')
    yield path
    agent.lock(path)


def _wait(predicate, timeout=TIMEOUT):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def _pid(database):
    lock_path, _ = agent.paths(database)
    return json.loads(lock_path.read_text())['pid']


def _hammer(work, count=RUNS):
    """Run `work` on `count` threads at once, collecting what they raise."""
    start = threading.Barrier(count)
    raised = []

    def runner(index):
        start.wait()
        try:
            work(index)
        except Exception as exc:
            raised.append(exc)

    threads = [
        threading.Thread(target=runner, args=(index,))
        for index in range(count)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(TIMEOUT * 2)
        assert not thread.is_alive(), 'a request never came back'
    return raised


def test_concurrent_runs_start_one_agent(runtime, database):
    runs = [
        subprocess.Popen(
            [sys.executable, '-c', CLAIM, str(database)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        for _ in range(RUNS)
    ]
    results = []
    for run in runs:
        out, err = run.communicate(timeout=TIMEOUT * 2)
        assert run.returncode == 0, err
        results.append(out.split())

    assert sum(int(spawned) for spawned, _ in results) == 1
    assert all(found == '1' for _, found in results)
    assert agent.connect(database) is not None


def test_a_starting_agent_keeps_its_lock(runtime, database, monkeypatch):
    """A lock still held by its spawner survives a run that finds no socket."""
    monkeypatch.setattr(agent, 'STARTUP', 0.3)
    lock_path, _ = agent.paths(database)
    lock_path.parent.mkdir(mode=0o700, exist_ok=True)
    with open(lock_path, 'w', encoding='utf-8') as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert agent.connect(database) is None
        assert lock_path.exists()


def test_an_unstamped_young_lock_is_left_alone(runtime, database,
                                               monkeypatch):
    monkeypatch.setattr(agent, 'STARTUP', 0.3)
    lock_path, _ = agent.paths(database)
    lock_path.parent.mkdir(mode=0o700, exist_ok=True)
    lock_path.touch()
    assert agent.connect(database) is None
    assert lock_path.exists()


def test_an_unstamped_old_lock_is_cleared(runtime, database):
    lock_path, _ = agent.paths(database)
    lock_path.parent.mkdir(mode=0o700, exist_ok=True)
    lock_path.touch()
    old = time.time() - agent.GRACE - 1
    os.utime(lock_path, (old, old))
    assert agent.connect(database) is None
    assert not lock_path.exists()


def test_a_killed_agent_is_replaced(runtime, database):
    assert agent.spawn(database, 60)
    os.kill(_pid(database), signal.SIGKILL)
    assert _wait(lambda: agent.connect(database) is None)

    lock_path, _ = agent.paths(database)
    assert not lock_path.exists()
    assert agent.spawn(database, 60)
    assert agent.connect(database) is not None


def test_concurrent_reads_all_get_the_same_answer(runtime, database):
    assert agent.spawn(database, 60)
    agent.connect(database).put(SALT, bytearray(BLOB))
    seen = []

    def read(index):
        seen.append(agent.connect(database).get())

    assert _hammer(read) == []
    assert seen == [(SALT, BLOB)] * RUNS


def test_concurrent_fills_keep_the_first(runtime, database):
    assert agent.spawn(database, 60)
    stored = []

    def fill(index):
        blob = bytearray(OTHER if index % 2 else BLOB)
        stored.append(agent.connect(database).put(SALT, blob))

    assert _hammer(fill) == []
    assert stored.count(True) == 1
    assert agent.connect(database).get()[1] in (BLOB, OTHER)


def test_concurrent_failures_count_once_each(runtime, database):
    assert agent.spawn(database, 60)
    client = agent.connect(database)
    client.put(SALT, bytearray(BLOB))

    def fail(index):
        try:
            client.fail()
        except agent.Gone:
            pass

    assert _hammer(fail, agent.ATTEMPTS) == []
    assert _wait(lambda: agent.connect(database) is None)


def test_lock_during_requests_never_hangs(runtime, database):
    assert agent.spawn(database, 60)
    client = agent.connect(database)
    client.put(SALT, bytearray(BLOB))

    def read_or_drop(index):
        if index == RUNS // 2:
            agent.lock(database)
        try:
            assert client.get() == (SALT, BLOB)
        except agent.Gone:
            pass

    assert _hammer(read_or_drop) == []
    assert _wait(lambda: agent.connect(database) is None)


def test_expiry_during_requests_never_hangs(runtime, database):
    assert agent.spawn(database, 1)
    client = agent.connect(database)
    client.put(SALT, bytearray(BLOB))
    deadline = time.monotonic() + 2

    def read_until_gone(index):
        while time.monotonic() < deadline:
            try:
                client.get()
            except agent.Gone:
                return
            time.sleep(0.05)

    assert _hammer(read_until_gone) == []
    assert _wait(lambda: agent.connect(database) is None)


def test_a_cancelled_seed_keeps_an_agent_another_run_filled(runtime,
                                                            database):
    assert agent.spawn(database, 60)
    agent.connect(database).put(SALT, bytearray(BLOB))
    assert agent.lock(database, if_empty=True)
    assert agent.connect(database).get() == (SALT, BLOB)


def test_a_cancelled_seed_drops_an_empty_agent(runtime, database):
    assert agent.spawn(database, 60)
    assert agent.lock(database, if_empty=True)
    assert _wait(lambda: agent.connect(database) is None)
