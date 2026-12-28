# Shared rules

Reusable workflow: `.github/workflows/shared-rules.yml`. It runs eleven rules on a pull request and on its base, and fails only for places that are new. A place already on the base is listed and never stops a merge.

## Caller

```yaml
name: Shared rules
on:
  pull_request:
  merge_group:
permissions:
  contents: read
jobs:
  shared-rules:
    uses: Dematom1/oss-workflows/.github/workflows/shared-rules.yml@<SHA> # main
```

Pin `uses` to a full commit SHA. The workflow reads its own rules from that same commit, takes no inputs and needs no secrets.

A public repository runs on `vars.CI_RUNNER_HOSTED`, or `ubuntu-latest` when unset. A private one runs on `vars.CI_RUNNER`, or a self-hosted Linux runner when unset. The runner needs `bash`, `curl`, `git`, `python3` and npm registry, PyPI and GitHub access.

## Rules

| Rule id | What it flags | Place |
| --- | --- | --- |
| `unused-python-names` | ruff F401, F811 and F841 | `file:CODE name` |
| `unused-python-code` | vulture at 60%: functions, methods and module constants that no other non-test file names | `file:name` |
| `unused-js-files` | knip: files nothing imports and no other file names | `file` |
| `unused-terraform` | tflint unused declarations and required providers | `file:declaration` |
| `unrun-scripts` | scripts that no file outside their tests names | `file` |
| `unrun-tests` | test files that no listed, workflow-run command covers | `file` |
| `forbidden-files` | Terraform state, tool backup folders, `.DS_Store`, `.bak`, `.orig`, `.rej` | `file` |
| `json-ld-script` | `JSON.stringify` placed straight in a JSON-LD script tag | `file:call` |
| `asyncio-mark` | `pytest.mark.asyncio` where `asyncio_mode` is `auto` | `file:test` |
| `workflow-repeats` | a workflow run for both `main` and its tags, or every step repeating its job's `if` | `file:job` |
| `shell-negation` | shellcheck SC2251, a `!` line that cannot fail | `file:line text` |

A place carries no line number, so moving code or renaming a file does not make an old place new. Removing the last use of something does: that place is new. A `json-ld-script` or `shell-negation` place carries the flagged text, so rewriting that text makes it new.

What the rules leave alone on purpose:

- Functions with a decorator, and methods of a class built on an imported library class, because a framework or library calls them. Decorators such as `staticmethod` and `property`, and bases such as `Enum`, `ABC` and `BaseModel`, give no such exemption.
- In test files, an import of a `Test...` or `...Tests` class, which the test runner collects. An import of `__version__`.
- Test folders, fixtures and `evals/` samples for unused code and scripts. `migrations/`, `charts/`, git hook folders, `__init__.py`, `__main__.py`, `main.py`, `setup.py` and `manage.py` for scripts.
- A workflow that reads the tag (`refs/tags`, `ref_type` or a semver tag pattern), because it does different work for a tag.

A file in a package's `bin/` folder is not used just by being there. `unused-js-files` flags it unless `package.json`'s `bin` field, another file outside tests and Markdown, or `entry_files` names it, or a used file imports it. What a used one imports counts as used too.

An encrypted `.tfvars` file does not hide a Terraform folder: `unused-terraform` skips the values git-crypt sealed and reads the declarations beside them. A folder it still cannot read shows as `folder:unreadable`.

The tools' own inline ignore comments, such as `# noqa` and `# shellcheck disable=`, still work. They do not appear in the result.

## Settings and excuses

All keys in `.github/shared-rules.yml` are optional. Patterns are relative to the repository root and take `**` and `{a,b}`.

```yaml
# A test file is covered when a command here matches it and a workflow step contains that command in its `run` script, action inputs or `env` values.
test_commands:
  - run: npm test
    files: ["test/**/*.test.js"]
# Run by a person or loaded by location, so nothing names them.
entry_files: ["desktop/*", "src/commands/*-cli.ts"]
# Python functions called by a name built at run time.
name_prefixes: ["cmd_"]
excuses:
  - rule: unused-python-code
    place: app/orders.py:cancel_order
    reason: The order desk calls it by name.
# One script of this repository's own rules.
extra_script: .github/shared-rules-extra.py
```

Without `test_commands`, every new test file is flagged.

When a step's script runs commands held in the step's `env`, list those commands, not the script. The check does not confirm that the script runs a variable, and it does not read `env` set for a whole job or workflow.

An excuse may arrive in the pull request that needs it. It passes, and the run's summary shows its reason. It needs `rule`, `place` and `reason`, copied from the failed run, and has no end date. An excuse that matches nothing is flagged as `unused-excuse`.

The base is read with its own settings, so removing a test command or an entry file shows what it was covering as new.

## Repository script

`extra_script` is a `.py`, `.sh`, `.mjs` or `.cjs` file in the repository. The version on the pull request runs twice, with the head and then the base as its working directory, and prints one JSON object per line:

```json
{"rule": "chart", "place": "charts/api", "message": "Nothing installs this chart"}
```

Its rule shows as `extra-chart`. This script is the only repository code the job executes. It gets no token, and any non-zero exit fails the check.

## Tools

Versions and hashes are pinned in `requirements.txt`, `package-lock.json`, `tflint.sha256` and `install.sh`. No tool reads the checked repository's own configuration when that configuration can execute code.

knip runs with `KNIP_DISABLE_RAW_TRANSFER=1`, because its default parser reserves 6 GiB of address space and silently reads no imports where a runner refuses that. Before it reads the repository, knip runs on two small files, one importing the other. If knip reports the imported one as unused, the check stops with `knip read no import links` instead of listing false places.

## Local run

```sh
bash shared-rules/install.sh /tmp/shared-rules
export PATH="/tmp/shared-rules/bin:$PATH" KNIP="$PWD/shared-rules/node_modules/.bin/knip"
python -I shared-rules/check.py --repo ../some-repository --base origin/main --head HEAD
python test/shared_rules_test.py
```
