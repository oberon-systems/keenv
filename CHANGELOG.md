## 0.6.2 (2026-12-09)

### Bug Fixes

- **package**: ship the MIT license with the package

### Build

- **deps**: Bump commitizen from 4.19.3 to 4.20.1 in the pip group
- **deps**: Bump https://github.com/igorshubovych/markdownlint-cli
- **deps**: Bump https://github.com/commitizen-tools/commitizen
- **deps**: Bump wyld-cz from 0.4.1 to 0.5.0 in the pip group
- **deps**: Bump wyld-cz from 0.4.1 to 0.5.0 in the pre-commit group
- **github**: add a dependabot cooldown and a security policy
- **deps**: Bump https://github.com/PyCQA/flake8
- **deps**: Bump commitizen from 4.19.2 to 4.19.3 in the pip group
- **deps**: Bump https://github.com/igorshubovych/markdownlint-cli
- **deps**: Bump https://github.com/commitizen-tools/commitizen

## 0.6.1 (2026-10-25)

### Build

- **deps**: Bump https://github.com/commitizen-tools/commitizen
- **deps**: Update uv-build requirement
- **deps**: Bump wyld-cz from 0.3.1 to 0.4.1 in the pre-commit group
- **deps**: Bump the pip group with 2 updates
- **deps**: Bump https://github.com/commitizen-tools/commitizen
- **deps**: Bump commitizen from 4.19.0 to 4.19.1 in the pip group

## 0.6.0 (2026-10-06)

### Features

- **vault**: ask for the PIN with a counter, a timeout and the vault below
- **config**: default ttl to 0 and read keenv directives from .env

### Documentation

- **readme**: describe ttl 0, .env directives and the new PIN prompts

## 0.5.0 (2026-10-02)

### Features

- **config**: read several .env files, from -e or env_files
- **windows**: add a reduced Windows client for run and check
- **conf**: hand the config over on macOS
- **agent**: run the agent on macOS

### Bug Fixes

- **secret**: run the prctl test on Linux only

### Build

- **pyproject**: list Windows as a supported system
- **pyproject**: list Linux and macOS as supported systems

### Documentation

- **readme**: describe several .env files and env_files
- **readme**: describe the Windows client and its install
- **readme**: describe macOS support and its limits

## 0.4.2 (2026-09-30)

### Bug Fixes

- **conf**: reach the config through the /proc entry of sudo, not sudo -C
- **conf**: hand the config over on fd 3 and keep stdin for prompts

## 0.4.1 (2026-09-30)

### Bug Fixes

- **conf**: take the command in full and mark its config with {}

### Build

- **deps**: Bump https://github.com/PyCQA/flake8

## 0.4.0 (2026-09-30)

### Features

- **unlock**: let an empty new PIN run without the agent
- **ovpn**: run sudo openvpn on a config rendered into memory only

### Build

- **deps**: Bump commitizen from 4.18.1 to 4.19.0 in the pip group
- **deps**: Bump https://github.com/commitizen-tools/commitizen
- **pre-commit**: pin markdownlint hook to node 24
- **deps**: group dependabot updates and prefix their commits
- **github**: let dependabot bump hook revs and actions
- **publish**: add the release workflow
- **deps**: keep commitizen, wyld-cz and the hook rev in step
- **github**: create dependabot.yml

## 0.3.1 (2026-09-06)

### Bug Fixes

- **cli**: show normal message on app quit

## 0.3.0 (2026-09-06)

### Features

- **config**: expand ${NAME} in a .env the way a shell would

### Refactor

- **tests**: hang the indent of a signature flake8 was rejecting

### Build

- **context**: removed local context settings

## 0.2.1 (2026-08-28)

### Bug Fixes

- **pin**: a wrong PIN is named as one, not as a codec error
- **agent**: drop an empty agent on every path and survive one that vanished
- **vault**: ask for a PIN again instead of giving up on the first one
- **agent**: never leave an empty agent behind

### Documentation

- **readme**: update readme

## 0.2.0 (2026-08-28)

### Features

- **agent**: remember the master password behind a PIN

## 0.1.2 (2026-08-26)

### Bug Fixes

- **entity**: fix wrong entity path resolve

### Build

- **pre-commit, markdown**: added exclude for changelog

## 0.1.1 (2026-08-26)

### Bug Fixes

- **vault**: no terminal to ask for the master password fixed

## 0.1.0 (2026-08-26)

### Features

- **code**: base functions added

### Bug Fixes

- **cz**: update wyld-cz

### Build

- **base**: additional repo initialization
