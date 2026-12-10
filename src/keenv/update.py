"""Tell the user, from a cached look at PyPI, that a newer keenv is out."""

import json
import os
import subprocess
import sys
import time
import urllib.request
from importlib.metadata import version
from pathlib import Path

from . import agent, paint
from .config import NO_UPDATE_CHECK, Settings

URL = 'https://pypi.org/pypi/keenv/json'
TIMEOUT = 5.0
INTERVAL = 24 * 60 * 60


def cache_path() -> Path:
    base = os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache'
    return Path(base) / 'keenv' / 'latest.json'


def _parse(text: str) -> tuple[int, ...] | None:
    try:
        return tuple(int(part) for part in text.split('.'))
    except ValueError:
        return None


def newer(latest: str, current: str) -> bool:
    """Whether latest is a plain X.Y.Z release above current."""
    ahead, here = _parse(latest), _parse(current)
    return ahead is not None and here is not None and ahead > here


def _read() -> dict:
    try:
        data = json.loads(cache_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(data: dict) -> None:
    path = cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f'{path.name}.{os.getpid()}')
    temporary.write_text(json.dumps(data), encoding='utf-8')
    os.replace(temporary, path)


def refresh() -> None:
    """Ask PyPI for the latest release and remember it."""
    request = urllib.request.Request(
        URL, headers={'User-Agent': f"keenv/{version('keenv')}"},
    )
    # A constant https URL: no file:/ or custom scheme can reach urlopen.
    opened = urllib.request.urlopen(  # nosec B310
        request, timeout=TIMEOUT,
    )
    with opened as answer:
        latest = json.load(answer)['info']['version']
    _write({'checked': time.time(), 'latest': str(latest)})


def _spawn() -> None:
    """Run refresh() in a process of its own that no run waits for."""
    command = [sys.executable, '-m', 'keenv.update']
    null = subprocess.DEVNULL
    if sys.platform == 'win32':
        subprocess.Popen(
            command, stdin=null, stdout=null, stderr=null,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return
    child = os.fork()
    if child:
        os.waitpid(child, 0)
        return
    try:
        # A double fork: `run` execs next, and nothing there would reap us.
        os.setsid()
        if os.fork() == 0:
            devnull = os.open(os.devnull, os.O_RDWR)
            for fd in (0, 1, 2):
                os.dup2(devnull, fd)
            os.execv(sys.executable, command)
    finally:
        os._exit(0)


def _terminal() -> bool:
    return sys.stderr.isatty()


def audible() -> bool:
    """Whether anyone could hear the notice: a terminal, and no opt-out."""
    if os.environ.get(NO_UPDATE_CHECK) or os.environ.get('CI'):
        return False
    return _terminal()


def _agent_holds(vault: Path | None) -> bool:
    if vault is None or sys.platform == 'win32':
        return False
    try:
        return agent.paths(vault)[0].exists()
    except (ValueError, OSError):
        return False


def notify(settings: Settings) -> None:
    """Say a newer release is out, unless an agent already holds the
    database, which means this run goes by PIN and has heard it before."""
    if not audible() or not settings.update_check:
        return
    if _agent_holds(settings.vault):
        return
    cached = _read()
    try:
        if time.time() - float(cached.get('checked', 0)) > INTERVAL:
            _write({**cached, 'checked': time.time()})
            _spawn()
    except (OSError, TypeError, ValueError):
        pass
    latest, current = str(cached.get('latest', '')), version('keenv')
    if newer(latest, current):
        paint.warn(
            f'keenv: {latest} is out, this is {current}: '
            'pip install -U keenv',
        )


if __name__ == '__main__':
    refresh()
