"""keenv doctor: what would go wrong, found without opening the database."""

import os
import stat
import struct
import sys
from pathlib import Path
from typing import NamedTuple

from . import agent, paint
from .config import Plan, Settings, build
from .uri import Reference

OK, WARN, FAIL = 'ok', 'warn', 'FAIL'

# The KDBX file signature and the major versions pykeepass reads.
SIGNATURE = (0x9AA2D903, 0xB54BFB67)
MAJORS = (3, 4)
HEADER = struct.Struct('<IIHH')

PYTHON = (3, 10)

LINUX = sys.platform.startswith('linux')
MACOS = sys.platform == 'darwin'
WINDOWS = sys.platform == 'win32'

AGENT = {
    'none': 'not running',
    'starting': 'starting',
    'empty': 'running, holds nothing yet',
    'holding': 'running, holds the master password',
    'running': 'running, an older keenv started it',
}


class Finding(NamedTuple):
    """One line of the report."""

    level: str
    name: str
    detail: str


def failed(findings: list[Finding]) -> bool:
    return any(finding.level == FAIL for finding in findings)


def _python() -> Finding:
    version = '.'.join(str(part) for part in sys.version_info[:3])
    if sys.version_info < PYTHON:
        return Finding(FAIL, 'python', f'{version}, keenv needs 3.10 or newer')
    return Finding(OK, 'python', version)


def _config(config: Path, env: list[Path] | None, vault: Path | None,
            keyfile: Path | None,
            ask: bool) -> tuple[list[Finding], Plan | None]:
    try:
        plan = build(config, env, vault, keyfile, ask)
    except ValueError as exc:
        return [Finding(FAIL, 'config', str(exc))], None

    references = sum(
        isinstance(value, Reference) for value in plan.bindings.values()
    )
    if not plan.bindings:
        return [Finding(
            FAIL, 'config',
            'nothing to resolve: no env in keenv.yaml and no .env',
        )], plan
    noun = 'variable' if len(plan.bindings) == 1 else 'variables'
    return [Finding(
        OK, 'config',
        f'{len(plan.bindings)} {noun}, {references} from the database',
    )], plan


def _format(path: Path) -> Finding:
    """Read the KDBX header, which is not encrypted."""
    with open(path, 'rb') as handle:
        head = handle.read(HEADER.size)
    if len(head) < HEADER.size:
        return Finding(FAIL, 'format', f'{path}: too short to be a database')
    first, second, minor, major = HEADER.unpack(head)
    if (first, second) != SIGNATURE:
        return Finding(FAIL, 'format', f'{path}: not a KeePass 2 database')
    if major not in MAJORS:
        return Finding(
            FAIL, 'format', f'{path}: KDBX {major}.{minor} is not supported',
        )
    return Finding(OK, 'format', f'KDBX {major}.{minor}')


def _vault(plan: Plan) -> list[Finding]:
    path = plan.settings.vault
    needed = any(isinstance(v, Reference) for v in plan.bindings.values())
    if path is None:
        if needed:
            return [Finding(
                FAIL, 'vault',
                'no vault: name it in keenv.yaml, in KEENV_VAULT or with '
                '--vault',
            )]
        return [Finding(OK, 'vault', 'none named, and none needed')]
    if not path.is_file():
        return [Finding(FAIL, 'vault', f'{path}: not found')]
    if not os.access(path, os.R_OK):
        return [Finding(FAIL, 'vault', f'{path}: not readable')]
    return [Finding(OK, 'vault', str(path)), _format(path)]


def _keyfile(settings: Settings) -> list[Finding]:
    path = settings.keyfile
    if path is None:
        return []
    if not path.is_file():
        return [Finding(FAIL, 'key file', f'{path}: not found')]
    if not os.access(path, os.R_OK):
        return [Finding(FAIL, 'key file', f'{path}: not readable')]
    mode = stat.S_IMODE(path.stat().st_mode)
    if not WINDOWS and mode & 0o077:
        return [Finding(
            WARN, 'key file',
            f'{path}: mode {mode:04o} lets other users read it; '
            f'chmod 600 {path}',
        )]
    return [Finding(OK, 'key file', str(path))]


def _settings(settings: Settings) -> list[Finding]:
    if not settings.ttl:
        return [Finding(OK, 'ttl', '0, nothing is remembered')]
    if WINDOWS:
        return [Finding(WARN, 'ttl', 'does nothing on Windows, no agent')]
    if settings.keyfile is not None and not settings.ask_password:
        return [Finding(
            WARN, 'ttl',
            'does nothing while a key file alone opens the database; set '
            'ask_password if it wants a master password as well',
        )]
    return [Finding(OK, 'ttl', f'{settings.ttl}s')]


def _agent_used(settings: Settings) -> bool:
    keyfile_only = settings.keyfile is not None and not settings.ask_password
    return bool(settings.ttl) and not WINDOWS and not keyfile_only


def _runtime() -> Finding:
    try:
        home = agent._home()
    except ValueError as exc:
        level = WARN if str(exc).startswith('no XDG_RUNTIME_DIR') else FAIL
        return Finding(level, 'runtime', f'{exc}; runs go without the agent')
    return Finding(OK, 'runtime', str(home))


def _agent(vault: Path) -> Finding:
    try:
        state = agent.status(vault)
    except ValueError as exc:
        return Finding(FAIL, 'agent', str(exc))
    if state == 'busy':
        return Finding(WARN, 'agent', 'running, too busy to answer')
    if state == 'stale':
        return Finding(
            WARN, 'agent', 'a stale lock file, which the next run clears',
        )
    return Finding(OK, 'agent', AGENT[state])


def _can_lock_memory() -> bool:
    """Whether mlockall works here, tried in a child so this run is spared."""
    child = os.fork()
    if child == 0:
        os._exit(0 if agent.lock_memory() else 1)
    _, status = os.waitpid(child, 0)
    return os.waitstatus_to_exitcode(status) == 0


def _platform(settings: Settings) -> list[Finding]:
    if not _agent_used(settings):
        return []
    if MACOS:
        return [Finding(
            WARN, 'platform',
            'macOS: no PR_SET_DUMPABLE and no mlockall, so the agent is '
            'readable by your other processes and may be swapped out',
        )]
    if LINUX and not _can_lock_memory():
        return [Finding(
            WARN, 'platform',
            'mlockall is refused, RLIMIT_MEMLOCK is too low: the agent may '
            'be swapped out',
        )]
    return []


def examine(config: Path, env: list[Path] | None, vault: Path | None,
            keyfile: Path | None,
            ask: bool) -> tuple[list[Finding], Plan | None]:
    """Every check that needs neither the database open nor a prompt."""
    findings = [_python()]
    found, plan = _config(config, env, vault, keyfile, ask)
    findings += found
    if plan is None:
        return findings, None

    settings = plan.settings
    findings += _vault(plan)
    findings += _keyfile(settings)
    findings += _settings(settings)
    if _agent_used(settings):
        runtime = _runtime()
        findings.append(runtime)
        if runtime.level == OK and settings.vault is not None:
            findings.append(_agent(settings.vault))
    findings += _platform(settings)
    return findings, plan


def report(findings: list[Finding]) -> None:
    """The findings on stdout, and the verdict on stderr, as check does."""
    out = sys.stdout
    tints = {OK: paint.good, WARN: paint.info, FAIL: paint.bad}
    width = max(len(finding.name) for finding in findings)
    for level, name, detail in findings:
        print(' '.join((
            tints[level](f'{level:<4}', out),
            paint.bright(f'{name:<{width}}', out),
            paint.plain(detail, out),
        )))

    problems = sum(finding.level == FAIL for finding in findings)
    warnings = sum(finding.level == WARN for finding in findings)
    if problems:
        verdict = paint.bad(
            f'keenv: {problems} problem(s), {warnings} warning(s)', sys.stderr,
        )
    elif warnings:
        verdict = paint.info(
            f'keenv: no problems, {warnings} warning(s)', sys.stderr,
        )
    else:
        verdict = paint.good('keenv: no problems found', sys.stderr)
    print(verdict, file=sys.stderr)
