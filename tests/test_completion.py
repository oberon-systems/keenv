import os
import shutil
import subprocess
import sys
from importlib.metadata import version

import pytest

from keenv import cli, completion

pytestmark = pytest.mark.skipif(sys.platform == 'win32',
                                reason='the scripts are for POSIX shells')


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    monkeypatch.delenv('XDG_DATA_HOME', raising=False)
    monkeypatch.delenv('XDG_CONFIG_HOME', raising=False)


def offered(script, workspace, *words, path=os.environ['PATH']):
    line = ' '.join(f'"{word}"' for word in words)
    run = (f'source {script}; COMP_WORDS=(keenv {line}); '
           f'COMP_CWORD={len(words)}; _keenv; echo "${{COMPREPLY[*]}}"')
    env = {**os.environ, 'PATH': path}
    return subprocess.run(
        ['bash', '-c', run], cwd=workspace, env=env, capture_output=True,
        text=True, check=True,
    ).stdout.split()


@pytest.mark.parametrize('shell', completion.SHELLS)
def test_the_script_carries_every_command_and_option_and_the_version(shell):
    parser = cli._parser()
    script = completion.source(parser, shell)

    assert completion.stamp() in script.splitlines()[:2]
    assert 'python' not in script
    assert '--help' not in script
    for name, command in completion._commands(parser).items():
        assert name in script
        for action in command._actions:
            for opt in action.option_strings:
                if opt not in ('-h', '--help'):
                    assert opt.lstrip('-') in script


def test_bash_tab_offers_the_commands_options_files_and_variables(tmp_path):
    (tmp_path / '.env').write_text('export TF_LOG=INFO\nTOKEN=keenv://a/b\n')
    (tmp_path / 'keenv.yaml').write_text(
        'vault: x.kdbx\nenv:\n  AWS_KEY:\n    entry: a\n    field: b\n',
    )
    (tmp_path / 'work.ovpn').write_text('client\n')
    script = completion.install(cli._parser(), 'bash')

    assert 'completion' in offered(script, tmp_path, '')
    assert 'doctor' in offered(script, tmp_path, '')
    assert offered(script, tmp_path, 'run', '--va') == ['--vault']
    assert offered(script, tmp_path, 'check', '--j') == ['--json']
    assert offered(script, tmp_path, 'completion', '') == ['bash', 'zsh',
                                                           'fish']
    assert offered(script, tmp_path, 'run', '--vault', 'work') == ['work.ovpn']
    assert offered(script, tmp_path, 'conf', 'work') == ['work.ovpn']
    assert sorted(offered(script, tmp_path, 'inspect', '')[:3]) == [
        'AWS_KEY', 'TF_LOG', 'TOKEN',
    ]
    assert 'echo' in offered(script, tmp_path, 'run', '--', 'ech')


def test_completion_installs_where_the_shell_loads_it(tmp_path, capsys):
    assert cli.main(['completion', 'bash']) == 0
    installed = (tmp_path / 'home/.local/share/bash-completion'
                 / 'completions/keenv')
    assert completion.stamp() in installed.read_text()
    assert 'open a new shell' in capsys.readouterr().out


def test_zsh_is_told_where_its_functions_go(tmp_path, capsys):
    assert cli.main(['completion', 'zsh']) == 0
    assert (tmp_path / 'home/.zfunc/_keenv').is_file()
    assert 'fpath+=(~/.zfunc)' in capsys.readouterr().err


def test_fish_goes_under_its_config(tmp_path):
    assert cli.main(['completion', 'fish']) == 0
    assert (tmp_path / 'home/.config/fish/completions/keenv.fish').is_file()


def test_bash_script_rewrites_itself_only_when_keenv_version_names_another_one(
        tmp_path):
    script = completion.install(cli._parser(), 'bash')
    (tmp_path / 'bin').mkdir()
    (tmp_path / 'v').write_text(version('keenv'))
    keenv = tmp_path / 'bin' / 'keenv'
    keenv.write_text(f"""#!/bin/sh
[ "$1" = version ] && echo "keenv, version $(cat {tmp_path / 'v'})" && exit
printf '_keenv() {{ COMPREPLY=(rewritten); }}\\n' > {script}
""")
    keenv.chmod(0o755)
    path = f"{tmp_path / 'bin'}:{os.environ['PATH']}"

    assert 'completion' in offered(script, tmp_path, '', path=path)

    (tmp_path / 'v').write_text('0.0.1')
    assert offered(script, tmp_path, '', path=path) == ['rewritten']


def test_completion_refuses_a_shell_it_cannot_tell(monkeypatch):
    monkeypatch.setenv('SHELL', '/bin/tcsh')
    with pytest.raises(SystemExit) as raised:
        cli.main(['completion'])
    assert raised.value.code == 2


def test_completion_takes_the_login_shell(monkeypatch, tmp_path):
    monkeypatch.setenv('SHELL', '/usr/bin/fish')
    assert cli.main(['completion']) == 0
    assert (tmp_path / 'home/.config/fish/completions/keenv.fish').is_file()


def test_version_names_the_installed_one(capsys):
    assert cli.main(['version']) == 0
    assert capsys.readouterr().out == f"keenv, version {version('keenv')}\n"


@pytest.mark.parametrize('shell, check', [
    ('bash', ['bash', '-n']),
    ('zsh', ['zsh', '-n']),
    ('fish', ['fish', '--no-execute']),
])
def test_the_script_parses_in_its_shell(shell, check, tmp_path):
    if shutil.which(check[0]) is None:
        pytest.skip(f'{check[0]} is not installed')
    script = completion.install(cli._parser(), shell)
    result = subprocess.run([*check, str(script)], capture_output=True,
                            text=True, check=False)
    assert result.returncode == 0, result.stderr
