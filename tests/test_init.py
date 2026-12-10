from pathlib import Path

import pytest

from keenv import cli, defaults
from keenv.config import load_config, read_env
from keenv.uri import Reference


@pytest.fixture(name='here', autouse=True)
def here_fixture(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('NO_COLOR', '1')
    return tmp_path


def answering(monkeypatch, *answers):
    asked = []
    queue = list(answers)

    def ask(question):
        asked.append(question)
        return queue.pop(0)

    monkeypatch.setattr('builtins.input', ask)
    return asked


def uncomment_example(path):
    text = path.read_text()
    for line in ('# env:', '#   EXAMPLE_TOKEN:', '#     entry: Group/entry',
                 '#     field: password',
                 '# EXAMPLE_TOKEN=keenv://Group/entry/password'):
        text = text.replace(line, line[2:])
    path.write_text(text)


def test_init_asks_for_the_database_and_writes_keenv_yaml(
        here, vault_path, monkeypatch, capsys,
):
    asked = answering(monkeypatch, str(vault_path), '')

    assert cli.main(['init']) == 0

    assert len(asked) == 2
    assert 'wrote keenv.yaml' in capsys.readouterr().out
    settings = load_config(here / 'keenv.yaml').settings
    assert settings.vault == vault_path
    assert settings.keyfile is None


def test_the_keenv_yaml_example_works_once_uncommented(
        here, vault_path, keyfile, monkeypatch,
):
    answering(monkeypatch, str(vault_path), str(keyfile))
    assert cli.main(['init']) == 0

    uncomment_example(here / 'keenv.yaml')
    plan = load_config(here / 'keenv.yaml')

    assert plan.settings.keyfile == keyfile
    assert plan.bindings == {
        'EXAMPLE_TOKEN': Reference(('Group', 'entry'), 'Password'),
    }


def test_init_env_writes_directives_and_an_example(
        here, vault_path, keyfile, monkeypatch,
):
    answering(monkeypatch, str(vault_path), str(keyfile))
    assert cli.main(['init', '--env']) == 0
    assert not (here / 'keenv.yaml').exists()

    bindings, directives = read_env(here / '.env')
    assert bindings == {}
    assert directives == {'vault': vault_path, 'keyfile': keyfile}

    uncomment_example(here / '.env')
    bindings, _ = read_env(here / '.env')
    assert bindings == {
        'EXAMPLE_TOKEN': Reference(('Group', 'entry'), 'Password'),
    }


def test_the_global_vault_is_the_default_answer(
        here, vault_path, monkeypatch,
):
    defaults.set_value('vault', str(vault_path))
    asked = answering(monkeypatch, '', '')

    assert cli.main(['init']) == 0

    assert f'[{vault_path}]' in asked[0]
    assert load_config(here / 'keenv.yaml').settings.vault == vault_path


def test_flags_answer_instead_of_the_questions(
        here, vault_path, monkeypatch,
):
    asked = answering(monkeypatch)

    assert cli.main([
        'init', '--vault', str(vault_path), '--keyfile', '',
    ]) == 0

    assert asked == []
    assert load_config(here / 'keenv.yaml').settings.vault == vault_path


def test_an_existing_file_is_left_alone(here, monkeypatch, capsys):
    (here / 'keenv.yaml').write_text('keep: me\n')
    asked = answering(monkeypatch)

    assert cli.main(['init']) == 1

    assert asked == []
    assert 'already there' in capsys.readouterr().err
    assert (here / 'keenv.yaml').read_text() == 'keep: me\n'


def test_no_database_is_refused_and_nothing_is_written(
        here, monkeypatch, capsys,
):
    answering(monkeypatch, '')

    assert cli.main(['init']) == 1

    assert 'needs the path to the database' in capsys.readouterr().err
    assert not (here / 'keenv.yaml').exists()


def test_closed_input_counts_as_no_answer(here, monkeypatch):
    def closed(question):
        raise EOFError

    monkeypatch.setattr('builtins.input', closed)
    assert cli.main(['init']) == 1
    assert not (here / 'keenv.yaml').exists()


def test_a_database_not_there_yet_is_written_with_a_warning(
        here, monkeypatch, capsys,
):
    answering(monkeypatch, '~/later.kdbx', '')

    assert cli.main(['init']) == 0

    assert 'no such file yet' in capsys.readouterr().err
    settings = load_config(here / 'keenv.yaml').settings
    assert settings.vault == Path.home() / 'later.kdbx'


def test_an_awkward_path_survives_the_yaml(here, monkeypatch):
    awkward = str(here / "my db's: yes.kdbx")
    answering(monkeypatch, awkward, '')

    assert cli.main(['init']) == 0

    assert load_config(here / 'keenv.yaml').settings.vault == Path(awkward)
