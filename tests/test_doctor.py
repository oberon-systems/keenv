import json
import shutil
import struct
import sys
import tempfile
from pathlib import Path

import pytest
from conftest import ACCESS_KEY, SECRET_KEY, TOKEN

from keenv import agent, cli, doctor, vault

SALT = b'0123456789abcdef'
BLOB = bytes(range(128))
PROBE = doctor._can_lock_memory


@pytest.fixture(autouse=True)
def no_prompt_fixture(monkeypatch):
    """Doctor never asks for anything unless told to resolve."""
    def refuse(*args, **kwargs):
        pytest.fail('doctor prompted')

    monkeypatch.delenv('KEENV_VAULT', raising=False)
    monkeypatch.delenv('KEENV_KEYFILE', raising=False)
    monkeypatch.setattr(cli, 'prompt_password', refuse)
    monkeypatch.setattr(vault, 'prompt_password', refuse)
    monkeypatch.setattr(doctor, '_can_lock_memory', lambda: True)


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


@pytest.fixture(name='private_keyfile')
def private_keyfile_fixture(keyfile):
    keyfile.chmod(0o600)
    return keyfile


def write(path, text):
    path.write_text(text, encoding='utf-8')
    return path


def run(tmp_path, capsys, *arguments, config=None):
    code = cli.main([
        'doctor', '-c', str(config or tmp_path / 'absent.yaml'),
        '-e', str(tmp_path / 'absent.env'), '--no-color', *arguments,
    ])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def line(out, name):
    """The report line of one check."""
    for row in out.splitlines():
        if row.split()[1:2] == [name]:
            return row
    raise AssertionError(f'no {name} line in:\n{out}')


def test_a_healthy_setup_has_no_problems(tmp_path, capsys, config_file,
                                         private_keyfile):
    code, out, err = run(tmp_path, capsys, '--keyfile', str(private_keyfile),
                         config=config_file)
    assert code == 0, out
    assert 'no problems found' in err
    assert 'KDBX 4' in line(out, 'format')
    for secret in (ACCESS_KEY, SECRET_KEY, TOKEN):
        assert secret not in out + err


def test_resolve_reports_lengths_only(tmp_path, capsys, config_file,
                                      private_keyfile):
    code, out, err = run(tmp_path, capsys, '--keyfile', str(private_keyfile),
                         '--resolve', config=config_file)
    assert code == 0, out
    assert line(out, 'AWS_SECRET_ACCESS_KEY').endswith(
        f'{len(SECRET_KEY)} chars',
    )
    for secret in (ACCESS_KEY, SECRET_KEY):
        assert secret not in out + err


def test_resolve_names_a_reference_that_fails(tmp_path, capsys, vault_path,
                                              private_keyfile):
    env = write(tmp_path / 'bad.env',
                'X=keenv://Oberon/R2/indech-state/no-such-field\n')
    code = cli.main([
        'doctor', '-c', str(tmp_path / 'absent.yaml'), '-e', str(env),
        '--vault', str(vault_path), '--keyfile', str(private_keyfile),
        '--resolve', '--no-color',
    ])
    out = capsys.readouterr().out
    assert code == 1
    assert 'no-such-field' in line(out, 'resolve')


def test_a_broken_config_fails(tmp_path, capsys):
    config = write(tmp_path / 'keenv.yaml', 'vualt: x\n')
    code, out, _ = run(tmp_path, capsys, config=config)
    assert code == 1
    assert line(out, 'config').startswith('FAIL')


def test_nothing_to_resolve_fails(tmp_path, capsys):
    code, out, _ = run(tmp_path, capsys)
    assert code == 1
    assert 'nothing to resolve' in line(out, 'config')


def test_a_missing_vault_fails(tmp_path, capsys, config_file,
                               private_keyfile):
    code, out, _ = run(tmp_path, capsys, '--vault', str(tmp_path / 'no.kdbx'),
                       '--keyfile', str(private_keyfile), config=config_file)
    assert code == 1
    assert 'not found' in line(out, 'vault')


def test_a_file_that_is_no_database_fails(tmp_path, capsys, config_file,
                                          private_keyfile):
    fake = tmp_path / 'fake.kdbx'
    fake.write_bytes(b'PK\x03\x04 this is a zip, not a database')
    code, out, _ = run(tmp_path, capsys, '--vault', str(fake),
                       '--keyfile', str(private_keyfile), config=config_file)
    assert code == 1
    assert 'not a KeePass 2 database' in line(out, 'format')


def test_an_unsupported_kdbx_version_fails(tmp_path, capsys, config_file,
                                           private_keyfile):
    old = tmp_path / 'old.kdbx'
    old.write_bytes(struct.pack('<IIHH', *doctor.SIGNATURE, 1, 2))
    code, out, _ = run(tmp_path, capsys, '--vault', str(old),
                       '--keyfile', str(private_keyfile), config=config_file)
    assert code == 1
    assert 'KDBX 2.1 is not supported' in line(out, 'format')


def test_a_missing_key_file_fails(tmp_path, capsys, config_file):
    code, out, _ = run(tmp_path, capsys, '--keyfile', str(tmp_path / 'no'),
                       config=config_file)
    assert code == 1
    assert 'not found' in line(out, 'key')


@pytest.mark.skipif(sys.platform == 'win32', reason='no POSIX modes')
def test_a_key_file_others_can_read_is_a_warning(tmp_path, capsys,
                                                 config_file, keyfile):
    keyfile.chmod(0o644)
    code, out, err = run(tmp_path, capsys, '--keyfile', str(keyfile),
                         config=config_file)
    assert code == 0
    assert line(out, 'key').startswith('warn')
    assert 'chmod 600' in out
    assert '1 warning' in err


@pytest.mark.skipif(sys.platform == 'win32', reason='no agent on Windows')
def test_ttl_with_a_key_file_alone_is_a_warning(tmp_path, capsys, vault_path,
                                                private_keyfile):
    config = write(tmp_path / 'keenv.yaml', f'vault: {vault_path}\nttl: 5m\n'
                   'env:\n  X:\n    entry: Oberon/R2/indech-state\n'
                   '    field: password\n')
    code, out, _ = run(tmp_path, capsys, '--keyfile', str(private_keyfile),
                       config=config)
    assert code == 0
    assert 'ask_password' in line(out, 'ttl')


@pytest.fixture(name='with_ttl')
def with_ttl_fixture(tmp_path, vault_path):
    return write(tmp_path / 'keenv.yaml', f'vault: {vault_path}\nttl: 5m\n'
                 'env:\n  X:\n    entry: Oberon/R2/indech-state\n'
                 '    field: password\n')


@pytest.mark.skipif(sys.platform == 'win32', reason='no agent on Windows')
def test_no_runtime_directory_is_a_warning(tmp_path, capsys, with_ttl,
                                           monkeypatch):
    monkeypatch.setattr(agent, 'MACOS', False)
    monkeypatch.delenv('XDG_RUNTIME_DIR', raising=False)
    code, out, _ = run(tmp_path, capsys, config=with_ttl)
    assert code == 0
    assert line(out, 'runtime').startswith('warn')


@pytest.mark.skipif(sys.platform == 'win32', reason='no agent on Windows')
def test_a_runtime_directory_others_can_write_fails(tmp_path, capsys,
                                                    with_ttl, runtime):
    runtime.chmod(0o777)
    code, out, _ = run(tmp_path, capsys, config=with_ttl)
    assert code == 1
    assert 'writable by other users' in line(out, 'runtime')


@pytest.mark.skipif(sys.platform == 'win32', reason='no agent on Windows')
def test_no_agent_is_reported_as_such(tmp_path, capsys, with_ttl, runtime):
    code, out, _ = run(tmp_path, capsys, config=with_ttl)
    assert code == 0
    assert line(out, 'agent').endswith('not running')


@pytest.mark.skipif(sys.platform == 'win32', reason='no agent on Windows')
def test_an_agent_holding_the_password_is_reported(tmp_path, capsys,
                                                   with_ttl, runtime,
                                                   vault_path):
    assert agent.spawn(vault_path, 60)
    try:
        agent.connect(vault_path).put(SALT, bytearray(BLOB))
        code, out, _ = run(tmp_path, capsys, config=with_ttl)
    finally:
        agent.lock(vault_path)
    assert code == 0
    assert 'holds the master password' in line(out, 'agent')


@pytest.mark.skipif(sys.platform == 'win32', reason='no agent on Windows')
def test_a_stale_lock_is_reported_and_left_in_place(tmp_path, capsys,
                                                    with_ttl, runtime,
                                                    vault_path):
    lock_path, _ = agent.paths(vault_path)
    lock_path.parent.mkdir(mode=0o700)
    lock_path.write_text(json.dumps({'pid': 2147483, 'version': 1}))
    code, out, _ = run(tmp_path, capsys, config=with_ttl)
    assert code == 0
    assert 'stale' in line(out, 'agent')
    assert lock_path.exists()


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='mlockall')
def test_a_refused_mlockall_is_a_warning(tmp_path, capsys, with_ttl, runtime,
                                         monkeypatch):
    monkeypatch.setattr(doctor, '_can_lock_memory', lambda: False)
    code, out, _ = run(tmp_path, capsys, config=with_ttl)
    assert code == 0
    assert 'RLIMIT_MEMLOCK' in line(out, 'platform')


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='mlockall')
def test_the_mlockall_probe_spares_this_process():
    assert PROBE() in (True, False)
    status = Path('/proc/self/status').read_text()
    locked = next(row for row in status.splitlines()
                  if row.startswith('VmLck:'))
    assert locked.split()[1] == '0'
