"""Tab completion for bash, zsh and fish, written once and kept current."""

import argparse
import os
from importlib.metadata import version
from pathlib import Path

SHELLS = ('bash', 'zsh', 'fish')

# The positional that takes a variable name, completed from ./.env and
# ./keenv.yaml in plain shell, so a Tab never starts Python.
VARIABLES = {'inspect': 'name'}

ENV_NAMES = (
    r"sed -n 's/^[[:space:]]*\(export[[:space:]][[:space:]]*\)\{0,1\}"
    r"\([A-Za-z_][A-Za-z0-9_]*\)[[:space:]]*=.*/\2/p' .env"
)
YAML_NAMES = (
    "awk '/^env:/ {e = 1; next} /^[^ #]/ {e = 0} "
    "e && /^  [A-Za-z_][A-Za-z0-9_]*:/ "
    "{sub(/^  /, \"\"); sub(/:.*/, \"\"); print}' keenv.yaml"
)


def detect_shell() -> str:
    return Path(os.environ.get('SHELL', '')).name


def stamp() -> str:
    return f"# keenv {version('keenv')}"


def target(shell: str) -> Path:
    home = Path.home()
    data = Path(os.environ.get('XDG_DATA_HOME') or home / '.local' / 'share')
    config = Path(os.environ.get('XDG_CONFIG_HOME') or home / '.config')
    return {
        'bash': data / 'bash-completion' / 'completions' / 'keenv',
        'zsh': home / '.zfunc' / '_keenv',
        'fish': config / 'fish' / 'completions' / 'keenv.fish',
    }[shell]


def install(parser: argparse.ArgumentParser, shell: str) -> Path:
    path = target(shell)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source(parser, shell), encoding='utf-8')
    return path


def source(parser: argparse.ArgumentParser, shell: str) -> str:
    """The script, rewritten by itself when it loads and the installed keenv
    is not the version it was made by."""
    render = {'bash': _bash, 'zsh': _zsh, 'fish': _fish}[shell]
    return render(_tree(parser), target(shell))


def _commands(parser: argparse.ArgumentParser) -> dict:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return dict(action.choices)
    return {}


def _tree(parser: argparse.ArgumentParser) -> dict:
    """Every command with its options, those taking a file, its choices,
    and whether its argument is a file or a variable name."""
    commands = _commands(parser)
    tree = {'': {'options': [], 'files': [], 'choices': sorted(commands),
                 'file_argument': False, 'variables': False}}
    for name, command in sorted(commands.items()):
        options, files, choices, file_argument = [], [], [], False
        for action in command._actions:
            if isinstance(action, argparse._HelpAction):
                continue
            if action.option_strings:
                options += action.option_strings
                if action.type is Path:
                    files += action.option_strings
            elif action.choices:
                choices += list(action.choices)
            elif action.type is Path:
                file_argument = True
        tree[name] = {
            'options': options,
            'files': files,
            'choices': choices,
            'file_argument': file_argument,
            'variables': name in VARIABLES,
        }
    return tree


def _words(item: dict) -> str:
    return ' '.join(item['choices'] + item['options'])


def _file_options(tree: dict) -> list[str]:
    return sorted({opt for item in tree.values() for opt in item['files']})


def _bash(tree: dict, path: Path) -> str:
    cases = []
    for name, item in tree.items():
        if not name:
            continue
        words = _words(item)
        if item['variables']:
            words = f'$(_keenv_variables) {words}'
        files = ' files=1;' if item['file_argument'] else ''
        cases.append(f'            {name}) words="{words}";{files} ;;')

    return f"""{stamp()}
_keenv_variables() {{
    [[ -f .env ]] && {ENV_NAMES}
    [[ -f keenv.yaml ]] && {YAML_NAMES}
}}

_keenv() {{
    local cur=${{COMP_WORDS[COMP_CWORD]}} words='' files=0 i

    for (( i = 1; i < COMP_CWORD; i++ )); do
        [[ ${{COMP_WORDS[i]}} == -- ]] || continue
        if declare -F _command_offset > /dev/null; then
            _command_offset $(( i + 1 ))
        elif (( i + 1 == COMP_CWORD )); then
            COMPREPLY=($(compgen -c -- "$cur"))
        else
            COMPREPLY=($(compgen -f -- "$cur"))
        fi
        return
    done

    case ${{COMP_WORDS[COMP_CWORD-1]}} in
        {'|'.join(_file_options(tree))})
            compopt -o filenames 2> /dev/null
            COMPREPLY=($(compgen -f -- "$cur"))
            return ;;
    esac

    if (( COMP_CWORD == 1 )); then
        words='{_words(tree[''])}'
    else
        case ${{COMP_WORDS[1]}} in
{chr(10).join(cases)}
        esac
    fi

    COMPREPLY=($(compgen -W "$words" -- "$cur"))
    if (( files )) && [[ $cur != -* ]]; then
        compopt -o filenames 2> /dev/null
        COMPREPLY+=($(compgen -f -- "$cur"))
    fi
}}

_keenv_found=$(keenv version 2> /dev/null)

if [[ -n $_keenv_found && ${{_keenv_found##* }} != {version('keenv')} ]] &&
        keenv completion bash > /dev/null 2>&1; then
    source '{path}'
fi

unset _keenv_found

complete -F _keenv keenv
"""


def _zsh(tree: dict, path: Path) -> str:
    cases = []
    for name, item in tree.items():
        if not name:
            continue
        words = _words(item)
        if item['variables']:
            words = f'$(_keenv_variables) {words}'
        files = ' [[ $PREFIX == -* ]] || _files;' if item['file_argument'] \
            else ''
        cases.append(
            f'                {name}) candidates=({words});{files} ;;',
        )

    return f"""#compdef keenv
{stamp()}
_keenv_variables() {{
    [[ -f .env ]] && {ENV_NAMES}
    [[ -f keenv.yaml ]] && {YAML_NAMES}
}}

_keenv() {{
    local -a candidates
    local dashes=${{words[(i)--]}}

    if (( dashes < CURRENT )); then
        words=("${{(@)words[dashes+1,-1]}}")
        (( CURRENT -= dashes ))
        _normal
        return
    fi

    case ${{words[CURRENT-1]}} in
        {'|'.join(_file_options(tree))}) _files; return ;;
        *)
            if (( CURRENT == 2 )); then
                candidates=({_words(tree[''])})
            else
                case ${{words[2]}} in
{chr(10).join(cases)}
                esac
            fi ;;
    esac

    compadd -a candidates
}}

_keenv_found=$(keenv version 2> /dev/null)

if [[ -n $_keenv_found && ${{_keenv_found##* }} != {version('keenv')} ]] &&
        keenv completion zsh > /dev/null 2>&1; then
    source '{path}'
fi

unset _keenv_found

if [[ $zsh_eval_context[-1] == loadautofunc ]]; then
    _keenv "$@"
else
    compdef _keenv keenv
fi
"""


def _fish(tree: dict, path: Path) -> str:
    lines = [
        'complete -c keenv -f',
        "complete -c keenv -n '__keenv_after_dashes' "
        "-x -a '(__keenv_command)'",
    ]
    for name, item in tree.items():
        when = '__keenv_first' if not name else f'__keenv_in {name}'
        if item['choices']:
            lines.append(
                f"complete -c keenv -n '{when}' "
                f"-a '{' '.join(item['choices'])}'",
            )
        if item['variables']:
            lines.append(
                f"complete -c keenv -n '{when}' -a '(__keenv_variables)'",
            )
        if item['file_argument']:
            lines.append(f"complete -c keenv -n '{when}' -F")
        for opt in item['options']:
            flag = f'-l {opt[2:]}' if opt.startswith('--') else f'-s {opt[1:]}'
            if opt in item['files']:
                flag += ' -r -F'
            lines.append(f"complete -c keenv -n '{when}' {flag}")

    body = ''.join(f'\n    {line}' for line in lines)
    env_names = (
        r"string replace -rf "
        r"'^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=.*' '$1' < .env"
    )

    release = version('keenv')
    return f"""{stamp()}
set -l found
command -q keenv; and set found (keenv version 2> /dev/null)

if test -n "$found"; and test (string split ' ' -- $found)[-1] != '{release}'
        and keenv completion fish > /dev/null 2>&1
    source '{path}'
else
    function __keenv_first
        set -l tokens (commandline -opc)
        test (count $tokens) -eq 1
    end

    function __keenv_in
        set -l tokens (commandline -opc)
        contains -- -- $tokens; and return 1
        test (count $tokens) -ge 2; and test $tokens[2] = $argv[1]
    end

    function __keenv_after_dashes
        contains -- -- (commandline -opc)
    end

    function __keenv_command
        set -l tokens (commandline -opc)
        set -l at (contains -i -- -- $tokens)
        __fish_complete_subcommand --fcs-skip=$at
    end

    function __keenv_variables
        test -f .env; and {env_names}
        test -f keenv.yaml; and {YAML_NAMES}
    end
{body}
end
"""
