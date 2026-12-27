# oss-workflows

Shared GitHub Actions workflows, actions and presets for Dematom1 open-source repositories.
Callers outside Dematom1, including `dematom-labs/workflows`, use the same interface.

## Contribution checks interface

Reusable workflow: `.github/workflows/contribution-checks.yml`. Call it from a thin caller workflow that owns `pull_request` events and concurrency. Include `opened`, `synchronize`, `reopened`, and `edited` so title/body edits rerun checks. Pin `uses` to this repository's full 40-character commit SHA. Pass `release-bot-login` as the exact release App bot login; leave it empty when no release-PR exemption is configured. The workflow emits terminal checks for PR title and generated-file protection. It uses read-only permissions and does not check out caller code. The caller must grant at least `contents: read` and `pull-requests: read`.

The non-required `Auto-merge policy (shadow)` job is advisory only. See [Standalone shadow interface](#standalone-shadow-interface) for its policy, safety limits, and reusable workflow contract.

## Standalone shadow interface

Reusable workflow: `.github/workflows/auto-merge-shadow.yml`. Pin it to a full commit SHA from a trusted, main-owned caller. It runs only F-01 through F-06, without contribution gates or a `pull_request` event. Grant `contents: read` and `pull-requests: read`. No secrets are required. It never checks out caller code or writes to GitHub.

Supply exactly one input:

- `pr-number`: a positive PR number in the calling repository. The collector fetches metadata and all file pages separately from evaluation. A head, base, or file-count change during collection fails the job for retry.
- `snapshot`: a JSON string `{ "repo": { "owner": "example", "repo": "project" }, "pr": { ... }, "files": [ ... ] }`. Use GitHub API field names. Required PR fields are `head.sha` as a full 40-character lowercase hexadecimal SHA, `head.repo.full_name` or a null `head.repo`, `author_association`, `changed_files`, `additions`, and `deletions`. `body` is optional. File entries require `filename` and retain `previous_filename` on renames. The repository must match the caller. The trusted producer must supply the complete inventory for that SHA; a count mismatch produces F-02, never a clear verdict. The workflow cannot authenticate supplied metadata or inventory against the SHA.

`runner-label` defaults to `ubuntu-latest`; callers can select their credential-free Lenovo runner label. Do not pass inherited secrets or select a runner with ambient credentials. Keep PR-controlled strings out of runner selection and workflow code.

The workflow output `result` is JSON with `flags` as `{id, reason}` objects, `wouldMerge` as a boolean, a legacy-format `verdict`, and `notEvaluated`. A clear result is advisory, not infra eligibility: F-07 through F-09 and infra eligibility are not evaluated. Attestations remain author assertions. Do not require this check or use it to authorize a merge.

Offline consumers can call `require('./scripts/auto-merge-policy.cjs').evaluatePolicy({ repo, pr, files })`. The pure function performs no I/O. `parseSnapshot(json)` validates serialized snapshot fields before evaluation. Both workflows load only this repository's module at its immutable Git blob SHA, not a mutable branch or PR code. After changing the module, update both workflow blob pins with `git hash-object scripts/auto-merge-policy.cjs`; the offline tests verify those pins.

```sh
node --test test/auto-merge-*.check.mjs
```

## Shared rules interface

Reusable workflow: `.github/workflows/shared-rules.yml`. It runs on pull requests and merge queues, and fails only for new places of unused code, unrun scripts and tests, and the other rules listed in [shared-rules/README.md](shared-rules/README.md), which also covers the caller, settings and excuses.

## Release merge interface

Composite action: `.github/actions/merge-release`. It squashes the single open release-please PR of the calling repository whose newest run of every check and every commit status is green, after rechecking its identity and head SHA. Superseded runs that a newer run replaced do not block. Pin `uses` to this repository's full 40-character commit SHA.

| Input | Value |
| --- | --- |
| `dry-run` | `"true"` (default) reports what would merge. `"false"` merges. |
| `release-author` | Required. Exact login of the release App's bot user. |
| `release-token` | Required for a real merge. A token minted in the same job for the calling repository only. |
| `read-token` | Reads PRs, checks and statuses. Defaults to the job's `github.token`. |

The action never takes an App ID or private key, and checks out no code. The calling job owns everything else:

- Grant `contents: read`, `pull-requests: read`, `checks: read`, and `statuses: read`.
- Declare the concurrency group below, which a composite action cannot declare for you.
- Mint only in a job on `main`, bound to the Environment that holds the key, and only for a schedule or a dispatch that turns dry run off. Never for a pull request event, including `pull_request_target`. Give a dry run a separate job with no Environment.

```yaml
on:
  schedule:
    - cron: "0 8 * * 1"
  workflow_dispatch:
    inputs:
      dry-run:
        description: Inspect eligibility without merging
        type: boolean
        default: true
jobs:
  preview:
    if: github.ref == 'refs/heads/main' && github.event_name == 'workflow_dispatch' && inputs.dry-run
    runs-on: ubuntu-latest
    concurrency:
      group: merge-release-${{ github.repository }}
      cancel-in-progress: false
    steps:
      - uses: Dematom1/oss-workflows/.github/actions/merge-release@<SHA>
        with:
          dry-run: "true"
          release-author: ${{ vars.RELEASE_APP_BOT_LOGIN }}
  merge:
    if: github.ref == 'refs/heads/main' && (github.event_name == 'schedule' || (github.event_name == 'workflow_dispatch' && !inputs.dry-run))
    runs-on: ubuntu-latest
    environment: trusted-main-automation
    concurrency:
      group: merge-release-${{ github.repository }}
      cancel-in-progress: false
    steps:
      - id: repository
        run: echo "name=${GITHUB_REPOSITORY#*/}" >> "$GITHUB_OUTPUT"
      - uses: actions/create-github-app-token@fee1f7d63c2ff003460e3d139729b119787bc349 # v2.2.2
        id: app
        with:
          app-id: ${{ secrets.RELEASE_APP_ID }}
          private-key: ${{ secrets.RELEASE_APP_PRIVATE_KEY }}
          owner: ${{ github.repository_owner }}
          repositories: ${{ steps.repository.outputs.name }}
          permission-contents: write
          permission-pull-requests: write
      - uses: Dematom1/oss-workflows/.github/actions/merge-release@<SHA>
        with:
          dry-run: "false"
          release-author: ${{ steps.app.outputs.app-slug }}[bot]
          release-token: ${{ steps.app.outputs.token }}
```

A blocked PR is reported in the job summary and does not fail the job; a caller that must merge checks the PR afterwards.

The reusable workflow `.github/workflows/merge-release.yml`, which took the key as secrets, is no longer on `main`. A caller pinned to an older full SHA keeps running that version until it switches to the action.

## Dependency verification interface

Reusable workflow: `.github/workflows/dependency-verify.yml`.
Renovate presets: `github>Dematom1/oss-workflows//renovate/axi#<SHA>` for npm, or `github>Dematom1/oss-workflows//renovate/go#<SHA>` for Go.
Renovate appends `.json` to the preset path. Both references use the same immutable commit SHA.

The preset waits three days after a release and schedules one non-major batch before 06:00 UTC on Monday.
Non-major updates share the batch. Major and replacement updates remain separate and require review.
Automerge depends on the caller repository's required checks and branch protection.
The preset does not change rulesets or add bypass actors.

The workflow accepts these inputs:

- `ecosystem`: `npm` by default, or `go`. Other values fail scope validation. Go uses the repository-root `go.mod` and `go.sum`.
- `shared-script-ref`: required 40-character immutable SHA for this shared repository; use the same SHA as the reusable workflow and Renovate preset.
- `install-command`, `build-command`, `test-command`, `smoke-command`: required shell commands. Smoke tests must use real binaries without writes to external systems.
- `axi-verify-command`: defaults to empty with a visible not-yet-shipped placeholder. Set it when axi-verify is available.
- `provenance-command`: npm only, defaults to `npm audit signatures`. Invalid signatures fail verification. The workflow compares registry provenance for each changed package version: if the prior version had provenance, the new version must also; missing or unavailable metadata fails that comparison. When the prior version had no provenance, the package is named in a warning.
- `lockfile-path`: npm only, defaults to `package-lock.json`, relative to the repository root.
- `node-version`: defaults to `22`.
- `bisect-max-rounds`: defaults to `8`, allowed range 1 to 32 trials, including baseline and reduced-batch checks.
- `bisect-timeout-minutes`: defaults to `20`, allowed range 1 to 60 minutes.
- `diagnostic-command`: defaults to empty for the built-in npm bisect. The workflow header documents the custom adapter's environment and report format.
Command inputs are fixed by the caller's reviewed workflow and are never taken from PR metadata; dependency PRs cannot modify that workflow because scope rejects every other file. Execution jobs run only on `pull_request`, have read-only tokens, receive no secrets, and do not persist checkout credentials.
The reporting job has `contents: read` and `pull-requests: write`; it checks out only the trusted shared-tools repository at `shared-script-ref`, never caller code, and runs no dependency code.

Verification rejects authors other than `renovate[bot]`, forks, non-default targets, and incomplete file lists.
For npm, only `package.json`, `renovate.json`, and `lockfile-path` may change. For Go, only root `go.mod`, `go.sum`, and `renovate.json` may change.
Previous filenames on renames receive the same scope check.
The caller uses `pull_request`, never `pull_request_target`, with no paths filter.

The built-in adapter supports npm lockfile version 3, including added and removed dependency paths, but not workspace links. Lockfile v2 requires a custom diagnostic command.
The npm provenance policy requires npm lockfile v3; package managers other than npm and Go need a dedicated provenance adapter before this workflow can verify them. Provenance comparisons apply to version changes at paths present in both locks. The signature command still checks the installed dependencies, including additions.
The bounded npm diff appears in the sticky PR comment. Provenance downgrades and signature failures fail verification; packages never previously carrying provenance are named in the verification summary. Raw npm diff output is labeled untrusted, escaped as text, and capped at 30,000 characters with the omitted-character count reported.

Only npm `renovate/weekly-non-major` branches run automatic bounded bisect diagnosis.
Bisect restores exact base lock entries, reproduces the original failure, checks the baseline, isolates failures, and checks the reduced batch.
Interactions, prerequisite failures, unsupported locks, timeouts, and trial limits report an inconclusive result without splitting.
Bisect reports culprit package names but does not modify the PR. Automatic splitting is deferred until a dedicated split App is provisioned and the split lifecycle is implemented. Diagnosis never waives the failure; the PR must pass full verification.

### Go module verification

With `ecosystem: go`, the workflow sets up Go from the caller's `go.mod` without a shared dependency cache.
The trusted Go adapter uses Go's own parser to summarize requirement and replacement version changes from the base and head `go.mod`.
The summary appears in the diff artifact and the sticky PR comment, labeled as untrusted diagnostic text.

Before any caller command runs, the adapter downloads all modules into a fresh cache through `https://proxy.golang.org` with `GOSUMDB=sum.golang.org`.
This independent download omits the PR's `go.sum`, so a supplied checksum cannot bypass the checksum database.
The adapter then checks the downloaded modules against the caller's `go.sum` and runs `go mod verify`.
Private-module bypasses, direct fallback, workspace overrides, insecure hosts, and ambient Go configuration are disabled for these checks.
Versioned replacements use the same checks. Local replacements fail because the public checksum database cannot verify them.
The adapter installs `golang.org/x/vuln/cmd/govulncheck@v1.9.0` and runs `govulncheck ./...` in source mode.
Scanner installation permits Go's automatic toolchain download through the same verified proxy when the scanner requires a newer Go version.
Reachable vulnerabilities and scanner errors fail verification. Imported but unreachable vulnerabilities do not fail it.
Module verification and scanning use the caller's Go toolchain. Go bisect is not supported.

## Caller configuration

A caller workflow can use the following shape after replacing `<SHA>` with a published immutable commit:

```yaml
name: Dependency verification
on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review]
permissions:
  contents: read
  pull-requests: write
jobs:
  dependencies:
    if: github.event.pull_request.user.login == 'renovate[bot]'
    uses: Dematom1/oss-workflows/.github/workflows/dependency-verify.yml@<SHA>
    with:
      shared-script-ref: <SHA>
      install-command: npm ci
      build-command: npm run build
      test-command: npm test
      smoke-command: npm run test:real
```

The caller's `renovate.json` extends the shared preset:

```json
{
  "extends": ["github>Dematom1/oss-workflows//renovate/axi#<SHA>"],
  "enabledManagers": ["npm"]
}
```

For a Go caller, use the same event, permissions, and immutable SHA with these inputs:

```yaml
with:
  shared-script-ref: <SHA>
  ecosystem: go
  install-command: go mod download
  build-command: go build ./...
  test-command: go test ./...
  smoke-command: go run ./cmd/example --help
```

Replace the smoke command with a read-only invocation of the caller's real binary.
The Go caller's `renovate.json` uses the Go preset:

```json
{
  "extends": ["github>Dematom1/oss-workflows//renovate/go#<SHA>"]
}
```

The Go preset limits updates to the `gomod` manager and sets `postUpdateOptions: ["gomodTidy"]`.
It uses the same release age, weekly schedule, grouping, and major-update review policy as the npm preset.

The manager restriction (`npm` or `gomod`) keeps the pilot within the dependency-file allowlist.
The generic preset alone does not authorize Action or workflow updates through a dependency-only gate.

The dependency-only Renovate path must check the entire caller workflow's successful `pull_request` run on the current PR head SHA, repository, and workflow identity.
Skipped, stale, failed, cancelled, missing, or timed-out runs fail the gate.
Ruleset changes belong to operations through Terraform on main, without a new bypass actor.

Adoption is limited to one pilot until its PR and first real Renovate result receive approval for rollout.

## Local checks

```sh
node --test test/*.check.mjs
```

`.github/workflows/node-tests.yml` runs the same command on every pull request.
Tests use Node's standard library and temporary fixture repositories. They also need Ruby to read YAML, Go for native `go.mod` parsing, and `actionlint`.
Downloads and vulnerability checks use offline command fixtures. No npm install or network access is needed.

## License

Licensed under [Apache-2.0](LICENSE). See [NOTICE](NOTICE).
