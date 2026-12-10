"""The keenv command line: resolve the plan, then hand the process over."""

import argparse
import difflib
import json
import os
import sys
from importlib.metadata import version
from pathlib import Path
from time import monotonic, sleep

from . import (
    agent, completion, conf, defaults, doctor, paint, scaffold, update,
    windows,
)
from .config import (
    DEFAULT_CONFIG,
    DEFAULT_ENV,
    DIRECTIVES,
    Binding,
    Plan,
    Settings,
    build,
    explain,
    overlay,
)
from .secret import hide, seal, unseal, wipe
from .uri import Reference
from .vault import (
    PIN_TIMEOUT,
    TRIES,
    PinTimeout,
    Vault,
    WrongCredentials,
    prompt_new_pin,
    prompt_password,
    prompt_pin,
    say,
)

USAGE_ERROR = 2
NOT_FOUND = 127
CANCELLED = 130

WINDOWS = sys.platform == 'win32'

# Long enough to read the line and still Ctrl-C out of an unwanted run.
SKIP_PAUSE = 2

CONFIG_OPERATIONS = ('show', 'path', 'get', 'set', 'unset')

ACTIONS = (
    ('run', 'run a command with the resolved environment'),
    ('check', 'resolve every reference and report, without the values'),
    ('lock', 'forget the master password remembered for this database'),
    ('doctor', 'find what would go wrong, without opening the database'),
    ('inspect', 'show where one variable comes from, without its value'),
)


def _database_flags(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        '--vault', type=Path, default=None,
        help='database, overriding the file that names one and KEENV_VAULT',
    )
    sub.add_argument(
        '--keyfile', type=Path, default=None,
        help='key file for the database',
    )
    sub.add_argument(
        '--ask-password', action='store_true',
        help='ask for the master password even with a key file, for a '
             'database that wants both',
    )
    sub.add_argument(
        '--no-color', action='store_true',
        help='print without colour, as a pipe or NO_COLOR already does',
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='keenv',
        description='Put KeePass secrets in the environment of one '
                    'command and nowhere else.',
    )
    subparsers = parser.add_subparsers(dest='action', required=True)

    for action, help_text in ACTIONS:
        sub = subparsers.add_parser(action, help=help_text)
        sub.add_argument(
            '-c', '--config', type=Path, default=DEFAULT_CONFIG,
            help=f'keenv.yaml to read (default: {DEFAULT_CONFIG})',
        )
        sub.add_argument(
            '-e', '--env', type=Path, action='append', default=None,
            help='.env to read, repeatable, the later file winning '
                 f'(default: env_files in keenv.yaml, then {DEFAULT_ENV})',
        )
        _database_flags(sub)

    subparsers.choices['doctor'].add_argument(
        '--resolve', action='store_true',
        help='open the database as check does and resolve every reference',
    )
    subparsers.choices['check'].add_argument(
        '--json', action='store_true',
        help='print the report as JSON on stdout, still without the values',
    )
    subparsers.choices['inspect'].add_argument(
        'name', help='the variable to look at',
    )

    sub = subparsers.add_parser(
        'conf', help='run a command on a config rendered into memory only',
    )
    sub.add_argument(
        'template', type=Path,
        help='config with whole-line keenv:// references; '
             '{} marks it in the command',
    )
    _database_flags(sub)

    sub = subparsers.add_parser(
        'completion',
        help='install Tab completion for SHELL (the login shell by default)',
    )
    sub.add_argument('shell', nargs='?', choices=completion.SHELLS)

    sub = subparsers.add_parser(
        'config',
        help='show the settings and where each comes from, or change the '
             'global defaults',
    )
    sub.add_argument(
        'operation', nargs='?', default='show', choices=CONFIG_OPERATIONS,
    )
    sub.add_argument('key', nargs='?', help=', '.join(defaults.KEYS))
    sub.add_argument('value', nargs='?', help='the value for set')
    sub.add_argument(
        '-c', '--config', type=Path, default=DEFAULT_CONFIG,
        help=f'keenv.yaml to read for show (default: {DEFAULT_CONFIG})',
    )
    sub.add_argument(
        '-e', '--env', type=Path, action='append', default=None,
        help=f'.env to read for show, repeatable (default: {DEFAULT_ENV})',
    )
    sub.add_argument(
        '--no-color', action='store_true',
        help='print without colour, as a pipe or NO_COLOR already does',
    )

    sub = subparsers.add_parser(
        'init', help='write a first keenv.yaml, or a .env with --env',
    )
    sub.add_argument(
        '--env', action='store_true', dest='as_env',
        help=f'write {DEFAULT_ENV} instead of {DEFAULT_CONFIG}',
    )
    sub.add_argument(
        '--vault', default=None, help='the database, instead of asking',
    )
    sub.add_argument(
        '--keyfile', default=None,
        help='the key file, instead of asking; empty for none',
    )
    sub.add_argument(
        '--no-color', action='store_true',
        help='print without colour, as a pipe or NO_COLOR already does',
    )

    subparsers.add_parser('version', help='print the version of keenv')

    return parser


def _split_command(argv: list[str]) -> tuple[list[str], list[str]]:
    if '--' not in argv:
        return argv, []
    index = argv.index('--')
    return argv[:index], argv[index + 1:]


def _try_pin(path: Path, keyfile: Path | None, salt: bytes, blob: bytes,
             left: int, deadline: float) -> Vault:
    """Open the database with the PIN as typed, and nothing else.

    Rubbish that is not even text never was the password, so it counts as a
    wrong PIN here rather than as a codec error in whatever encodes it next.
    An empty answer is a wrong PIN as well.
    """
    pin = prompt_pin(path, left, deadline)
    password = unseal(blob, salt, pin) if pin else None
    if password is None:
        raise WrongCredentials(f'{path}: wrong master password or key file')
    return Vault(path, keyfile, password)


def _from_agent(path: Path, keyfile: Path | None,
                client: agent.Client) -> Vault | None:
    """Open with what the agent holds, or None while it holds nothing.

    Almost nothing here checks the PIN: a wrong one unseals to rubbish and
    the database is what turns it down. TRIES of those, or PIN_TIMEOUT gone
    by, and the agent is closed.
    """
    held = client.get()
    if held is None:
        return None

    salt, blob = held
    deadline = monotonic() + PIN_TIMEOUT
    for attempt in range(TRIES):
        try:
            vault = _try_pin(path, keyfile, salt, blob, TRIES - attempt,
                             deadline)
        except WrongCredentials:
            try:
                client.fail()
            except agent.Gone:
                raise ValueError(
                    f'{path}: too many wrong PINs, the agent forgot the '
                    'master password',
                ) from None
            continue
        except PinTimeout:
            agent.lock(path)
            raise
        client.ok()
        return vault
    agent.lock(path)
    raise ValueError(f'{path}: wrong PIN, the agent is closed')


def _seed(path: Path, keyfile: Path | None,
          client: agent.Client) -> Vault:
    """Take the master password and a new PIN, then fill an empty agent."""
    password = prompt_password(path)
    vault = Vault(path, keyfile, password)
    pin = prompt_new_pin(path)
    if pin is None:
        say(paint.info('keenv: no PIN, running without the agent'))
        sleep(SKIP_PAUSE)
        agent.lock(path, if_empty=True)
        return vault

    salt, blob = seal(password, pin)
    try:
        if not client.put(salt, blob):
            say(paint.info('keenv: another run filled the agent first, '
                           'its PIN stands'))
    except agent.Gone:
        # The database is open either way, so an agent that died meanwhile
        # costs this run nothing but the remembering.
        say(paint.info('keenv: the agent went away, this run only'))
    finally:
        wipe(blob)
    return vault


def _fill(path: Path, keyfile: Path | None,
          client: agent.Client) -> Vault:
    """Seed the agent, dropping it again when the seeding fails."""
    try:
        return _seed(path, keyfile, client)
    except BaseException:
        # A cancelled PIN must not cost the next run its agent, nor drop
        # one another run filled meanwhile.
        agent.lock(path, if_empty=True)
        raise


def _plain(path: Path, keyfile: Path | None, ask: bool) -> Vault:
    """Open without the agent, asking for a password the key file needs."""
    password = prompt_password(path) if ask and keyfile is not None else None
    return Vault(path, keyfile, password)


def _unlock(path: Path, keyfile: Path | None, ttl: int, ask: bool) -> Vault:
    """Fork an empty agent and fill it, dropping it again if that fails.

    The agent is forked first and empty, so the plaintext password is
    never in its address space, not even inherited across the fork.
    """
    if not agent.spawn(path, ttl):
        return _plain(path, keyfile, ask)

    client = agent.connect(path)
    if client is None:
        return _plain(path, keyfile, ask)

    return _fill(path, keyfile, client)


def _open(settings: Settings, spawning: bool) -> Vault:
    """Open the database, through the agent when the config asks for it."""
    path, keyfile = settings.vault, settings.keyfile
    ttl, ask = settings.ttl, settings.ask_password
    if not ttl:
        return _plain(path, keyfile, ask)
    if WINDOWS:
        paint.warn('keenv: ttl does nothing on Windows, which has no agent')
        return _plain(path, keyfile, ask)
    if keyfile is not None and not ask:
        paint.warn(
            'keenv: ttl does nothing while a key file opens the database',
        )
        return Vault(path, keyfile)

    try:
        client = agent.connect(path)
    except ValueError as exc:
        paint.warn(f'keenv: no agent, {exc}')
        return _plain(path, keyfile, ask)

    try:
        if client is not None:
            vault = _from_agent(path, keyfile, client)
            if vault is not None:
                return vault

        if not spawning:
            return _plain(path, keyfile, ask)
        if client is not None:
            return _fill(path, keyfile, client)
        return _unlock(path, keyfile, ttl, ask)
    except agent.Gone as exc:
        paint.warn(f'keenv: {exc}')
        return _plain(path, keyfile, ask)


def _open_for(plan: Plan, spawning: bool) -> Vault | None:
    """The database the plan's references need, or None when there are none."""
    if not plan.bindings:
        raise ValueError(
            'nothing to resolve: no env in keenv.yaml and no .env',
        )
    if not any(isinstance(v, Reference) for v in plan.bindings.values()):
        return None
    if plan.settings.vault is None:
        raise ValueError(
            'no vault: name it in keenv.yaml, in KEENV_VAULT or with --vault',
        )
    update.notify(plan.settings)
    return _open(plan.settings, spawning)


def _resolve(plan: Plan, spawning: bool = True) -> dict[str, str]:
    vault = _open_for(plan, spawning)
    resolved: dict[str, str] = {}
    for name, value in plan.bindings.items():
        if not isinstance(value, Reference):
            resolved[name] = value
            continue
        try:
            resolved[name] = vault.field(value)
        except ValueError as exc:
            origin = plan.origins.get(name, 'the command line')
            raise ValueError(f'{exc} ({name} comes from {origin})') from exc

    return resolved


def _describe(name: str, binding: Binding, value: str, origin: str) -> str:
    reference = isinstance(binding, Reference)
    source = str(binding) if reference else 'literal'
    out = sys.stdout
    # Each column is padded before it is tinted: an escape sequence counts
    # towards a width and would push every column after it out of line.
    return ' '.join((
        paint.bright(f'{name:<28}', out),
        (paint.link if reference else paint.dim)(f'{source:<52}', out),
        paint.plain(f'{len(value):>3} chars', out),
        paint.dim(f' {origin}', out),
    ))


def _lock(plan: Plan) -> int:
    """Drop this database's agent. A missing one is not an error."""
    vault = plan.settings.vault
    if vault is None:
        raise ValueError(
            'no vault: name it in keenv.yaml, in KEENV_VAULT or with --vault',
        )
    dropped = 'agent dropped' if agent.lock(vault) else 'no agent running'
    print(paint.good(f'keenv: {vault}: {dropped}', sys.stdout))
    return 0


def _check(plan: Plan) -> int:
    resolved = _resolve(plan, spawning=False)
    for name, binding in plan.bindings.items():
        origin = plan.origins.get(name, '')
        print(_describe(name, binding, resolved[name], origin))

    # The count goes to stderr so a redirected table stays only the table.
    noun = 'variable' if len(resolved) == 1 else 'variables'
    print(
        paint.good(f'keenv: {len(resolved)} {noun} resolved', sys.stderr),
        file=sys.stderr,
    )
    return 0


def _check_json(build_plan) -> int:
    """The check report as JSON: one row per variable, never a value."""
    try:
        plan = build_plan()
        vault = _open_for(plan, spawning=False)
    except ValueError as exc:
        print(json.dumps({'error': str(exc)}, indent=2))
        return 1

    rows = []
    for name, binding in plan.bindings.items():
        reference = isinstance(binding, Reference)
        row: dict = {
            'name': name,
            'source': plan.origins.get(name, 'the command line'),
            'reference': str(binding) if reference else None,
        }
        try:
            value = vault.field(binding) if reference else binding
        except ValueError as exc:
            row.update(resolved=False, error=str(exc))
        else:
            row.update(resolved=True, length=len(value))
        rows.append(row)

    failed = sum(not row['resolved'] for row in rows)
    print(json.dumps({
        'variables': rows,
        'resolved': len(rows) - failed,
        'failed': failed,
    }, indent=2))
    return 1 if failed else 0


def _inspect(plan: Plan, name: str) -> int:
    """Everything about one variable but its value."""
    binding = plan.bindings.get(name)
    if binding is None:
        known = sorted(plan.bindings)
        close = difflib.get_close_matches(name, known, n=3)
        if close:
            hint = f'; did you mean {", ".join(close)}?'
        elif known:
            hint = f'; the variables are {", ".join(known)}'
        else:
            hint = ''
        raise ValueError(f'no variable {name}{hint}')

    rows = [
        ('Name', name),
        ('Source', plan.origins.get(name, 'the command line')),
    ]
    one = Plan(plan.settings, {name: binding}, plan.origins)
    if isinstance(binding, Reference):
        rows += [
            ('Reference', str(binding)),
            ('Vault', str(plan.settings.vault)),
            ('Entry', '/'.join(binding.path)),
            ('Field', binding.field),
        ]
    else:
        rows.append(('Reference', 'none, a literal'))

    vault = _open_for(one, spawning=False)
    failed = False
    try:
        value = vault.field(binding) if vault is not None else binding
    except ValueError as exc:
        rows.append(('Resolved', f'no: {exc}'))
        failed = True
    else:
        rows += [('Resolved', 'yes'), ('Length', f'{len(value)} chars')]

    out = sys.stdout
    for label, text in rows:
        print(paint.bright(f'{label + ":":<11}', out), paint.plain(text, out))
    return 1 if failed else 0


def _completion(shell: str | None) -> int:
    shell = shell or completion.detect_shell()
    if shell not in completion.SHELLS:
        _parser().error(
            'cannot tell the shell from SHELL, name one of: '
            + ', '.join(completion.SHELLS),
        )
    path = completion.install(_parser(), shell)
    print(paint.good(
        f'keenv: {shell}: completion written to {path}, open a new shell',
        sys.stdout,
    ))
    if shell == 'zsh':
        paint.warn('keenv: zsh: add fpath+=(~/.zfunc) before compinit in '
                   '~/.zshrc')
    return 0


def _planned(options: argparse.Namespace) -> int | None:
    """check and inspect, which read the plan the same way everywhere."""
    def build_plan() -> Plan:
        return build(
            options.config, options.env, options.vault, options.keyfile,
            options.ask_password,
        )

    if options.action == 'check' and options.json:
        return _check_json(build_plan)
    if options.action == 'check':
        return _check(build_plan())
    if options.action == 'inspect':
        return _inspect(build_plan(), options.name)
    return None


def _resolved(plan: Plan) -> list[doctor.Finding]:
    """Each reference resolved, by length only, or the one that failed."""
    try:
        resolved = _resolve(plan, spawning=False)
    except ValueError as exc:
        return [doctor.Finding(doctor.FAIL, 'resolve', str(exc))]
    return [
        doctor.Finding(doctor.OK, name, f'{len(resolved[name])} chars')
        for name, value in plan.bindings.items()
        if isinstance(value, Reference)
    ]


def _doctor(options: argparse.Namespace) -> int:
    findings, plan = doctor.examine(
        options.config, options.env, options.vault, options.keyfile,
        options.ask_password,
    )
    if options.resolve and plan is not None and not doctor.failed(findings):
        findings += _resolved(plan)
    doctor.report(findings)
    return 1 if doctor.failed(findings) else 0


def _conf(template_path: Path, vault: Path | None, keyfile: Path | None,
          ask: bool, command: list[str]) -> int:
    """Render the template and become the command, with no PIN."""
    hide()
    command = conf.place(command)
    template = conf.load(template_path.expanduser())
    settings = overlay(template.settings, vault, keyfile, ask)
    if settings.vault is None:
        raise ValueError(
            'no vault: name it with `# keenv: vault` in the template, '
            'in KEENV_VAULT or with --vault',
        )

    resolved = _resolve(Plan(settings, template.bindings, template.origins))
    try:
        conf.launch(conf.render(template, resolved), command)
    except FileNotFoundError:
        paint.error(f'keenv: command not found: {command[0]}')
        return NOT_FOUND
    return 0


def _shown(value: Path | int | bool | None) -> str:
    if value is None:
        return '-'
    if isinstance(value, bool):
        return 'yes' if value else 'no'
    return str(value)


def _config(options: argparse.Namespace) -> int:
    """Show every setting with its layer, or change the global config."""
    operation, key, value = options.operation, options.key, options.value
    if operation == 'path':
        print(defaults.path())
        return 0
    if operation == 'show':
        plan, sources = explain(options.config, options.env)
        out = sys.stdout
        for name in DIRECTIVES:
            print(' '.join((
                paint.bright(f'{name:<13}', out),
                paint.plain(f'{_shown(getattr(plan.settings, name)):<40}',
                            out),
                paint.dim(sources[name], out),
            )))
        return 0
    if key is None:
        paint.error(f'keenv config {operation} needs a setting: '
                    + ', '.join(defaults.KEYS))
        return USAGE_ERROR
    if operation == 'get':
        print(_shown(defaults.get(key)))
        return 0
    if operation == 'set':
        if value is None:
            paint.error(f'keenv config set {key} needs a value')
            return USAGE_ERROR
        where = defaults.set_value(key, value)
        print(paint.good(f'keenv: {key} set in {where}', sys.stdout))
        return 0
    if defaults.unset(key):
        print(paint.good(f'keenv: {key} dropped from {defaults.path()}',
                         sys.stdout))
    else:
        paint.warn(f'keenv: {key} is not in {defaults.path()}')
    return 0


def _init(options: argparse.Namespace) -> int:
    target = DEFAULT_ENV if options.as_env else DEFAULT_CONFIG
    written = scaffold.init(
        target, options.as_env, options.vault, options.keyfile,
    )
    print(paint.good(f'keenv: wrote {written}, now add the variables',
                     sys.stdout))
    return 0


def _version_settings() -> Settings:
    """What `version` goes by: the files here if they read, else defaults."""
    try:
        return build(DEFAULT_CONFIG).settings
    except ValueError:
        return Settings(None, None)


def _windows(options: argparse.Namespace, given: list[str],
             command: list[str]) -> int:
    """run and check only: no agent, no conf, and no exec to lean on.

    `run` is a waiter that never reads the config, and a resolver it starts
    that opens the database, starts the command and exits before it does.
    """
    if not windows.console():
        paint.disable()

    if options.action == 'conf':
        raise ValueError(
            'keenv conf is not available on Windows: there is no way to '
            'hand a config over in memory only',
        )
    if options.action == 'lock':
        print(paint.good('keenv: no agents on Windows, nothing to drop',
                         sys.stdout))
        return 0
    if options.action == 'doctor':
        return _doctor(options)
    planned = _planned(options)
    if planned is not None:
        return planned

    plan_arguments = (
        options.config, options.env, options.vault, options.keyfile,
        options.ask_password,
    )

    if not command:
        paint.error('keenv run needs a command: keenv run -- tofu plan')
        return USAGE_ERROR
    if windows.RESOLVER not in os.environ:
        return windows.wait([*given, '--', *command])

    environment = dict(os.environ)
    resolver = environment.pop(windows.RESOLVER)
    environment.update(_resolve(build(*plan_arguments), spawning=False))
    windows.hand_over(command, environment, resolver)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Entry point. Returns an exit code; `run` never returns at all."""
    given = list(sys.argv[1:] if argv is None else argv)
    given, command = _split_command(given)
    options = _parser().parse_args(given)
    if getattr(options, 'no_color', False):
        paint.disable()

    if options.action == 'version':
        print(f"keenv, version {version('keenv')}")
        if update.audible():
            update.notify(_version_settings())
        return 0

    try:
        if options.action == 'completion':
            return _completion(options.shell)
        if options.action == 'config':
            return _config(options)
        if options.action == 'init':
            return _init(options)
        if WINDOWS:
            return _windows(options, given, command)

        if options.action == 'conf':
            if not command:
                paint.error(
                    'keenv conf needs a command: '
                    'keenv conf work.ovpn -- sudo openvpn --config {}',
                )
                return USAGE_ERROR
            return _conf(
                options.template, options.vault, options.keyfile,
                options.ask_password, command,
            )

        if options.action == 'doctor':
            return _doctor(options)
        planned = _planned(options)
        if planned is not None:
            return planned

        plan = build(
            options.config, options.env, options.vault, options.keyfile,
            options.ask_password,
        )

        if options.action == 'lock':
            return _lock(plan)

        if not command:
            paint.error('keenv run needs a command: keenv run -- tofu plan')
            return USAGE_ERROR

        hide()
        environment = dict(os.environ)
        environment.update(_resolve(plan))
        os.execvpe(command[0], command, environment)
    except ValueError as exc:
        paint.error(f'keenv: {exc}')
        return 1
    except FileNotFoundError:
        paint.error(f'keenv: command not found: {command[0]}')
        return NOT_FOUND
    except KeyboardInterrupt:
        # getpass leaves the cursor on its prompt, so the line starts one.
        paint.warn('\nkeenv: cancelled')
        return CANCELLED

    return 0
