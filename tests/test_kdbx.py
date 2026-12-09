import json
import os
import subprocess
import sys

import pytest
from construct import Container
from pykeepass import PyKeePass, create_database
from pykeepass.kdbx_parsing import kdbx4

from keenv.uri import parse
from keenv.vault import Vault, WrongCredentials

PASSWORD = 'correct horse battery staple'
SECRET = 's3cr3t-value'
CIPHERS = ('aes256', 'chacha20', 'twofish')
KDFS = ('argon2', 'argon2id', 'aeskdf')

# Cheap enough to build a dozen databases per run; nothing here is a secret.
ARGON2_MEMORY = 1024 * 1024
ARGON2_ITERATIONS = 2
AES_ROUNDS = 1000


def _entry(kind, key, value, after):
    return Container(type=kind, key=key, value=value, next_byte=after)


def _set_kdf(database, kdf):
    data = database.kdbx.header.value.dynamic_header.kdf_parameters.data
    if kdf == 'aeskdf':
        data.dict = Container({
            '$UUID': _entry(0x42, '$UUID', kdbx4.kdf_uuids[kdf], 0x05),
            'R': _entry(0x05, 'R', AES_ROUNDS, 0x42),
            'S': _entry(0x42, 'S', os.urandom(32), 0x00),
        })
        return
    params = data.dict
    params['$UUID'].value = kdbx4.kdf_uuids[kdf]
    params['M'].value = ARGON2_MEMORY
    params['I'].value = ARGON2_ITERATIONS


def build(path, password=PASSWORD, keyfile=None, cipher='aes256',
          kdf='argon2id', fill=None):
    """A throwaway KDBX 4 database in one cipher and KDF, filled by `fill`."""
    database = create_database(str(path), password=password,
                               keyfile=str(keyfile) if keyfile else None)
    database.kdbx.header.value.dynamic_header.cipher_id.data = cipher
    _set_kdf(database, kdf)
    group = database.add_group(database.root_group, 'Ops')
    database.add_entry(group, 'api', 'robot', SECRET)
    if fill:
        fill(database, group)
    database.save()
    return path


def resolve(path, reference, password=PASSWORD, keyfile=None):
    return Vault(path, keyfile, password).field(parse(reference))


@pytest.mark.parametrize('cipher', CIPHERS)
@pytest.mark.parametrize('kdf', KDFS)
def test_every_cipher_and_kdf_opens(tmp_path, cipher, kdf):
    path = build(tmp_path / f'{cipher}-{kdf}.kdbx', cipher=cipher, kdf=kdf)
    header = PyKeePass(str(path), password=PASSWORD).kdbx.header.value
    assert header.dynamic_header.cipher_id.data == cipher
    assert resolve(path, 'keenv://Ops/api/password') == SECRET


def test_a_key_file_alone_opens(tmp_path, keyfile):
    path = build(tmp_path / 'k.kdbx', password=None, keyfile=keyfile)
    assert resolve(path, 'keenv://Ops/api/password', None, keyfile) == SECRET


def test_a_password_and_a_key_file_open_together(tmp_path, keyfile):
    path = build(tmp_path / 'pk.kdbx', keyfile=keyfile)
    assert resolve(path, 'keenv://Ops/api/username',
                   keyfile=keyfile) == 'robot'
    with pytest.raises(WrongCredentials):
        resolve(path, 'keenv://Ops/api/username')


def test_a_wrong_password_is_named_as_one(tmp_path):
    path = build(tmp_path / 'w.kdbx')
    with pytest.raises(WrongCredentials, match='wrong master password'):
        resolve(path, 'keenv://Ops/api/password', password='nope')


def test_unicode_passwords_and_paths(tmp_path):
    password = 'p\u00e4ssw\u00f6rd-\u5bc6\u7801-\U0001f511'
    group_name = '\u041f\u0440\u043e\u0435\u043a\u0442\u044b'
    title = '\u043a\u043b\u044e\u0447 1'
    field = '\u0442\u043e\u043a\u0435\u043d API'
    value = '\u0437\u043d\u0430\u0447\u0435\u043d\u0438\u0435'

    def fill(database, group):
        projects = database.add_group(database.root_group, group_name)
        entry = database.add_entry(projects, title, 'user', value)
        entry.set_custom_property(field, value[::-1])

    path = build(tmp_path / 'u.kdbx', password=password, fill=fill)
    where = f'keenv://{group_name}/{title}'
    assert resolve(path, f'{where}/password', password) == value
    assert resolve(path, f'{where}/username', password) == 'user'
    assert resolve(path, f'{where}/{field}', password) == value[::-1]


def test_every_standard_field(tmp_path):
    def fill(database, group):
        database.add_entry(group, 'full', 'user', 'pass',
                           url='https://example.com', notes='line 1\nline 2')

    path = build(tmp_path / 's.kdbx', fill=fill)
    expected = {
        'username': 'user', 'password': 'pass', 'url': 'https://example.com',
        'notes': 'line 1\nline 2', 'title': 'full',
    }
    for field, value in expected.items():
        assert resolve(path, f'keenv://Ops/full/{field}') == value


def test_an_empty_field_is_an_empty_value(tmp_path):
    def fill(database, group):
        entry = database.add_entry(group, 'bare', 'user', 'pass')
        entry.set_custom_property('blank', '')

    path = build(tmp_path / 'e.kdbx', fill=fill)
    assert resolve(path, 'keenv://Ops/bare/notes') == ''
    assert resolve(path, 'keenv://Ops/bare/url') == ''
    assert resolve(path, 'keenv://Ops/bare/blank') == ''


def test_a_custom_field_that_is_not_there_is_an_error(tmp_path):
    path = build(tmp_path / 'm.kdbx')
    with pytest.raises(ValueError, match='has no nope field'):
        resolve(path, 'keenv://Ops/api/nope')


def test_a_missing_entry_is_an_error(tmp_path):
    path = build(tmp_path / 'n.kdbx')
    with pytest.raises(ValueError, match='no entry at Ops/gone'):
        resolve(path, 'keenv://Ops/gone/password')


def test_two_entries_at_one_path_are_refused(tmp_path):
    def fill(database, group):
        database.add_entry(group, 'twin', 'a', 'first')
        database.add_entry(group, 'twin', 'b', 'second')

    path = build(tmp_path / 'd.kdbx', fill=fill)
    with pytest.raises(ValueError, match='2 entries at Ops/twin') as raised:
        resolve(path, 'keenv://Ops/twin/password')
    assert 'first' not in str(raised.value)
    assert 'second' not in str(raised.value)


def test_the_same_title_in_another_group_is_no_twin(tmp_path):
    def fill(database, group):
        other = database.add_group(database.root_group, 'Dev')
        database.add_entry(other, 'api', 'dev', 'dev-secret')

    path = build(tmp_path / 'g.kdbx', fill=fill)
    assert resolve(path, 'keenv://Ops/api/password') == SECRET
    assert resolve(path, 'keenv://Dev/api/password') == 'dev-secret'


def test_a_long_value_comes_back_whole(tmp_path):
    long_value = 'x' * 65536

    def fill(database, group):
        database.add_entry(group, 'long', 'user', long_value)

    path = build(tmp_path / 'l.kdbx', fill=fill)
    assert resolve(path, 'keenv://Ops/long/password') == long_value


@pytest.mark.skipif(sys.platform == 'win32', reason='keenv run execs on POSIX')
def test_special_characters_reach_the_command_unchanged(tmp_path, keyfile):
    awkward = 'q"uo\'te $HOME `id` \\ = # ; | \n second line \t end'

    def fill(database, group):
        database.add_entry(group, 'odd', 'user', awkward)

    path = build(tmp_path / 'o.kdbx', password=None, keyfile=keyfile,
                 fill=fill)
    env = tmp_path / 'odd.env'
    env.write_text('ODD=keenv://Ops/odd/password\n', encoding='utf-8')
    environment = {name: value for name, value in os.environ.items()
                   if not name.startswith('KEENV_')}
    result = subprocess.run(
        [sys.executable, '-m', 'keenv', 'run', '-c',
         str(tmp_path / 'absent.yaml'), '-e', str(env), '--vault', str(path),
         '--keyfile', str(keyfile), '--', sys.executable, '-c',
         'import json, os; print(json.dumps(os.environ["ODD"]))'],
        capture_output=True, text=True, check=False, env=environment,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == awkward
