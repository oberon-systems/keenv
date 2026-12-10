import sys
from pathlib import Path

import pytest

from keenv import cli, conf, defaults
from keenv.config import build, explain

ROOT = Path(Path.home().anchor)
GLOBAL = ROOT / 'global.kdbx'


def write_global(text):
    path = defaults.path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


@pytest.mark.skipif(sys.platform == 'win32', reason='APPDATA there')
def test_the_global_config_lives_under_xdg_config_home(tmp_path):
    assert defaults.path() == tmp_path / 'xdg-config' / 'keenv' / 'config.yaml'


def test_no_global_config_is_the_built_in_defaults():
    assert defaults.load() == (defaults.Defaults(), set())
    assert defaults.get('update_check') is True


def test_the_global_config_is_read_and_expanded():
    write_global('vault: ~/oberon.kdbx\nask_password: yes\n')

    found, given = defaults.load()

    assert found.vault == Path.home() / 'oberon.kdbx'
    assert found.ask_password is True
    assert given == {'vault', 'ask_password'}


@pytest.mark.parametrize(('text', 'complaint'), [
    ('vualt: /oberon.kdbx\n', 'vualt'),
    ('env:\n  TOKEN: x\n', 'env'),
    ('vault: oberon.kdbx\n', 'absolute'),
    ('update_check: maybe\n', 'update_check'),
    ('- vault\n', 'mapping'),
    ('vault: [\n', 'config.yaml'),
])
def test_rubbish_in_the_global_config_is_refused(text, complaint):
    write_global(text)
    with pytest.raises(ValueError, match=complaint):
        defaults.load()


def test_ttl_is_refused_in_the_global_config_and_says_why():
    write_global('ttl: 5m\n')
    with pytest.raises(ValueError, match='keenv.yaml and .env only'):
        defaults.load()
    with pytest.raises(ValueError, match='keenv.yaml and .env only'):
        defaults.set_value('ttl', '5m')


def test_set_creates_the_file_and_its_directory():
    where = defaults.set_value('vault', '~/oberon.kdbx')

    assert where == defaults.path()
    assert defaults.get('vault') == Path.home() / 'oberon.kdbx'


def test_set_changes_one_line_and_keeps_the_rest():
    write_global(
        '# my defaults\n'
        f'vault: {ROOT / "old.kdbx"}  # the old one\n'
        '\n'
        'ask_password: yes\n',
    )

    defaults.set_value('vault', str(ROOT / 'new.kdbx'))

    lines = defaults.path().read_text().splitlines()
    assert lines[0] == '# my defaults'
    assert lines[1].startswith('vault: ')
    assert lines[2:] == ['', 'ask_password: yes']
    assert defaults.get('vault') == ROOT / 'new.kdbx'


def test_set_replaces_a_value_spread_over_lines():
    keyfile = f'keyfile: {ROOT / "oberon.keyx"}'
    write_global(f'vault: >-\n  {ROOT / "long.kdbx"}\n{keyfile}\n')

    defaults.set_value('vault', str(ROOT / 'short.kdbx'))

    lines = defaults.path().read_text().splitlines()
    assert len(lines) == 2
    assert lines[1] == keyfile
    assert defaults.get('vault') == ROOT / 'short.kdbx'


@pytest.mark.parametrize(('given', 'line'), [
    ('off', 'update_check: false'),
    ('Yes', 'update_check: true'),
    ('0', 'update_check: false'),
])
def test_set_writes_a_switch_in_one_spelling(given, line):
    defaults.set_value('update_check', given)
    assert defaults.path().read_text() == line + '\n'


def test_set_keeps_an_awkward_path_as_a_string():
    awkward = ROOT / "my db's: yes.kdbx"
    defaults.set_value('vault', str(awkward))
    assert defaults.get('vault') == awkward


@pytest.mark.parametrize(('key', 'value', 'complaint'), [
    ('vault', 'relative.kdbx', 'absolute'),
    ('update_check', 'maybe', 'update_check'),
    ('vualt', '/oberon.kdbx', 'unknown setting'),
    ('env', 'x', 'unknown setting'),
    ('vault', '  ', 'needs a value'),
])
def test_set_refuses_a_bad_value_and_leaves_the_file(key, value, complaint):
    write_global('ask_password: yes\n')
    with pytest.raises(ValueError, match=complaint):
        defaults.set_value(key, value)
    assert defaults.path().read_text() == 'ask_password: yes\n'


def test_set_refuses_to_build_on_a_broken_file():
    write_global('vualt: /oberon.kdbx\n')
    with pytest.raises(ValueError, match='vualt'):
        defaults.set_value('vault', str(GLOBAL))
    assert defaults.path().read_text() == 'vualt: /oberon.kdbx\n'


def test_unset_drops_one_key_and_can_clear_rubbish():
    write_global(f'# mine\nvualt: typo\nvault: {GLOBAL}\n')

    assert defaults.unset('vualt') is True
    assert defaults.unset('vualt') is False
    assert defaults.path().read_text() == f'# mine\nvault: {GLOBAL}\n'
    assert defaults.get('vault') == GLOBAL


def test_unset_without_a_file_is_nothing_to_do():
    assert defaults.unset('vault') is False
    assert not defaults.path().exists()


def test_the_global_layer_lies_under_keenv_yaml_and_env(tmp_path):
    defaults.set_value('vault', str(GLOBAL))
    defaults.set_value('ask_password', 'yes')
    config = tmp_path / 'keenv.yaml'
    env = tmp_path / '.env'

    assert build(config, [env]).settings.vault == GLOBAL
    assert build(config, [env]).settings.ask_password is True

    config.write_text('vault: /project.kdbx\nask_password: false\n')
    assert build(config, [env]).settings.vault == Path('/project.kdbx')
    assert build(config, [env]).settings.ask_password is False

    env.write_text('# keenv: vault /env.kdbx\n')
    assert build(config, [env]).settings.vault == Path('/env.kdbx')


def test_a_broken_global_config_stops_a_run(tmp_path):
    write_global('ttl: 5m\n')
    with pytest.raises(ValueError, match='ttl'):
        build(tmp_path / 'keenv.yaml', [tmp_path / '.env'])


def test_explain_names_the_layer_of_every_setting(tmp_path, monkeypatch):
    defaults.set_value('vault', str(GLOBAL))
    defaults.set_value('ask_password', 'yes')
    config = tmp_path / 'keenv.yaml'
    config.write_text('ttl: 5m\nask_password: no\n')
    env = tmp_path / '.env'
    env.write_text('# keenv: update_check no\n')
    monkeypatch.setenv('KEENV_KEYFILE', '/oberon.keyx')
    monkeypatch.delenv('KEENV_NO_UPDATE_CHECK')

    plan, sources = explain(config, [env])

    assert sources == {
        'vault': str(defaults.path()),
        'keyfile': 'KEENV_KEYFILE',
        'ttl': str(config),
        'ask_password': str(config),
        'update_check': str(env),
    }
    assert plan.settings.update_check is False


def test_keenv_no_update_check_beats_every_file(tmp_path, monkeypatch):
    monkeypatch.setenv('KEENV_NO_UPDATE_CHECK', '1')
    plan, sources = explain(tmp_path / 'keenv.yaml', [tmp_path / '.env'])

    assert plan.settings.update_check is False
    assert sources['update_check'] == 'KEENV_NO_UPDATE_CHECK'


def test_a_conf_template_falls_back_on_the_global_vault(tmp_path):
    defaults.set_value('vault', str(GLOBAL))
    template = tmp_path / 'work.ovpn'
    template.write_text('client\nkeenv://Oberon/vpn/work/password\n')

    assert conf.load(template).settings.vault == GLOBAL


def test_config_show_prints_every_setting_with_its_layer(
        tmp_path, monkeypatch, capsys,
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('NO_COLOR', '1')
    monkeypatch.delenv('KEENV_NO_UPDATE_CHECK')
    defaults.set_value('vault', str(GLOBAL))
    (tmp_path / 'keenv.yaml').write_text('ttl: 1m\n')

    assert cli.main(['config']) == 0

    rows = {
        line.split()[0]: line.split()[1:]
        for line in capsys.readouterr().out.splitlines()
    }
    assert rows == {
        'vault': [str(GLOBAL), str(defaults.path())],
        'keyfile': ['-', 'default'],
        'ttl': ['60', 'keenv.yaml'],
        'ask_password': ['no', 'default'],
        'update_check': ['yes', 'default'],
    }


def test_config_set_get_unset_and_path(capsys):
    assert cli.main(['config', 'path']) == 0
    assert capsys.readouterr().out == f'{defaults.path()}\n'

    assert cli.main(['config', 'set', 'update_check', 'off']) == 0
    assert 'update_check set in' in capsys.readouterr().out

    assert cli.main(['config', 'get', 'update_check']) == 0
    assert capsys.readouterr().out == 'no\n'

    assert cli.main(['config', 'unset', 'update_check']) == 0
    assert 'dropped' in capsys.readouterr().out

    assert cli.main(['config', 'get', 'update_check']) == 0
    assert capsys.readouterr().out == 'yes\n'

    assert cli.main(['config', 'unset', 'update_check']) == 0
    assert 'is not in' in capsys.readouterr().err


@pytest.mark.parametrize(('argv', 'code', 'complaint'), [
    (['config', 'set', 'ttl', '5m'], 1, 'keenv.yaml and .env only'),
    (['config', 'get', 'vualt'], 1, 'unknown setting'),
    (['config', 'get'], cli.USAGE_ERROR, 'needs a setting'),
    (['config', 'set', 'vault'], cli.USAGE_ERROR, 'needs a value'),
])
def test_config_refuses_with_a_line(argv, code, complaint, capsys):
    assert cli.main(argv) == code
    assert complaint in capsys.readouterr().err
    assert not defaults.path().exists()
