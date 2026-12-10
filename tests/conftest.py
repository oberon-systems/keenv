import sys

import pytest
from pykeepass import create_database

# These drive sh, fork, pty and AF_UNIX, none of which Windows has.
collect_ignore = [
    'test_agent.py', 'test_agent_concurrency.py', 'test_cli.py',
    'test_conf.py', 'test_leakage.py', 'test_unlock.py', 'test_vault.py',
] if sys.platform == 'win32' else []

ACCESS_KEY = 'r2-access-key-id'
SECRET_KEY = 'r2-secret-access-key'
TOKEN = 'a-custom-attribute'


@pytest.fixture(name='isolated', autouse=True)
def isolated_fixture(tmp_path, monkeypatch):
    """Keep the user's own global config and cache out, and PyPI unasked."""
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg-config'))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'xdg-cache'))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'appdata'))
    monkeypatch.setenv('KEENV_NO_UPDATE_CHECK', '1')
    monkeypatch.delenv('KEENV_VAULT', raising=False)
    monkeypatch.delenv('KEENV_KEYFILE', raising=False)


@pytest.fixture(name='keyfile')
def keyfile_fixture(tmp_path):
    path = tmp_path / 'oberon.keyx'
    path.write_bytes(b'not-a-real-key-file-just-bytes')
    return path


@pytest.fixture(name='vault_path')
def vault_path_fixture(tmp_path, keyfile):
    """One entry, opened by key file so no test ever needs a tty."""
    path = tmp_path / 'oberon.kdbx'
    database = create_database(str(path), keyfile=str(keyfile))

    oberon = database.add_group(database.root_group, 'Oberon')
    r2 = database.add_group(oberon, 'R2')
    entry = database.add_entry(
        r2, 'indech-state', username=ACCESS_KEY, password=SECRET_KEY,
    )
    entry.set_custom_property('api-token', TOKEN)
    database.save()

    return path


@pytest.fixture(name='config_file')
def config_file_fixture(tmp_path, vault_path):
    path = tmp_path / 'keenv.yaml'
    path.write_text(
        f'vault: {vault_path}\n'
        'env:\n'
        '  AWS_ACCESS_KEY_ID:\n'
        '    entry: Oberon/R2/indech-state\n'
        '    field: username\n'
        '  AWS_SECRET_ACCESS_KEY:\n'
        '    entry: Oberon/R2/indech-state\n'
        '    field: password\n',
        encoding='utf-8',
    )
    return path
