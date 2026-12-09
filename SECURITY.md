# Security policy

keenv unlocks a [KeePass](https://keepass.info/) database and hands its
secrets to one command. A flaw that lets a secret reach a file, the shell
history, another process or a log is a security issue.

- [Supported versions](#supported-versions)
- [Report a vulnerability](#report-a-vulnerability)
- [Scope](#scope)
- [Threat model](#threat-model)

## Supported versions

Fixes go into the next release only. A fix ships as a new release, never as a
patch to an old one.

| Version       | Supported                |
| ------------- | ------------------------ |
| Latest X.Y.Z  | Yes                      |
| Any older tag | No: update to the newest |

## Report a vulnerability

Do not open a public issue or pull request. Report it privately on GitHub:
the Security tab, then
[Report a vulnerability](../../security/advisories/new). The report stays
visible to you and the maintainers only, and the fix is discussed there.

Include:

- the keenv version or the commit, and the operating system;
- what an attacker needs: a local account, access to the database file, a
  crafted config file;
- the steps to reproduce it and which secret they reach.

## Scope

In scope is anything that breaks what keenv promises:

- a secret is written to disk, to the environment of a process other than the
  one command, or to keenv's own output;
- a remembered password outlives the time it was remembered for, or another
  user reads it;
- a config file makes keenv read an entry or run a command it does not name.

Out of scope are an attacker who already runs code as your user or as root,
what the command does with the secrets it was given, and a weak master
password.

## Threat model

This section states what keenv defends, against whom, and where it stops. The
[README](README.md#what-is-kept-and-where) describes the mechanisms; this is
the contract they serve. The tests under
[How the promises are checked](#how-the-promises-are-checked) hold keenv to
it.

### What is protected

- The values read from the database: they reach the environment of the one
  command, or for `keenv conf` a pipe on descriptor 3, and nothing else.
- The master password: it is typed into keenv, opens the database, and is
  gone when `execvpe` replaces keenv with the command.
- The remembered password: with `ttl` set, the agent holds it sealed under a
  PIN for at most `ttl` seconds of idleness.

### What keenv trusts

- The kernel, root, and the user account keenv runs as.
- The Python interpreter and the installed dependencies: `pykeepass`,
  `argon2-cffi`, `pydantic`, `PyYAML` and `prompt_toolkit`.
- The command it runs: what the command does with its environment is the
  command's business.
- The config files it reads: `keenv.yaml`, `.env` and `keenv conf`
  templates. A config names entries and a command; it is not data from a
  stranger.

### Attackers

| Who | What keenv does about them |
| :--- | :--- |
| Another local user | Refused at every step. The agent's directory must be a real directory you own with mode `0700`, and the runtime directory above it must be yours and not writable by others. The socket is created with mode `0600`, never wider even for an instant, and both ends of it check the other's uid. |
| A process of your own | Out of scope, as [Scope](#scope) says. On Linux keenv still closes itself and the agent to it with `PR_SET_DUMPABLE`, so ptrace and `/proc/<pid>/mem` need root. The command's own `/proc/<pid>/environ` stays readable to you, which is what an environment is. |
| Root, or the kernel | Out of scope. Root reads any memory, the agent's included. |
| Someone with a copy of the `.kdbx` | Faces the master password and key file alone; keenv adds nothing and weakens nothing. |
| Someone with the `.kdbx` and the agent's memory | Can search for the PIN offline, at the cost of one Argon2id derivation per guess. The table in [The limits, plainly](README.md#the-limits-plainly) puts that at hours for four digits and years for eight. |

### The agent and the PIN

The agent holds a salt and a 128-byte blob: the master password, padded,
XORed with an Argon2id stream derived from the PIN. It never holds the PIN or
the plaintext, and it is forked before the password is read. Five failures
reported inside five minutes make it wipe itself, and one run closes it after
three wrong PINs or sixty seconds.

That limit catches typos and stuck scripts, not a hostile program. A program
of yours can read the blob from the socket and guess offline without
reporting a single failure. The PIN therefore prices an attack by its length
and by Argon2id, nothing more.

### Memory

- The agent runs with core dumps off, `PR_SET_DUMPABLE` cleared and, where
  the limits allow, its pages locked out of swap with `mlockall`.
- keenv itself clears `PR_SET_DUMPABLE` before it reads the database. Python
  strings cannot be wiped, so the plaintext stays in keenv's memory until
  `execvpe` replaces it.
- The command starts from a fresh image, with the values in its environment
  and nothing else of keenv's.

### Files and the runtime directory

Nothing secret is written to disk. The agent's directory, `keenv/` under
`$XDG_RUNTIME_DIR`, holds a socket and a lock file per database. The lock
file holds a pid, a socket path and a version, and the agent keeps a `flock`
on it for as long as it lives: a lock nobody holds is stale, and only a stale
one is ever cleared.

### Platforms

| Protection | Linux | macOS | Windows |
| :--- | :--- | :--- | :--- |
| Actions | all | all | `run`, `check`, `inspect`, `doctor`; `lock` has nothing to drop, `conf` is refused |
| How `run` hands over | `execvpe` | `execvpe` | a waiter and a short-lived resolver |
| Agent (`ttl`) | yes | yes | none |
| Agent directory | `$XDG_RUNTIME_DIR/keenv/`, a tmpfs | `$TMPDIR/keenv/`, on disk | none |
| Closed to ptrace and `/proc/<pid>/mem` | yes, `PR_SET_DUMPABLE` | no | no agent to close |
| Core dumps of the agent | off | off | no agent |
| Agent pages out of swap | `mlockall`, where `RLIMIT_MEMLOCK` allows | no, but swap is encrypted | no agent |
| Peer uid on the agent socket | `SO_PEERCRED` | `getpeereid` | no agent |
| `keenv conf` carrier | `/proc/<pid>/fd/3` | `/dev/fd/3` | refused |
| Tested in CI | Python 3.10 to 3.14 | Python 3.10 and 3.14 | Python 3.10 and 3.14 |

`keenv doctor` reports what the machine it runs on lacks. The
[README](README.md#macos) says what macOS costs, and
[the Windows section](README.md#windows) how a run hands the environment
over there.

### Not defended

- A compromised kernel, root account, Python runtime or dependency.
- A command that leaks what it was given: logs it, writes it, passes it on.
- An attacker who can change your config files, your `PATH` or your
  environment, since that is code running as you.
- A weak master password, or a short PIN together with a copy of the
  database and of the agent's memory.

### How the promises are checked

| Promise | Tests |
| :--- | :--- |
| No value in keenv's output, its errors, the command line, files or the calling shell | `tests/test_leakage.py` |
| No password or PIN in the runtime directory; the agent closed to `/proc` reads | `tests/test_leakage.py` |
| Other users refused: directories, lock file, socket mode, peer uid | `tests/test_agent.py` |
| One agent per database under concurrent runs; stale and killed agents replaced; no hang under lock or expiry | `tests/test_agent_concurrency.py` |

The suite runs on every push to `main` and every pull request, on Linux and
macOS.
