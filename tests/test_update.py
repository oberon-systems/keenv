import io
import json
import sys
import time

import pytest

from keenv import agent, cli, defaults, update
from keenv.config import Plan, Settings
from keenv.uri import parse

CURRENT = update.version('keenv')
NEWER = '999.0.0'
NOTICE = f'{NEWER} is out, this is {CURRENT}'


@pytest.fixture(name='spawned', autouse=True)
def spawned_fixture(isolated, monkeypatch, capsys):
    monkeypatch.delenv('KEENV_NO_UPDATE_CHECK', raising=False)
    monkeypatch.delenv('CI', raising=False)
    monkeypatch.setenv('NO_COLOR', '1')
    monkeypatch.setattr(update, '_terminal', lambda: True)
    calls = []
    monkeypatch.setattr(update, '_spawn', lambda: calls.append(True))
    return calls


def cache(latest, age=0.0):
    path = update.cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'checked': time.time() - age,
                                'latest': latest}))


def runtime(tmp_path, monkeypatch):
    run = tmp_path / 'run'
    run.mkdir(mode=0o700)
    run.chmod(0o700)
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(run))
    (run / 'keenv').mkdir(mode=0o700)
    (run / 'keenv').chmod(0o700)


@pytest.mark.parametrize(('latest', 'current', 'expected'), [
    ('0.7.2', '0.7.1', True),
    ('0.10.0', '0.9.9', True),
    ('1.0', '0.99.99', True),
    ('0.7.1', '0.7.1', False),
    ('0.7.0', '0.7.1', False),
    ('1.0.0rc1', '0.7.1', False),
    ('', '0.7.1', False),
    ('0.8.0', 'dev', False),
])
def test_only_a_plain_higher_release_is_newer(latest, current, expected):
    assert update.newer(latest, current) is expected


def test_a_newer_release_in_the_cache_is_announced(capsys, spawned):
    cache(NEWER)
    update.notify(Settings(None, None))

    err = capsys.readouterr().err
    assert NOTICE in err
    assert 'pip install -U keenv' in err
    assert spawned == []


def test_the_running_release_says_nothing(capsys):
    cache(CURRENT)
    update.notify(Settings(None, None))
    assert capsys.readouterr().err == ''


def test_a_stale_cache_refreshes_in_the_background(capsys, spawned):
    cache(NEWER, age=2 * update.INTERVAL)
    update.notify(Settings(None, None))

    assert spawned == [True]
    assert NOTICE in capsys.readouterr().err
    checked = json.loads(update.cache_path().read_text())['checked']
    assert time.time() - checked < 60


def test_no_cache_refreshes_once_a_day_and_says_nothing(capsys, spawned):
    update.notify(Settings(None, None))
    update.notify(Settings(None, None))

    assert spawned == [True]
    assert capsys.readouterr().err == ''


@pytest.mark.parametrize('opt_out', [
    'KEENV_NO_UPDATE_CHECK', 'CI', 'tty', 'setting',
])
def test_an_opt_out_or_no_terminal_says_nothing_and_asks_nothing(
        opt_out, capsys, spawned, monkeypatch,
):
    cache(NEWER, age=2 * update.INTERVAL)
    settings = Settings(None, None)
    if opt_out == 'tty':
        monkeypatch.setattr(update, '_terminal', lambda: False)
    elif opt_out == 'setting':
        settings = settings._replace(update_check=False)
    else:
        monkeypatch.setenv(opt_out, '1')

    update.notify(settings)

    assert capsys.readouterr().err == ''
    assert spawned == []


@pytest.mark.skipif(sys.platform == 'win32', reason='no agent on Windows')
def test_an_agent_lock_file_keeps_a_pin_run_quiet(
        tmp_path, monkeypatch, capsys, spawned,
):
    runtime(tmp_path, monkeypatch)
    vault = tmp_path / 'oberon.kdbx'
    agent.paths(vault)[0].touch()
    cache(NEWER, age=2 * update.INTERVAL)

    update.notify(Settings(vault, None))

    assert capsys.readouterr().err == ''
    assert spawned == []


@pytest.mark.skipif(sys.platform == 'win32', reason='no agent on Windows')
def test_without_an_agent_a_password_run_is_told(
        tmp_path, monkeypatch, capsys,
):
    runtime(tmp_path, monkeypatch)
    cache(NEWER)
    update.notify(Settings(tmp_path / 'oberon.kdbx', None))
    assert NOTICE in capsys.readouterr().err


def test_refresh_remembers_what_pypi_names(monkeypatch):
    asked = []

    def answer(request, timeout):
        asked.append((request.full_url, timeout))
        return io.BytesIO(json.dumps({'info': {'version': '9.9.9'}}).encode())

    monkeypatch.setattr(update.urllib.request, 'urlopen', answer)
    update.refresh()

    assert asked == [(update.URL, update.TIMEOUT)]
    assert json.loads(update.cache_path().read_text())['latest'] == '9.9.9'


def test_a_broken_cache_is_taken_for_none(capsys, spawned):
    update.cache_path().parent.mkdir(parents=True)
    update.cache_path().write_text('{not json')
    update.notify(Settings(None, None))

    assert spawned == [True]
    assert capsys.readouterr().err == ''


def test_version_announces_it(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    cache(NEWER)

    assert cli.main(['version']) == 0
    captured = capsys.readouterr()
    assert captured.out == f'keenv, version {CURRENT}\n'
    assert NOTICE in captured.err


def test_version_off_a_terminal_is_what_completion_reads(
        tmp_path, monkeypatch, capsys, spawned,
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(update, '_terminal', lambda: False)
    cache(NEWER, age=2 * update.INTERVAL)

    assert cli.main(['version']) == 0
    assert capsys.readouterr().err == ''
    assert spawned == []


@pytest.mark.parametrize('layer', ['global', 'keenv.yaml', '.env'])
def test_update_check_off_in_any_layer_silences_version(
        layer, tmp_path, monkeypatch, capsys,
):
    monkeypatch.chdir(tmp_path)
    cache(NEWER)
    if layer == 'global':
        defaults.set_value('update_check', 'no')
    elif layer == 'keenv.yaml':
        (tmp_path / 'keenv.yaml').write_text('update_check: false\n')
    else:
        (tmp_path / '.env').write_text('# keenv: update_check no\n')

    assert cli.main(['version']) == 0
    assert capsys.readouterr().err == ''


def test_version_still_answers_beside_a_broken_keenv_yaml(
        tmp_path, monkeypatch, capsys,
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'keenv.yaml').write_text('vualt: typo\n')
    cache(NEWER)

    assert cli.main(['version']) == 0
    assert NOTICE in capsys.readouterr().err


def test_completion_never_announces_it(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('XDG_DATA_HOME', str(tmp_path / 'data'))
    cache(NEWER)

    assert cli.main(['completion', 'bash']) == 0
    assert 'is out' not in capsys.readouterr().err


def test_opening_a_database_announces_it_first(tmp_path, monkeypatch, capsys):
    opened = []
    monkeypatch.setattr(
        cli, '_open',
        lambda settings, spawning: opened.append(capsys.readouterr().err),
    )
    cache(NEWER)
    plan = Plan(
        Settings(tmp_path / 'oberon.kdbx', None),
        {'TOKEN': parse('keenv://Oberon/R2/indech-state/password')},
        {},
    )

    cli._open_for(plan, spawning=True)

    assert NOTICE in opened[0]
