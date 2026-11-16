# Security policy

keenv unlocks a [KeePass](https://keepass.info/) database and hands its
secrets to one command. A flaw that lets a secret reach a file, the shell
history, another process or a log is a security issue.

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
