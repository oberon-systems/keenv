import pytest
from conftest import SECRET_KEY
from pykeepass import create_database

from keenv import cli, conf
from keenv.config import build, load_config

PASSWORD = 'the-second-factor'


def write(path, text):
    path.write_text(text, encoding='utf-8')
    return path


@pytest.fixture(name='both')
def both_fixture(tmp_path, keyfile, monkeypatch):
    """A database that wants the key file and the master password."""
    monkeypatch.delenv('KEENV_VAULT', raising=False)
    monkeypatch.delenv('KEENV_KEYFILE', raising=False)
    path = tmp_path / 'both.kdbx'
    database = create_database(str(path), password=PASSWORD,
                               keyfile=str(keyfile))
    group = database.add_group(database.root_group, 'Oberon')
    database.add_entry(group, 'state', username='user', password=SECRET_KEY)
    database.save()
    write(tmp_path / 'both.env', 'SECRET=keenv://Oberon/state/password\n')
    return path


@pytest.fixture(name='asked')
def asked_fixture(monkeypatch):
    seen = []

    def answer(path):
        seen.append(path)
        return PASSWORD

    monkeypatch.setattr(cli, 'prompt_password', answer)
    return seen


def _check(tmp_path, both, keyfile, *extra):
    return cli.main([
        'check', '-c', str(tmp_path / 'absent.yaml'),
        '-e', str(tmp_path / 'both.env'), '--vault', str(both),
        '--keyfile', str(keyfile), '--no-color', *extra,
    ])


def test_off_by_default(tmp_path):
    assert load_config(tmp_path / 'keenv.yaml').settings.ask_password is False


def test_keenv_yaml_turns_it_on(tmp_path):
    config = write(tmp_path / 'keenv.yaml', 'ask_password: true\n')
    assert load_config(config).settings.ask_password is True


@pytest.mark.parametrize('value, expected', [
    ('yes', True), ('on', True), ('true', True),
    ('no', False), ('off', False), ('false', False),
])
def test_a_directive_turns_it_on_or_off(tmp_path, value, expected):
    config = write(tmp_path / 'keenv.yaml', 'ask_password: true\n')
    env = write(tmp_path / '.env', f'# keenv: ask_password {value}\n')
    assert build(config, [env]).settings.ask_password is expected


def test_a_directive_that_is_not_yes_or_no_is_an_error(tmp_path):
    env = write(tmp_path / '.env', '# keenv: ask_password maybe\n')
    with pytest.raises(ValueError, match='not yes or no'):
        build(tmp_path / 'keenv.yaml', [env])


def test_the_flag_turns_it_on(tmp_path):
    plan = build(tmp_path / 'keenv.yaml', [tmp_path / '.env'],
                 ask_password=True)
    assert plan.settings.ask_password is True


def test_a_conf_template_takes_it(tmp_path):
    template = write(
        tmp_path / 'work.conf',
        '# keenv: ask_password yes\nkeenv://Oberon/state/password\n',
    )
    assert conf.load(template).settings.ask_password is True


def test_the_key_file_alone_names_the_way_out(tmp_path, both, keyfile,
                                              asked, capsys):
    assert _check(tmp_path, both, keyfile) == 1
    assert 'ask_password' in capsys.readouterr().err
    assert asked == []


def test_the_flag_opens_a_database_that_wants_both(tmp_path, both, keyfile,
                                                   asked, capsys):
    assert _check(tmp_path, both, keyfile, '--ask-password') == 0
    assert asked == [both]
    assert SECRET_KEY not in capsys.readouterr().out


def test_keenv_yaml_opens_a_database_that_wants_both(tmp_path, both, keyfile,
                                                     asked):
    config = write(tmp_path / 'keenv.yaml', 'ask_password: true\n')
    code = cli.main([
        'check', '-c', str(config), '-e', str(tmp_path / 'both.env'),
        '--vault', str(both), '--keyfile', str(keyfile),
    ])
    assert code == 0
    assert asked == [both]


def test_without_a_key_file_it_changes_nothing(tmp_path, asked, monkeypatch):
    opened = []
    monkeypatch.setattr(
        cli, 'Vault',
        lambda path, keyfile=None, password=None: opened.append(password),
    )
    cli._plain(tmp_path / 'x.kdbx', None, True)
    assert asked == []
    assert opened == [None]
