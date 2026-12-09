"""Where the variables come from: keenv.yaml and .env, merged into a plan."""

import os
import re
from pathlib import Path
from typing import NamedTuple

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from .uri import Reference, from_entry, is_reference, parse

DEFAULT_CONFIG = Path('keenv.yaml')
DEFAULT_ENV = Path('.env')

# `export ` is accepted so a .env can also be sourced by hand. An inline `#`
# is not a comment: a secret may legitimately contain one.
ENV_LINE = re.compile(
    r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$',
)

# What a shell would expand while sourcing the same file, and nothing more:
# ${NAME}, ${NAME:-default} and $NAME, with \$ standing for the dollar itself.
EXPANSION = re.compile(
    r'\\(?P<escaped>\$)'
    r'|\$\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)(?::-(?P<default>[^}]*))?\}'
    r'|\$(?P<bare>[A-Za-z_][A-Za-z0-9_]*)',
)

# `# keenv: vault ~/oberon.kdbx` - a plain comment to whatever else reads it.
DIRECTIVE = re.compile(r'^\s*#\s*keenv:\s*(\S*)\s*(.*?)\s*$')

DIRECTIVES = ('vault', 'keyfile', 'ttl', 'ask_password')

SWITCHES = {
    'yes': True, 'true': True, 'on': True, '1': True,
    'no': False, 'false': False, 'off': False, '0': False,
}

# The ceiling is deliberate: a remembered master password is a liability
# that grows with the time it is kept, so the choice is not left open.
TTL_CAP = 900

DURATION = re.compile(r'^(\d+)([sm]?)$')

Binding = Reference | str


def parse_ttl(value: str | int) -> int:
    """Read `30s`, `5m` or a bare count of seconds, within the ceiling."""
    match = DURATION.match(str(value).strip())
    if not match:
        raise ValueError(
            f'not a duration: {value!r}; write it as 30s, 5m or 900',
        )

    amount = int(match.group(1))
    seconds = amount * 60 if match.group(2) == 'm' else amount
    if seconds > TTL_CAP:
        raise ValueError(
            f'must not exceed {TTL_CAP // 60}m, which is the longest '
            'keenv will remember a master password',
        )
    return seconds


def parse_switch(value: str) -> bool:
    """Read yes or no, in any of the usual spellings."""
    try:
        return SWITCHES[value.strip().lower()]
    except KeyError:
        raise ValueError(f'not yes or no: {value!r}') from None


def directive(
    match: re.Match[str],
    known: tuple[str, ...] = DIRECTIVES,
) -> tuple[str, Path | int | bool]:
    """Read one `# keenv:` line: a path, a duration for ttl, yes or no."""
    name, value = match.group(1), match.group(2)
    if name not in known:
        raise ValueError(
            f'unknown keenv directive {name!r}; '
            f'only {", ".join(known)} are known',
        )
    if not value:
        kind = {'ttl': 'duration', 'ask_password': 'yes or no'}.get(
            name, 'path',
        )
        raise ValueError(f'keenv directive {name} needs a {kind}')
    if name == 'ttl':
        return name, parse_ttl(value)
    if name == 'ask_password':
        return name, parse_switch(value)
    return name, Path(value).expanduser()


class EntrySpec(BaseModel):
    """One variable in keenv.yaml: which entry, and which field of it."""

    model_config = ConfigDict(extra='forbid')

    entry: str
    field: str

    @field_validator('entry', 'field')
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError('must not be empty')
        return value


class ConfigFile(BaseModel):
    """The schema of keenv.yaml. Unknown keys are typos, so they fail."""

    model_config = ConfigDict(extra='forbid')

    vault: Path | None = None
    keyfile: Path | None = None
    ttl: int = 0
    ask_password: bool = False
    env_files: list[Path] = []
    env: dict[str, EntrySpec] = {}

    @field_validator('vault', 'keyfile')
    @classmethod
    def _expand(cls, value: Path | None) -> Path | None:
        return value.expanduser() if value else None

    @field_validator('env_files')
    @classmethod
    def _expand_each(cls, value: list[Path]) -> list[Path]:
        return [path.expanduser() for path in value]

    @field_validator('env')
    @classmethod
    def _names(cls, value: dict[str, EntrySpec]) -> dict[str, EntrySpec]:
        for name in value:
            if not name or '=' in name or '\0' in name:
                raise ValueError(
                    f'{name!r} cannot be an environment variable name',
                )
        return value

    @field_validator('ttl', mode='before')
    @classmethod
    def _duration(cls, value: str | int) -> int:
        return parse_ttl(value)


class Settings(NamedTuple):
    """Which database to open, how, and how long to remember it.

    ask_password: the database wants the master password as well as the
    key file, which on its own would be taken to be enough.
    """

    vault: Path | None
    keyfile: Path | None
    ttl: int = 0
    ask_password: bool = False


class Plan(NamedTuple):
    """The database, the environment to build, and where each came from."""

    settings: Settings
    bindings: dict[str, Binding]
    origins: dict[str, str]
    env_files: tuple[Path, ...] = ()


def _expand(value: str | None) -> Path | None:
    return Path(value).expanduser() if value else None


def lines(text: str) -> list[str]:
    """Split on newlines alone, as a shell does; splitlines also breaks on
    form feeds, NEL and U+2028, which a value may well hold."""
    parts = text.split('\n')
    if parts[-1] == '':
        parts.pop()
    return [part.removesuffix('\r') for part in parts]


def _unquote(value: str) -> tuple[str, str]:
    """The value without its quotes, and the quote it was written with."""
    quoted = len(value) >= 2 and value[0] == value[-1]
    if quoted and value[0] in ('"', "'"):
        return value[1:-1], value[0]
    return value, ''


def expand(value: str, source: dict[str, Binding]) -> str:
    """Substitute ${NAME}, ${NAME:-default} and $NAME out of `source`.

    A name that is not set expands to nothing, the way a shell sourcing the
    file would have it; `${NAME:-default}` is how a value is given instead.
    """
    def one(match: re.Match[str]) -> str:
        if match.group('escaped'):
            return '$'

        name = match.group('braced') or match.group('bare')
        held = source.get(name)
        if isinstance(held, Reference):
            raise ValueError(
                f'{name} is a keenv:// reference, and a secret is never '
                'substituted into another value',
            )
        return held or match.group('default') or ''

    return EXPANSION.sub(one, value)


def _explain(path: Path, error: ValidationError) -> str:
    lines = [
        '  {}: {}'.format(
            '.'.join(str(part) for part in item['loc']) or '<root>',
            item['msg'],
        )
        for item in error.errors()
    ]
    return '\n'.join([f'{path}:', *lines])


def load_config(path: Path) -> Plan:
    """Read a keenv.yaml. A missing file is an empty layer, not an error."""
    if not path.is_file():
        return Plan(Settings(None, None), {}, {})

    try:
        document = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f'{path}: {exc}') from exc

    try:
        config = ConfigFile.model_validate(document)
    except ValidationError as exc:
        raise ValueError(_explain(path, exc)) from exc

    bindings: dict[str, Binding] = {
        name: from_entry(spec.entry, spec.field)
        for name, spec in config.env.items()
    }
    origins = {name: str(path) for name in bindings}
    settings = Settings(
        config.vault, config.keyfile, config.ttl, config.ask_password,
    )
    return Plan(settings, bindings, origins, tuple(config.env_files))


def read_env(
    path: Path,
    known: dict[str, Binding] | None = None,
) -> tuple[dict[str, Binding], dict[str, Path | int | bool]]:
    """Read a .env: its variables, and its `# keenv:` directives.

    ${NAME} expands, keenv:// resolves, the rest is literal. `known` is what
    the files read before this one hold, for ${NAME} to see.
    """
    if not path.is_file():
        return {}, {}

    known = known or {}
    bindings: dict[str, Binding] = {}
    directives: dict[str, Path | int | bool] = {}
    text = path.read_text(encoding='utf-8')
    for number, line in enumerate(lines(text), 1):
        try:
            found = DIRECTIVE.match(line)
            if found:
                name, setting = directive(found)
                directives[name] = setting
                continue
        except ValueError as exc:
            raise ValueError(f'{path}:{number}: {exc}') from exc

        if not line.strip() or line.lstrip().startswith('#'):
            continue

        match = ENV_LINE.match(line)
        if not match:
            raise ValueError(f'{path}:{number}: not a NAME=value line')

        name, (value, quote) = match.group(1), _unquote(match.group(2))
        try:
            if quote != "'":
                value = expand(value, {**os.environ, **known, **bindings})
            bindings[name] = parse(value) if is_reference(value) else value
        except ValueError as exc:
            raise ValueError(f'{path}:{number}: {exc}') from exc

    return bindings, directives


def load_env(
    path: Path,
    known: dict[str, Binding] | None = None,
) -> dict[str, Binding]:
    """Read the variables of a .env, leaving its directives aside."""
    return read_env(path, known)[0]


def overlay(
    settings: Settings,
    vault: Path | None = None,
    keyfile: Path | None = None,
    ask_password: bool = False,
) -> Settings:
    """Lay the environment over a file's settings, and the flags over both."""
    return settings._replace(
        vault=vault
        or _expand(os.environ.get('KEENV_VAULT'))
        or settings.vault,
        keyfile=keyfile
        or _expand(os.environ.get('KEENV_KEYFILE'))
        or settings.keyfile,
        ask_password=ask_password or settings.ask_password,
    )


def build(
    config_path: Path,
    env_paths: list[Path] | None = None,
    vault: Path | None = None,
    keyfile: Path | None = None,
    ask_password: bool = False,
) -> Plan:
    """Merge the layers. A .env beats keenv.yaml, the flags beat both.

    The paths given beat `env_files`, which beats ./.env; of several files
    the later one wins, its `# keenv:` directives included.
    """
    plan = load_config(config_path)
    bindings = dict(plan.bindings)
    origins = dict(plan.origins)

    from_env: dict[str, Binding] = {}
    directives: dict[str, Path | int | bool] = {}
    for path in env_paths or plan.env_files or (DEFAULT_ENV,):
        layer, found = read_env(path, from_env)
        from_env.update(layer)
        directives.update(found)
        origins.update({name: str(path) for name in layer})
    bindings.update(from_env)

    settings = overlay(
        plan.settings._replace(**directives), vault, keyfile, ask_password,
    )
    return Plan(settings, bindings, origins, plan.env_files)
