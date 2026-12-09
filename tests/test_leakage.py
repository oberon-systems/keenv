import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
from conftest import ACCESS_KEY, SECRET_KEY, TOKEN
from keenv import agent, cli
from keenv.config import Settings

SECRETS = (ACCESS_KEY, SECRET_KEY, TOKEN)
PASSWORD = 'not-the-real-master-password'
PIN = '482917'
LINUX = sys.platform.startswith('linux')
NAMED = {'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY'}
DUMP_ENV = 'import json, os; print(json.dumps(dict(os.environ)))'


def _clean_env(tmp_path: Path) -> dict[str, str]:
    environment = {
        name: value for name, value in os.environ.items()
        if not name.startswith('KEENV_')
    }
    scratch = tmp_path / 'scratch'
    scratch.mkdir(exist_ok=True)
    environment['TMPDIR'] = str(scratch)
    return environment


def keenv(tmp_path, *arguments, **options):
    return subprocess.run(
        [sys.executable, '-m', 'keenv', *arguments],
        capture_output=True, text=True, check=False,
        env=_clean_env(tmp_path), cwd=tmp_path, **options,
    )


def _assert_no_secret(text: str) -> None:
    for secret in SECRETS:
        assert secret not in text


def _files_under(root: Path) -> list[Path]:
    return [path for path in root.rglob('*') if path.is_file()]


def _plan(config_file, keyfile, tmp_path):
    return (
        '-c', str(config_file), '-e', str(tmp_path / 'absent.env'),
        '--keyfile', str(keyfile),
    )


def test_check_never_prints_a_value(config_file, keyfile, tmp_path):
    result = keenv(tmp_path, 'check', *_plan(config_file, keyfile, tmp_path))
    assert result.returncode == 0, result.stderr
    _assert_no_secret(result.stdout + result.stderr)


@pytest.mark.parametrize('reference', [
    'keenv://Oberon/R2/indech-state/no-such-field',
    'keenv://Oberon/R2/no-such-entry/password',
    'keenv://Oberon/indech-state/password',
])
def test_a_failed_resolution_names_no_value(vault_path, keyfile, tmp_path,
                                            reference):
    env_file = tmp_path / 'bad.env'
    env_file.write_text(
        f'GOOD=keenv://Oberon/R2/indech-state/password\nBAD={reference}\n',
        encoding='utf-8',
    )
    for action in ('check', 'run'):
        result = keenv(
            tmp_path, action, '-c', str(tmp_path / 'absent.yaml'),
            '-e', str(env_file), '--vault', str(vault_path),
            '--keyfile', str(keyfile), '--', 'true',
        )
        assert result.returncode == 1
        _assert_no_secret(result.stdout + result.stderr)


def test_a_wrong_key_file_names_no_value(config_file, tmp_path):
    wrong = tmp_path / 'wrong.keyx'
    wrong.write_bytes(b'some other key file entirely')
    result = keenv(tmp_path, 'check', *_plan(config_file, wrong, tmp_path))
    assert result.returncode == 1
    _assert_no_secret(result.stdout + result.stderr)


def test_run_prints_nothing_of_its_own(config_file, keyfile, tmp_path):
    result = keenv(
        tmp_path, 'run', *_plan(config_file, keyfile, tmp_path), '--', 'true',
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == ''
    _assert_no_secret(result.stderr)


def test_run_adds_only_the_named_variables(config_file, keyfile, tmp_path):
    before = _clean_env(tmp_path)
    result = keenv(
        tmp_path, 'run', *_plan(config_file, keyfile, tmp_path),
        '--', sys.executable, '-c', DUMP_ENV,
    )
    assert result.returncode == 0, result.stderr
    after = json.loads(result.stdout)

    # macOS hands every process this one; it is no secret of keenv's.
    after.pop('__CF_USER_TEXT_ENCODING', None)
    before.pop('__CF_USER_TEXT_ENCODING', None)
    assert set(after) - set(before) == NAMED
    for name, value in after.items():
        if name not in NAMED:
            assert value == before[name]


def test_the_calling_shell_keeps_no_value(config_file, keyfile, tmp_path):
    parts = _plan(config_file, keyfile, tmp_path)
    plan = ' '.join(f"'{part}'" for part in parts)
    result = subprocess.run(
        ['sh', '-c', f"'{sys.executable}' -m keenv run {plan} -- true; env"],
        capture_output=True, text=True, check=False,
        env=_clean_env(tmp_path), cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    _assert_no_secret(result.stdout + result.stderr)


def test_run_writes_no_file(config_file, keyfile, tmp_path):
    before = set(_files_under(tmp_path))
    result = keenv(
        tmp_path, 'run', *_plan(config_file, keyfile, tmp_path), '--', 'true',
    )
    assert result.returncode == 0, result.stderr
    assert set(_files_under(tmp_path)) == before


def test_conf_writes_no_file(vault_path, keyfile, tmp_path):
    template = tmp_path / 'work.conf'
    template.write_text(
        f'# keenv: vault {vault_path}\n'
        f'# keenv: keyfile {keyfile}\n'
        'keenv://Oberon/R2/indech-state/password\n',
        encoding='utf-8',
    )
    before = set(_files_under(tmp_path))
    result = keenv(
        tmp_path, 'conf', str(template), '--', sys.executable, '-c',
        'import sys; sys.stdout.write(open(sys.argv[1]).read())', '{}',
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == f'{SECRET_KEY}\n'
    assert set(_files_under(tmp_path)) == before


@pytest.mark.skipif(not LINUX, reason='/proc is Linux only')
def test_the_command_line_holds_no_value(config_file, keyfile, tmp_path):
    script = 'import sys, time; print("up", flush=True); time.sleep(30)'
    with subprocess.Popen(
        [sys.executable, '-m', 'keenv', 'run',
         *_plan(config_file, keyfile, tmp_path),
         '--', sys.executable, '-c', script],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=_clean_env(tmp_path), cwd=tmp_path,
    ) as child:
        try:
            assert child.stdout.readline() == b'up\n'
            cmdline = Path(f'/proc/{child.pid}/cmdline').read_bytes()
        finally:
            child.kill()
    for secret in SECRETS:
        assert secret.encode() not in cmdline


@pytest.fixture(name='filled')
def filled_fixture(tmp_path, monkeypatch):
    """A real agent holding a password sealed under PIN, no tty involved."""
    if sys.platform == 'darwin':
        # A socket path is capped at 104 bytes there; tmp_path runs longer.
        runtime = Path(tempfile.mkdtemp(dir='/tmp'))
    else:
        runtime = tmp_path / 'run'
        runtime.mkdir(mode=0o700)
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(runtime))
    database = tmp_path / 'leak.kdbx'
    database.write_bytes(b'not a real database')

    monkeypatch.setattr(cli, 'prompt_password', lambda path: PASSWORD)
    monkeypatch.setattr(cli, 'prompt_new_pin', lambda path: PIN)
    monkeypatch.setattr(cli, 'Vault', lambda *args, **kwargs: 'opened')
    assert cli._open(Settings(database, None, 60), True) == 'opened'
    yield runtime, database
    agent.lock(database)
    if sys.platform == 'darwin':
        shutil.rmtree(runtime, ignore_errors=True)


def test_the_runtime_directory_holds_no_secret(filled):
    runtime, _ = filled
    forms = (PASSWORD, PIN, PASSWORD.encode().hex(), PIN.encode().hex())
    for path in _files_under(runtime):
        content = path.read_bytes()
        for form in forms:
            assert form.encode() not in content


def test_the_lock_file_holds_a_pid_a_socket_and_a_version(filled):
    _, database = filled
    lock_path, sock_path = agent.paths(database)
    stamp = json.loads(lock_path.read_text())
    assert set(stamp) == {'pid', 'socket', 'version'}
    assert stamp['socket'] == str(sock_path)


@pytest.mark.skipif(not LINUX, reason='PR_SET_DUMPABLE is Linux only')
@pytest.mark.skipif(LINUX and os.getuid() == 0,
                    reason='root reads any process')
@pytest.mark.parametrize('name', ['environ', 'mem'])
def test_the_agent_is_closed_to_its_own_user(filled, name):
    _, database = filled
    lock_path, _ = agent.paths(database)
    pid = json.loads(lock_path.read_text())['pid']
    deadline = time.monotonic() + 5
    while not Path(f'/proc/{pid}').exists():
        assert time.monotonic() < deadline
        time.sleep(0.05)
    with pytest.raises(PermissionError):
        with open(f'/proc/{pid}/{name}', 'rb') as handle:
            handle.read(1)
