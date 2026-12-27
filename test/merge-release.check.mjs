import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { runInNewContext } from "node:vm";
import test from "node:test";

const root = new URL("..", import.meta.url);
const parseYaml = text => JSON.parse(execFileSync("ruby", ["-rpsych", "-rjson", "-e", "puts JSON.generate(Psych.safe_load($stdin.read))"], { encoding: "utf8", input: text }));
const read = file => readFileSync(fileURLToPath(new URL(file, root)), "utf8");
const parse = file => parseYaml(read(file));
const contribution = parse(".github/workflows/contribution-checks.yml");
const action = parse(".github/actions/merge-release/action.yml");
const selfTest = parse(".github/workflows/reusable-workflow-self-test.yml");
const example = parseYaml(read("README.md").split("## Release merge interface")[1].match(/```yaml\n([\s\S]*?)```/)[1]);
const on = workflow => workflow.on ?? workflow[true];
const script = action.runs.steps.find(step => step.with?.script).with.script;

const pr = {
  number: 7,
  html_url: "https://github.com/example/project/pull/7",
  state: "open",
  draft: false,
  title: "chore(main): release project 1.2.3",
  user: { type: "Bot", login: "release-app[bot]" },
  base: { ref: "main" },
  head: {
    ref: "release-please--branches--main",
    sha: "reviewed-head",
    repo: { full_name: "example/project" },
  },
};

const run = fields => ({
  id: 1, name: "main-required-ci", app: { slug: "github-actions" }, status: "completed", conclusion: "success",
  started_at: "2026-11-16T00:50:33Z", ...fields,
});

async function execute(mergeability, checkRuns = [run({})], env = {}, { prs = [pr], statuses = [] } = {}) {
  let pullFetches = 0;
  const reports = [];
  const delays = [];
  const merges = [];
  const failures = [];
  let checkQuery;
  let listed = 0;
  const github = {
    rest: {
      pulls: { list: "pulls", get: async () => ({ data: mergeability[pullFetches++] ?? pr }) },
      checks: { listForRef: "checks" },
      repos: { getCombinedStatusForRef: async () => ({ data: { statuses, total_count: statuses.length } }) },
    },
    paginate: async (endpoint, params) => endpoint === "pulls" ? (listed++, prs) : (checkQuery = params, checkRuns),
  };
  const core = {
    info() {},
    setFailed(message) { failures.push(message); },
    summary: { addHeading() { return this; }, addRaw(message) { reports.push(message); return this; }, async write() {} },
  };
  await runInNewContext(`(async () => { ${script}\n })()`, {
    github,
    core,
    context: { repo: { owner: "example", repo: "project" } },
    async fetch(url, request) {
      merges.push({ url, ...request });
      return { ok: true, status: 200, json: async () => ({ merged: true, message: "Pull Request successfully merged" }) };
    },
    process: { env: { RELEASE_AUTHOR: "release-app[bot]", DRY_RUN: "true", GITHUB_API_URL: "https://api.github.com", RELEASE_TOKEN: "", ...env } },
    setTimeout(callback, milliseconds) { delays.push(milliseconds); callback(); return 0; },
  });
  return { listed, pullFetches, reports: reports.join("\n"), delays, merges, mergeCalls: merges.length, failures, checkQuery };
}

test("shared workflows expose caller contracts", () => {
  assert.ok(on(contribution)?.workflow_call);
  assert.equal(on(contribution).workflow_call.inputs["release-bot-login"].type, "string");
  assert.equal(contribution.permissions["pull-requests"], "read");
  assert.deepEqual(Object.keys(contribution.jobs).sort(), ["auto-merge-policy", "classify", "generated-files", "title"]);
  assert.ok(Object.hasOwn(on(selfTest) ?? {}, "workflow_dispatch"));
  assert.deepEqual(on(selfTest).pull_request.types, ["opened", "synchronize", "reopened", "edited"]);
  assert.deepEqual(on(selfTest).pull_request.paths, [".github/actions/**", ".github/workflows/**"]);
  assert.equal(selfTest.jobs.contribution.uses, "./.github/workflows/contribution-checks.yml");
  assert.equal(selfTest.jobs.contribution.if, "github.event_name == 'pull_request'");
});

// Intent: the merge logic accepts at most a short-lived repository token and a
// read token, so no App key crosses into shared code.
test("the merge action takes tokens, never an App key or a checkout", () => {
  assert.deepEqual(Object.keys(action.inputs).sort(), ["dry-run", "read-token", "release-author", "release-token"]);
  assert.equal(action.inputs["dry-run"].default, "true");
  assert.equal(action.inputs["read-token"].default, "${{ github.token }}");
  assert.equal(action.runs.steps.length, 1);
  assert.match(action.runs.steps[0].uses, /^actions\/github-script@[0-9a-f]{40}$/);
  assert.equal(action.runs.steps[0].with["github-token"], "${{ inputs.read-token }}");
  assert.deepEqual(action.runs.steps[0].env, {
    RELEASE_TOKEN: "${{ inputs.release-token }}",
    RELEASE_AUTHOR: "${{ inputs.release-author }}",
    DRY_RUN: "${{ inputs.dry-run }}",
  });
});

// Intent: the self-test exercises real eligibility on each pull request that
// changes an action or workflow, with no write path and no key.
test("the self-test dry run reaches no secret, Environment or App token", () => {
  assert.doesNotMatch(JSON.stringify(selfTest), /secrets|environment|create-github-app-token|RELEASE_APP/i);
  assert.deepEqual(selfTest.permissions, { contents: "read", "pull-requests": "read", checks: "read", statuses: "read" });
  const job = selfTest.jobs["merge-dry-run"];
  assert.equal(job.if, undefined);
  assert.equal(job.permissions, undefined);
  assert.equal(job.steps[0].with["persist-credentials"], false);
  assert.deepEqual(job.steps[1], {
    uses: "./.github/actions/merge-release",
    with: { "dry-run": "true", "release-author": "dematom1-oss-release[bot]" },
  });
});

// Intent: callers keep concurrency, mint only for a real merge on main, and
// their dry runs hold no key. The README example is what callers copy.
test("the documented caller keeps the key in the real merge job only", () => {
  const { preview, merge } = example.jobs;
  for (const job of [preview, merge]) {
    assert.deepEqual(job.concurrency, { group: "merge-release-${{ github.repository }}", "cancel-in-progress": false });
  }
  assert.deepEqual(on(example).workflow_dispatch.inputs["dry-run"], { description: "Inspect eligibility without merging", type: "boolean", default: true });
  // These conditions use only operators JavaScript evaluates the same way here.
  const runs = (job, ref, event, dryRun) => runInNewContext(job.if.replaceAll("inputs.dry-run", 'inputs["dry-run"]'),
    { github: { ref, event_name: event }, inputs: { "dry-run": dryRun } });
  for (const [ref, event, dryRun, expected] of [
    ["refs/heads/main", "schedule", null, "merge"],
    ["refs/heads/main", "workflow_dispatch", false, "merge"],
    ["refs/heads/main", "workflow_dispatch", true, "preview"],
    ["refs/heads/next", "schedule", null, "neither"],
    ["refs/heads/next", "workflow_dispatch", false, "neither"],
    ["refs/heads/main", "pull_request_target", null, "neither"],
    ["refs/pull/7/merge", "pull_request", null, "neither"],
    ["refs/heads/main", "push", null, "neither"],
    ["refs/heads/main", "workflow_run", null, "neither"],
    ["refs/heads/main", "repository_dispatch", null, "neither"],
  ]) {
    const label = `${event} on ${ref}, dry-run ${dryRun}`;
    assert.equal(runs(preview, ref, event, dryRun), expected === "preview", label);
    assert.equal(runs(merge, ref, event, dryRun), expected === "merge", label);
  }
  assert.doesNotMatch(JSON.stringify(preview), /secrets|environment|create-github-app-token/);
  assert.equal(merge.environment, "trusted-main-automation");
  const repository = merge.steps.find(step => step.id === "repository");
  const directory = mkdtempSync(join(tmpdir(), "merge-release-check-"));
  try {
    // A real file, as on a runner: Linux cannot open /dev/stdout when Node makes it a socket.
    const output = join(directory, "output");
    execFileSync("bash", ["-c", repository.run], {
      env: { ...process.env, GITHUB_REPOSITORY: "fixture-owner/fixture-repository", GITHUB_OUTPUT: output },
    });
    assert.equal(readFileSync(output, "utf8"), "name=fixture-repository\n");
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
  assert.equal(merge.steps.find(step => step.id === "app").with.repositories, "${{ steps.repository.outputs.name }}");
});

test("a real merge sends one head-bound squash with the release token", async () => {
  const clean = { ...pr, mergeable: true, mergeable_state: "clean" };
  const result = await execute([pr, clean], [run({})], { DRY_RUN: "false", RELEASE_TOKEN: "release-token" });
  assert.equal(result.mergeCalls, 1);
  const [merge] = result.merges;
  assert.equal(merge.url, "https://api.github.com/repos/example/project/pulls/7/merge");
  assert.equal(merge.method, "PUT");
  assert.equal(merge.headers.authorization, "Bearer release-token");
  assert.deepEqual(JSON.parse(merge.body), { sha: "reviewed-head", merge_method: "squash" });
  assert.deepEqual(result.failures, []);
});

test("a head that moves during inspection is not merged", async () => {
  const moved = { ...pr, head: { ...pr.head, sha: "newer-head" }, mergeable: true, mergeable_state: "clean" };
  const result = await execute([pr, moved], [run({})], { DRY_RUN: "false", RELEASE_TOKEN: "release-token" });
  assert.match(result.reports, /identity or head changed/);
  assert.equal(result.mergeCalls, 0);
});

// Intent: candidate identity is preserved now that the caller names the author.
test("a release PR from another author is not a candidate", async () => {
  const result = await execute([pr], [run({})], { RELEASE_AUTHOR: "other-app[bot]" });
  assert.match(result.reports, /found 0 matching release App PRs/);
  assert.equal(result.pullFetches, 0);
});

test("a missing author or merge token fails before any read", async () => {
  for (const [env, message] of [
    [{ RELEASE_AUTHOR: "" }, "release-author is required."],
    [{ DRY_RUN: "false" }, "release-token is required for a real merge."],
  ]) {
    const result = await execute([pr], [run({})], env);
    assert.deepEqual(result.failures, [message]);
    assert.equal(result.listed, 0);
    assert.equal(result.pullFetches, 0);
    assert.equal(result.checkQuery, undefined);
    assert.equal(result.mergeCalls, 0);
  }
});

test("re-polls mergeability, then dry-runs only after it resolves", async () => {
  const result = await execute([pr, { ...pr, mergeable: null }, { ...pr, mergeable: null }, { ...pr, mergeable: true, mergeable_state: "clean" }]);
  assert.equal(result.pullFetches, 4);
  assert.deepEqual(result.delays, [3000, 3000]);
  assert.match(result.reports, /Dry run: would squash/);
  assert.equal(result.mergeCalls, 0);
});

test("leaves unresolved mergeability inconclusive without attempting a merge", async () => {
  const result = await execute([pr, ...Array.from({ length: 5 }, () => ({ ...pr, mergeable: null }))]);
  assert.equal(result.pullFetches, 6);
  assert.deepEqual(result.delays, [3000, 3000, 3000, 3000]);
  assert.match(result.reports, /has not finished computing mergeability/);
  assert.doesNotMatch(result.reports, /mergeable=null/);
  assert.equal(result.mergeCalls, 0);
});

test("a superseded cancelled run does not block once the newest run succeeded", async () => {
  const clean = { ...pr, mergeable: true, mergeable_state: "clean" };
  const result = await execute([pr, clean], [
    run({ id: 1, conclusion: "cancelled", started_at: "2026-11-16T00:50:33Z" }),
    run({ id: 2, started_at: "2026-11-16T00:57:07Z" }),
  ]);
  assert.match(result.reports, /Dry run: would squash/);
  assert.equal(result.mergeCalls, 0);
});

test("blocks when the newest run of a check was cancelled, whatever order runs arrive in", async () => {
  const result = await execute([pr], [
    run({ id: 2, conclusion: "cancelled", started_at: "2026-11-16T00:57:07Z" }),
    run({ id: 1, started_at: "2026-11-16T00:50:33Z" }),
  ]);
  assert.match(result.reports, /checks missing, pending or failing/);
  assert.match(result.reports, /main-required-ci: completed\/cancelled/);
  assert.equal(result.mergeCalls, 0);
});

test("blocks when the newest run of a check failed", async () => {
  const result = await execute([pr], [
    run({ id: 1, started_at: "2026-11-16T00:50:33Z" }),
    run({ id: 2, conclusion: "failure", started_at: "2026-11-16T00:57:07Z" }),
  ]);
  assert.match(result.reports, /main-required-ci: completed\/failure/);
  assert.equal(result.mergeCalls, 0);
});

test("blocks when the newest run of a check is still pending", async () => {
  const result = await execute([pr], [
    run({ id: 2, status: "queued", conclusion: null, started_at: null }),
    run({ id: 1, started_at: "2026-11-16T00:50:33Z" }),
  ]);
  assert.match(result.reports, /main-required-ci: queued/);
  assert.equal(result.mergeCalls, 0);
});

test("reads every run, not filter=latest, and keeps the newest started run even if an older one completed later", async () => {
  const clean = { ...pr, mergeable: true, mergeable_state: "clean" };
  const result = await execute([pr, clean], [
    run({ id: 1, conclusion: "cancelled", started_at: "2026-11-16T00:50:33Z", completed_at: "2026-11-16T01:10:00Z" }),
    run({ id: 2, started_at: "2026-11-16T00:57:07Z", completed_at: "2026-11-16T01:00:00Z" }),
  ]);
  assert.equal(result.checkQuery.filter, "all");
  assert.match(result.reports, /Dry run: would squash/);
});

test("blocks when no check run exists for the head", async () => {
  const result = await execute([pr], []);
  assert.match(result.reports, /checks missing, pending or failing/);
  assert.equal(result.mergeCalls, 0);
});

test("an older failure from another app is not hidden by a newer run with the same name", async () => {
  const result = await execute([pr], [
    run({ id: 3, started_at: "2026-11-16T00:57:07Z" }),
    run({ id: 1, app: { slug: "other-app" }, conclusion: "failure", started_at: "2026-11-16T00:50:33Z" }),
  ]);
  assert.match(result.reports, /main-required-ci: completed\/failure/);
  assert.equal(result.mergeCalls, 0);
});

// Intent: eligibility, dry runs and the head-bound squash hold for every
// combination, not only the examples above. The expected answer is typed beside
// each input, never derived from the action.
test("a merge is requested only when every condition holds, over every combination", async () => {
  const earlier = "2026-11-16T00:50:33Z";
  const later = "2026-11-16T00:57:07Z";
  const passed = run({ id: 1, started_at: earlier });
  const failed = run({ id: 1, started_at: earlier, conclusion: "failure" });
  const histories = [
    { runs: [], state: "none" },
    { runs: [passed], state: "green" },
    { runs: [failed], state: "red" },
    { runs: [passed, run({ id: 2, started_at: later, conclusion: "failure" })], state: "red" },
    { runs: [run({ id: 2, started_at: later }), failed], state: "green" },
    { runs: [passed, run({ id: 2, started_at: null, status: "queued", conclusion: null })], state: "red" },
    { runs: [passed, run({ id: 2, started_at: later, app: { slug: "other-app" }, conclusion: "failure" })], state: "red" },
  ];
  const statusSets = [
    { statuses: [], state: "none" },
    { statuses: [{ context: "ci", state: "success" }], state: "green" },
    { statuses: [{ context: "ci", state: "pending" }], state: "red" },
    { statuses: [{ context: "ci", state: "failure" }], state: "red" },
  ];
  const candidates = [
    { pr, eligible: true },
    { pr: { ...pr, draft: true } },
    { pr: { ...pr, base: { ref: "next" } } },
    { pr: { ...pr, head: { ...pr.head, repo: { full_name: "fork/project" } } } },
    { pr: { ...pr, head: { ...pr.head, ref: "feature" } } },
    { pr: { ...pr, title: "chore(main): bump" } },
    { pr: { ...pr, user: { type: "Bot", login: "other-app[bot]" } } },
  ];
  const mergeabilities = [
    { mergeable: true, mergeable_state: "clean" },
    { mergeable: true, mergeable_state: "blocked" },
    { mergeable: false, mergeable_state: "dirty" },
    { mergeable: null, mergeable_state: "unknown" },
  ];
  let cases = 0;
  let merged = 0;
  for (const dryRun of ["false", "true", "", "False"])
    for (const token of ["release-token", ""])
      for (const candidate of candidates)
        for (const open of [1, 2])
          for (const moved of [false, true])
            for (const history of histories)
              for (const status of statusSets)
                for (const mergeability of mergeabilities) {
                  const second = { ...candidate.pr, ...mergeability, head: { ...candidate.pr.head, sha: moved ? "newer-head" : "reviewed-head" } };
                  const result = await execute([candidate.pr, ...Array(5).fill(second)], history.runs,
                    { DRY_RUN: dryRun, RELEASE_TOKEN: token },
                    { prs: Array(open).fill(candidate.pr), statuses: status.statuses });
                  const green = history.state !== "red" && status.state !== "red" &&
                    (history.state === "green" || status.state === "green");
                  const expected = dryRun === "false" && token !== "" && candidate.eligible === true && open === 1 &&
                    !moved && green && mergeability.mergeable === true && mergeability.mergeable_state === "clean";
                  const label = JSON.stringify({ dryRun, token, candidate: candidate.pr, open, moved, history, status, mergeability });
                  assert.equal(result.mergeCalls, expected ? 1 : 0, label);
                  if (expected) assert.equal(JSON.parse(result.merges[0].body).sha, "reviewed-head", label);
                  cases++;
                  merged += result.mergeCalls;
                }
  assert.equal(cases, 25088);
  assert.ok(merged > 0);
});
