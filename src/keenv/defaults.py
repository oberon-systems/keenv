"""The user's global config: defaults under every keenv.yaml and .env."""

import os
import re
import sys
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

KEYS = ('vault', 'keyfile', 'ask_password', 'update_check')
PATHS = ('vault', 'keyfile')


class Defaults(BaseModel):
    """The schema of the global config. Anything else in it is refused."""

    model_config = ConfigDict(extra='forbid')

    vault: Path | None = None
    keyfile: Path | None = None
    ask_password: bool = False
    update_check: bool = True

    @field_validator('vault', 'keyfile')
    @classmethod
    def _absolute(cls, value: Path | None) -> Path | None:
        if value is None:
            return None
        value = value.expanduser()
        if not value.is_absolute():
            raise ValueError(
                'must be an absolute path or start with ~, the global '
                'config is read from every directory',
            )
        return value


def path() -> Path:
    if sys.platform == 'win32':
        base = os.environ.get('APPDATA') or Path.home()
    else:
        base = os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config'
    return Path(base) / 'keenv' / 'config.yaml'


def _refuse_ttl(where: Path) -> ValueError:
    return ValueError(
        f'{where}: ttl is read from keenv.yaml and .env only, so that '
        'nothing outside the project starts remembering a master password',
    )


def _document(text: str, where: Path) -> dict:
    try:
        document = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f'{where}: {exc}') from exc
    if not isinstance(document, dict):
        raise ValueError(f'{where}: not a mapping of key: value')
    return document


def parse(text: str, where: Path) -> tuple[Defaults, set[str]]:
    """The defaults a config text holds, and which keys it sets."""
    document = _document(text, where)
    if 'ttl' in document:
        raise _refuse_ttl(where)
    try:
        model = Defaults.model_validate(document)
    except ValidationError as exc:
        problems = [
            '  {}: {}'.format(
                '.'.join(str(part) for part in item['loc']) or '<root>',
                item['msg'],
            )
            for item in exc.errors()
        ]
        raise ValueError('\n'.join([f'{where}:', *problems])) from exc
    return model, set(model.model_fields_set)


def load() -> tuple[Defaults, set[str]]:
    """The global config, or the built-in defaults when there is none."""
    where = path()
    if not where.is_file():
        return Defaults(), set()
    return parse(where.read_text(encoding='utf-8'), where)


def _known(key: str) -> None:
    if key == 'ttl':
        raise _refuse_ttl(path())
    if key not in KEYS:
        raise ValueError(
            f'unknown setting {key!r}; the global config takes '
            f'{", ".join(KEYS)}',
        )


def get(key: str) -> Path | bool | None:
    _known(key)
    return getattr(load()[0], key)


def _span(lines: list[str], key: str) -> tuple[int, int] | None:
    """Where a top-level key sits, its indented continuation included."""
    head = re.compile(rf'^{re.escape(key)}\s*:')
    for start, line in enumerate(lines):
        if head.match(line):
            end = start + 1
            while end < len(lines) and lines[end][:1] in (' ', '\t'):
                end += 1
            return start, end
    return None


def _write(text: str) -> Path:
    where = path()
    where.parent.mkdir(parents=True, exist_ok=True)
    temporary = where.with_name(f'{where.name}.{os.getpid()}')
    temporary.write_text(text, encoding='utf-8')
    os.replace(temporary, where)
    return where


def _current() -> list[str]:
    where = path()
    if not where.is_file():
        return []
    return where.read_text(encoding='utf-8').splitlines()


def set_value(key: str, raw: str) -> Path:
    """Change one key and keep every other line, refusing a bad result."""
    _known(key)
    where = path()
    raw = raw.strip()
    if not raw:
        raise ValueError(f'{key} needs a value; to drop it, use unset')
    typed, _ = parse(yaml.safe_dump({key: raw}), where)
    value = raw if key in PATHS else getattr(typed, key)
    line = yaml.safe_dump({key: value}, default_flow_style=False).rstrip()

    lines = _current()
    span = _span(lines, key)
    if span is None:
        lines.append(line)
    else:
        lines[span[0]:span[1]] = [line]
    text = '\n'.join(lines) + '\n'
    parse(text, where)
    return _write(text)


def unset(key: str) -> bool:
    """Drop one key, known or not, and say whether it was there."""
    lines = _current()
    span = _span(lines, key)
    if span is None:
        return False
    del lines[span[0]:span[1]]
    _write('\n'.join(lines) + '\n' if lines else '')
    return True
