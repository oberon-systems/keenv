"""keenv init: a first keenv.yaml or .env, with an example to copy."""

from pathlib import Path

import yaml

from . import defaults, paint

YAML_EXAMPLE = """
# Each variable names an entry and one of its fields: username, password,
# url, notes, title or a custom attribute. Uncomment and edit:
# env:
#   EXAMPLE_TOKEN:
#     entry: Group/entry
#     field: password
"""

ENV_EXAMPLE = """
# A value is a literal or keenv://<entry path>/<field>. Uncomment and edit:
# EXAMPLE_TOKEN=keenv://Group/entry/password
"""


def _ask(question: str, default: str) -> str:
    hint = f' [{default}]' if default else ''
    try:
        answer = input(f'{question}{hint}: ').strip()
    except EOFError:
        answer = ''
    return answer or default


def yaml_text(vault: str, keyfile: str) -> str:
    settings = {'vault': vault, **({'keyfile': keyfile} if keyfile else {})}
    head = yaml.safe_dump(settings, default_flow_style=False, sort_keys=False)
    return '# keenv.yaml, written by keenv init\n' + head + YAML_EXAMPLE


def env_text(vault: str, keyfile: str) -> str:
    lines = ['# .env, written by keenv init', f'# keenv: vault {vault}']
    if keyfile:
        lines.append(f'# keenv: keyfile {keyfile}')
    return '\n'.join(lines) + '\n' + ENV_EXAMPLE


def init(target: Path, as_env: bool, vault: str | None,
         keyfile: str | None) -> Path:
    """Write target, asking for what the flags did not give."""
    if target.exists():
        raise ValueError(f'{target} is already there, keenv init leaves it')
    known, _ = defaults.load()
    if vault is None:
        vault = _ask('Path to the KeePass database', str(known.vault or ''))
    if not vault:
        raise ValueError('keenv init needs the path to the database')
    if keyfile is None:
        keyfile = _ask(
            'Key file, if the database has one (Enter for none)',
            str(known.keyfile or ''),
        )
    if not Path(vault).expanduser().is_file():
        paint.warn(f'keenv: {vault}: no such file yet, written as given')

    text = (env_text if as_env else yaml_text)(vault, keyfile)
    with open(target, 'x', encoding='utf-8') as handle:
        handle.write(text)
    return target
