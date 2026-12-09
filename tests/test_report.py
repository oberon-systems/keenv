import json

import pytest
from conftest import ACCESS_KEY, SECRET_KEY, TOKEN

from keenv import cli

SECRETS = (ACCESS_KEY, SECRET_KEY, TOKEN)


@pytest.fixture(autouse=True)
def clean_environment_fixture(monkeypatch):
    monkeypatch.delenv('KEENV_VAULT', raising=False)
    monkeypatch.delenv('KEENV_KEYFILE', raising=False)


def run(capsys, *arguments):
    code = cli.main([*arguments, '--no-color'])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_check_json_describes_every_variable(config_file, keyfile, tmp_path,
                                             capsys):
    code, out, _ = run(capsys, 'check', '--json', '-c', str(config_file),
                       '-e', str(tmp_path / 'absent.env'),
                       '--keyfile', str(keyfile))
    report = json.loads(out)
    assert code == 0
    assert report['resolved'] == 2 and report['failed'] == 0
    secret = next(row for row in report['variables']
                  if row['name'] == 'AWS_SECRET_ACCESS_KEY')
    assert secret == {
        'name': 'AWS_SECRET_ACCESS_KEY',
        'source': str(config_file),
        'reference': 'keenv://Oberon/R2/indech-state/Password',
        'resolved': True,
        'length': len(SECRET_KEY),
    }
    for value in SECRETS:
        assert value not in out


def test_check_json_reports_each_failure_and_carries_on(vault_path, keyfile,
                                                        tmp_path, capsys):
    env = tmp_path / 'mixed.env'
    env.write_text('GOOD=keenv://Oberon/R2/indech-state/password\n'
                   'BAD=keenv://Oberon/R2/indech-state/nope\n'
                   'PLAIN=hello\n')
    code, out, _ = run(capsys, 'check', '--json', '-c',
                       str(tmp_path / 'absent.yaml'), '-e', str(env),
                       '--vault', str(vault_path), '--keyfile', str(keyfile))
    report = json.loads(out)
    rows = {row['name']: row for row in report['variables']}
    assert code == 1
    assert report['resolved'] == 2 and report['failed'] == 1
    assert rows['BAD']['resolved'] is False and 'nope' in rows['BAD']['error']
    assert rows['PLAIN']['reference'] is None
    assert rows['PLAIN']['length'] == 5
    for value in SECRETS:
        assert value not in out


def test_check_json_turns_a_config_error_into_json(tmp_path, capsys):
    config = tmp_path / 'keenv.yaml'
    config.write_text('vualt: x\n')
    code, out, _ = run(capsys, 'check', '--json', '-c', str(config))
    assert code == 1
    assert 'vualt' in json.loads(out)['error']


def test_inspect_shows_a_reference_and_its_length(config_file, keyfile,
                                                  tmp_path, capsys):
    code, out, _ = run(capsys, 'inspect', 'AWS_SECRET_ACCESS_KEY',
                       '-c', str(config_file),
                       '-e', str(tmp_path / 'absent.env'),
                       '--keyfile', str(keyfile))
    assert code == 0
    assert 'Entry:      Oberon/R2/indech-state' in out
    assert 'Field:      Password' in out
    assert 'Resolved:   yes' in out
    assert f'Length:     {len(SECRET_KEY)} chars' in out
    for value in SECRETS:
        assert value not in out


def test_inspect_shows_a_literal_without_opening_anything(tmp_path, capsys):
    env = tmp_path / 'plain.env'
    env.write_text('TF_LOG=INFO\n')
    code, out, _ = run(capsys, 'inspect', 'TF_LOG',
                       '-c', str(tmp_path / 'absent.yaml'), '-e', str(env))
    assert code == 0
    assert 'Reference:  none, a literal' in out
    assert 'Length:     4 chars' in out


def test_inspect_names_a_close_match_for_a_typo(config_file, tmp_path,
                                                capsys):
    code, _, err = run(capsys, 'inspect', 'AWS_SECRET_ACCES_KEY',
                       '-c', str(config_file),
                       '-e', str(tmp_path / 'absent.env'))
    assert code == 1
    assert 'did you mean AWS_SECRET_ACCESS_KEY' in err


def test_inspect_reports_a_field_that_is_not_there(vault_path, keyfile,
                                                   tmp_path, capsys):
    env = tmp_path / 'bad.env'
    env.write_text('BAD=keenv://Oberon/R2/indech-state/nope\n')
    code, out, _ = run(capsys, 'inspect', 'BAD',
                       '-c', str(tmp_path / 'absent.yaml'), '-e', str(env),
                       '--vault', str(vault_path), '--keyfile', str(keyfile))
    assert code == 1
    assert 'Resolved:   no:' in out and 'nope' in out
