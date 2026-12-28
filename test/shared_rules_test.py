"""Behaviour of shared-rules/check.py over real git repositories and the real pinned tools.

Run with the Python that shared-rules/install.sh creates, its bin on PATH and KNIP set.
"""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

CHECK = Path(__file__).resolve().parents[1] / "shared-rules" / "check.py"
sys.path.insert(0, str(CHECK.parent))
import check  # noqa: E402

PYPROJECT = '[project]\nname = "shop"\nversion = "1.0.0"\n\n[tool.pytest.ini_options]\nasyncio_mode = "auto"\n'
PACKAGE = '{"name": "shop", "type": "module", "scripts": {"test": "node --test"}}\n'
CI = """on:
  pull_request:
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - run: npm test
"""
BASE = {
    "pyproject.toml": PYPROJECT,
    "package.json": PACKAGE,
    "src/index.js": "console.log('shop')\n",
    ".github/workflows/ci.yml": CI,
}
SETTINGS = ".github/shared-rules.yml"
TESTS = "test_commands:\n  - run: npm test\n    files: ['test/**/*.test.js']\n"

# One bad sample of each of the eleven rules.
WASTE = {
    "shop/prices.py": "import os\n\n\ndef total(items):\n    return sum(items)\n\n\nprint(total([1]))\n",
    "shop/orders.py": "def cancel_order(order):\n    order.state = 'cancelled'\n",
    "src/banner.js": "export const banner = 'sale'\n",
    "infra/main.tf": 'variable "region" {\n  type = string\n}\n',
    "scripts/backfill-prices.sh": "#!/usr/bin/env bash\necho backfill\n",
    "test/cart.spec.js": "import test from 'node:test'\ntest('cart', () => {})\n",
    "infra/terraform.tfstate.backup": "{}\n",
    "src/product-page.tsx": (
        "export default function Page({ product }) {\n"
        '  return <script type="application/ld+json">{JSON.stringify(product)}</script>\n'
        "}\n"
        "Page({ product: {} })\n"
    ),
    "test/test_stock.py": "import pytest\n\n\n@pytest.mark.asyncio\nasync def test_stock():\n    assert True\n",
    ".github/workflows/release.yml": (
        "on:\n  push:\n    branches: [main]\n    tags: ['v*']\njobs:\n  build:\n    runs-on: ubuntu-latest\n"
        "    steps:\n      - run: echo build\n"
    ),
    "scripts/check-scope.sh": "#!/usr/bin/env bash\nset -e\n! grep -q other scoped.txt\necho ok\n",
    "README.md": "Run `scripts/check-scope.sh` before a release. The shop has prices and orders modules.\n",
    "src/routes.js": "import './product-page.tsx'\n",
}
EXPECTED = {
    ("unused-python-names", "shop/prices.py:F401 os"),
    ("unused-python-code", "shop/orders.py:cancel_order"),
    ("unused-js-files", "src/banner.js"),
    ("unused-js-files", "src/routes.js"),
    ("unused-terraform", 'infra/main.tf:variable "region"'),
    ("unrun-scripts", "scripts/backfill-prices.sh"),
    ("unrun-tests", "test/cart.spec.js"),
    ("unrun-tests", "test/test_stock.py"),
    ("forbidden-files", "infra/terraform.tfstate.backup"),
    ("json-ld-script", "src/product-page.tsx:JSON.stringify(product)"),
    ("asyncio-mark", "test/test_stock.py:test_stock"),
    ("workflow-repeats", ".github/workflows/release.yml:main-and-tags"),
    ("shell-negation", "scripts/check-scope.sh:! grep -q other scoped.txt"),
}

# What git-crypt commits for a file holding: region = "ca-west-1"
ENCRYPTED = (
    b'\x00GITCRYPT\x00\xcfF-\xd7\xf5T\xde\x82\xd5\x11\xb7\xe9\xb3l\x04\xef\x88\xc8\xdd\x99\xb7\xf0\xc3$k"\xe9\xa3\x97\xb8;\x7f\x99'
)

# Shapes the plan's measurement found flagged by mistake, and their near neighbours.
HONEST = {
    "shop/__init__.py": "from shop.version import __version__\n",
    "shop/version.py": "__version__ = '1.0.0'\n",
    "test/test_plan.py": "from test.plan_cases import PlanTests\nfrom test.plan_cases import TestTotals\n",
    "test/plan_cases.py": "class PlanTests:\n    pass\n\n\nclass TestTotals:\n    pass\n",
    "shop/server.py": (
        "from http.server import BaseHTTPRequestHandler, HTTPServer\n\n\n"
        "class Handler(BaseHTTPRequestHandler):\n"
        "    def do_OPTIONS(self):\n        self.send_response(204)\n\n"
        "    def log_message(self, *args):\n        pass\n\n\n"
        "HTTPServer(('127.0.0.1', 0), Handler)\n"
    ),
    "shop/routes.py": "from shop.web import app\n\n\n@app.get('/health')\ndef health():\n    return 'ok'\n",
    "shop/web.py": "from fastapi import FastAPI\n\napp = FastAPI()\n",
    "shop/commands.py": "def cmd_refund():\n    return 1\n",
    "shop/colors.py": "from enum import Enum\n\n\nclass Color(Enum):\n    RED = 1\n\n\nprint(Color)\n",
    "shop/server_start.py": "import shop.server\nimport shop.routes\nimport shop.commands\nimport shop.colors\n"
                            "print(shop.server, shop.routes, shop.commands, shop.colors)\n",
    "evals/refund/files/sample.py": "def test_database_image():\n    return None\n\n\nLIMIT = 3\n",
    "desktop/barrc": "#!/usr/bin/env bash\necho bar\n",
    "desktop/windows.sh": "#!/usr/bin/env bash\necho windows\n",
    "tools/purge-cli.js": "console.log('purge')\n",
    "src/commands/reindex-cli.js": "console.log('reindex')\n",
    "server/api/track.post.js": "export default () => 'ok'\n",
    "infra/main.tf": 'variable "region" {\n  type = string\n}\n\noutput "region" {\n  value = var.region\n}\n',
    "test/cart.test.js": "import test from 'node:test'\ntest('cart', () => {})\n",
    "src/safe-page.tsx": (
        "export default function Page({ product }) {\n"
        '  const data = JSON.stringify(product).replace(/</g, "\\\\u003c")\n'
        '  return <script type="application/ld+json">{data}</script>\n'
        "}\n"
    ),
    "src/inline-page.tsx": (
        "export default function Page({ product }) {\n"
        '  return <script type="application/ld+json">{JSON.stringify(product).replace(/</g, "\\\\u003c")}</script>\n'
        "}\n"
    ),
    "src/app.js": "import './safe-page'\nimport './inline-page'\n",
    "test/test_loop.py": (
        "import pytest\n\n\n@pytest.mark.asyncio(loop_scope='module')\nasync def test_loop():\n    assert True\n"
    ),
    "strict/pytest.ini": "[pytest]\n",
    "strict/test_mode.py": "import pytest\n\n\n@pytest.mark.asyncio\nasync def test_mode():\n    assert True\n",
    ".github/workflows/images.yml": (
        "on:\n  push:\n    branches: [main]\n    tags: ['v*']\njobs:\n  publish:\n    runs-on: ubuntu-latest\n"
        "    steps:\n      - run: echo ${{ github.ref_type }}\n"
        "  deploy:\n    if: github.ref == 'refs/heads/main'\n    runs-on: ubuntu-latest\n"
        "    steps:\n      - run: echo one\n      - if: failure()\n        run: echo two\n"
        "  e2e:\n    if: inputs.run\n    runs-on: ubuntu-latest\n"
        "    steps:\n      - if: inputs.runTests\n        run: echo one\n      - if: inputs.runTests\n        run: echo two\n"
    ),
    "scripts/guard.sh": "#!/usr/bin/env bash\nset -e\nif ! grep -q other scoped.txt; then echo ok; fi\n",
    "README.md": "Run `scripts/guard.sh`.\n",
    ".github/workflows/ci.yml": CI + "      - run: |\n          python -m pytest test strict\n",
    SETTINGS: (
        "test_commands:\n"
        "  - run: npm test\n    files: ['test/**/*.test.js']\n"
        "  - run: python -m pytest test strict\n    files: ['{test,strict}/**/test_*.py']\n"
        "entry_files: ['desktop/*', 'tools/*.js', 'src/commands/*-cli.js', 'src/app.js', 'shop/server_start.py']\n"
        "name_prefixes: [cmd_]\n"
    ),
}


def git(repo, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                    *args], cwd=repo, check=True, capture_output=True)


def commit(repo, files):
    for name, content in files.items():
        path = repo / name
        if content is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
    git(repo, "add", "-A", "-f")
    git(repo, "commit", "--allow-empty", "-m", "change")


class Repository(unittest.TestCase):
    def repository(self, base, head):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        repo = Path(holder.name)
        git(repo, "init", "-q")
        commit(repo, base)
        commit(repo, head)
        return repo

    def places(self, repo):
        result = check.evaluate(repo, "HEAD^1", "HEAD")
        return {
            "new": {(p.rule, p.place) for p in result["new"]},
            "old": {(p.rule, p.place) for p in result["old"]},
            "excused": {(p.rule, p.place, reason) for p, reason in result["excused"]},
        }

    def cli(self, repo):
        """The exit code and everything the job log shows."""
        output = io.StringIO()
        with mock.patch.object(sys, "argv", ["check.py", "--repo", str(repo)]), \
                mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": ""}), contextlib.redirect_stdout(output):
            code = check.main()
        return code, output.getvalue()


class Rules(Repository):
    """Intent: the approved plan's eleven rules each stop a new bad place."""

    def test_a_bad_sample_of_each_rule_is_new(self):
        found = self.places(self.repository({**BASE, SETTINGS: TESTS}, WASTE))
        self.assertEqual(found["new"], EXPECTED)

    def test_a_string_method_that_leaves_the_closing_tag_in_is_not_an_escape(self):
        for chain in (".trim()", '.replace(/</g, "\\u003c")', '.replace(/<a/g, "\\\\u003c")', '.replace("<", "\\\\u003c")',
                      '.replace(/</g, "\\\\u003c<")'):
            page = WASTE["src/product-page.tsx"].replace("stringify(product)", "stringify(product)" + chain)
            repo = self.repository(BASE, {"src/product-page.tsx": page, "src/index.js": "import './product-page'\n"})
            self.assertEqual(self.places(repo)["new"],
                             {("json-ld-script", "src/product-page.tsx:JSON.stringify(product)")})

    def test_an_enum_named_through_its_module_is_no_library_class(self):
        code = "import enum\n\n\nclass Size(enum.Enum):\n    def label(self):\n        return self.name\n\n\nprint(Size)\n"
        repo = self.repository(BASE, {"shop/sizes.py": code, "shop/main.py": "import shop.sizes\nprint(shop.sizes)\n"})
        self.assertEqual(self.places(repo)["new"], {("unused-python-code", "shop/sizes.py:label")})

    def test_a_bin_file_is_unused_unless_something_runs_imports_or_declares_it(self):
        """Intent: the check "reports a file under bin/ that nothing runs or imports", and "files named in
        package.json's bin field, or declared in entry_files, still count as used"."""
        log = "console.log('ok')\n"
        head = {
            "package.json": '{"name": "search-console-axi", "type": "module",'
                            ' "bin": {"search-console-axi": "./dist/bin/search-console-axi.js"}}\n',
            "tsconfig.json": '{"compilerOptions": {"module": "NodeNext", "rootDir": ".", "outDir": "dist"}}\n',
            "bin/search-console-axi.ts": "#!/usr/bin/env node\nimport '../src/report.js'\n",
            "src/report.ts": log,
            ".github/workflows/ci.yml": CI + "      - run: node bin/verify-package.ts\n",
            "bin/verify-package.ts": "import './package-files.js'\n",
            "bin/package-files.ts": log,
            "bin/live-lab.ts": "import '../src/lab-site.js'\n",
            "src/lab-site.ts": log,
            SETTINGS: "entry_files: [bin/live-lab.ts]\n",
            # Unused files that import each other, as search-console-axi's three do.
            "bin/indexing.ts": "import './auth.js'\n",
            "bin/auth.ts": "import './setup-check.js'\n",
            "bin/setup-check.ts": log,
        }
        self.assertEqual(self.places(self.repository(BASE, head))["new"], {
            ("unused-js-files", "bin/auth.ts"),
            ("unused-js-files", "bin/indexing.ts"),
            ("unused-js-files", "bin/setup-check.ts"),
        })

    def test_honest_look_alikes_pass(self):
        """Intent: the false alarms the plan measured do not stop a merge."""
        found = self.places(self.repository(BASE, HONEST))
        self.assertEqual(found["new"], set())


class EncryptedTerraform(Repository):
    """Intent: report "unused Terraform variables, locals and providers in a repository whose .tfvars files are
    git-crypt encrypted, instead of one unreadable place per root"."""

    USED = 'variable "region" {}\n\noutput "region" {\n  value = var.region\n}\n'

    def test_new_unused_declarations_beside_encrypted_values_are_new(self):
        base = {
            **BASE, "infra/main.tf": self.USED, "infra/old.tf": 'variable "zone" {}\n',
            "infra/terraform.tfvars": ENCRYPTED, "infra/prod.auto.tfvars.json": ENCRYPTED,
        }
        head = {"infra/extra.tf": (
            'variable "size" {}\n\nlocals {\n  tier = "small"\n}\n\n'
            'terraform {\n  required_providers {\n    random = {\n      source = "hashicorp/random"\n    }\n  }\n}\n'
        )}
        found = self.places(self.repository(base, head))
        self.assertEqual(found["new"], {
            ("unused-terraform", 'infra/extra.tf:variable "size"'),
            ("unused-terraform", "infra/extra.tf:local.tier"),
            ("unused-terraform",
             "infra/extra.tf:provider 'random' is declared in required_providers but not used by the module"),
        })
        self.assertEqual(found["old"], {("unused-terraform", 'infra/old.tf:variable "zone"')})


class NewOnly(Repository):
    """Intent: an old place never stops a merge."""

    def test_old_places_pass_when_the_change_is_elsewhere_or_moves_them(self):
        base = {**BASE, **WASTE, SETTINGS: TESTS}
        head = {"infra/main.tf": None, "infra/variables.tf": WASTE["infra/main.tf"],
                "scripts/backfill-prices.sh": None, 'scripts/backfill-"all".sh': WASTE["scripts/backfill-prices.sh"],
                "src/index.js": "console.log('shop open')\n"}
        repo = self.repository(base, head)
        found = self.places(repo)
        self.assertEqual(found["new"], set())
        self.assertLessEqual(
            {("unused-terraform", 'infra/variables.tf:variable "region"'), ("unrun-scripts", 'scripts/backfill-"all".sh')},
            found["old"],
        )
        code, _ = self.cli(repo)
        self.assertEqual(code, 0)

    def test_only_the_added_place_fails_beside_old_ones(self):
        second = WASTE["shop/orders.py"] + "\n\ndef reopen_order(order):\n    order.state = 'open'\n"
        repo = self.repository({**BASE, **WASTE, SETTINGS: TESTS}, {"shop/orders.py": second})
        self.assertEqual(self.places(repo)["new"], {("unused-python-code", "shop/orders.py:reopen_order")})
        code, log = self.cli(repo)
        self.assertEqual(code, 1)
        self.assertIn("::error file=shop/orders.py,line=5,title=unused-python-code::", log)

    def test_adopting_settings_does_not_turn_old_tests_into_new_places(self):
        old = {"test/legacy.spec.js": WASTE["test/cart.spec.js"]}
        repo = self.repository({**BASE, **old}, {SETTINGS: TESTS})
        self.assertEqual(self.places(repo)["new"], set())

    def test_broken_settings_on_the_base_do_not_stop_the_change_that_repairs_them(self):
        repo = self.repository({**BASE, SETTINGS: "excuses: [{rule: x}]\n"}, {SETTINGS: TESTS})
        code, _ = self.cli(repo)
        self.assertEqual(code, 0)

    def test_an_empty_settings_list_is_refused_with_its_name_and_can_be_repaired(self):
        for key in ("test_commands", "excuses"):
            code, log = self.cli(self.repository(BASE, {SETTINGS: f"{key}:\n"}))
            self.assertEqual(code, 2)
            self.assertIn(f"{key} must be a list", log)
            code, _ = self.cli(self.repository({**BASE, SETTINGS: f"{key}:\n"}, {SETTINGS: TESTS}))
            self.assertEqual(code, 0)

    def test_a_settings_file_that_is_not_a_mapping_is_refused(self):
        for text in ("[]\n", "false\n"):
            code, log = self.cli(self.repository(BASE, {SETTINGS: text}))
            self.assertEqual(code, 2)
            self.assertIn("only these keys are read", log)

    def test_dropping_a_listed_command_leaves_its_tests_unrun(self):
        base = {**BASE, "test/cart.test.js": HONEST["test/cart.test.js"], SETTINGS: TESTS}
        repo = self.repository(base, {SETTINGS: "test_commands: []\n"})
        self.assertEqual(self.places(repo)["new"], {("unrun-tests", "test/cart.test.js")})

    def test_a_listed_command_no_workflow_runs_covers_nothing(self):
        mentions = CI.replace("- run: npm test", "- name: npm run e2e\n        run: |\n          # npm run e2e\n          npm test")
        head = {"test/cart.test.js": HONEST["test/cart.test.js"], SETTINGS: TESTS.replace("npm test", "npm run e2e"),
                ".github/workflows/ci.yml": mentions}
        repo = self.repository(BASE, head)
        self.assertEqual(self.places(repo)["new"], {("unrun-tests", "test/cart.test.js")})

    def test_a_command_in_a_step_variable_covers_its_tests_until_it_leaves_the_variable(self):
        """Intent: "a test command that a workflow holds in a step's env variable counts as run, and removing it flags
        the test as unrun"."""
        def workflow(alerts, shared="TZ: UTC"):
            return (
                f"on:\n  pull_request:\nenv:\n  {shared}\njobs:\n  helm-validate:\n    runs-on: ubuntu-latest\n"
                "    steps:\n      - name: Run selected Helm checks in parallel\n"
                "        run: python3 -u scripts/ci_helm_checks.py\n        env:\n          HELM_ALL: 'true'\n"
                f"          CHECK_ALERTS: |\n            set -euo pipefail\n            {alerts}\n"
                "          CHECK_CHARTS: |\n            bash charts/pemby/tests/render_test.sh\n"
            )

        command = "python3 scripts/tests/test_production_incident.py"
        base = {
            **BASE,
            "scripts/tests/test_production_incident.py": "import unittest\n\nunittest.main()\n",
            "charts/pemby/tests/render_test.sh": "#!/usr/bin/env bash\nhelm template charts/pemby\n",
            "scripts/ci_helm_checks.py": "import os\n\nprint(os.environ['CHECK_ALERTS'], os.environ['CHECK_CHARTS'])\n",
            SETTINGS: (
                f"test_commands:\n  - run: {command}\n    files: [scripts/tests/test_production_incident.py]\n"
                "  - run: bash charts/pemby/tests/render_test.sh\n    files: [charts/pemby/tests/render_test.sh]\n"
            ),
        }
        ci = ".github/workflows/ci.yml"
        incident = ("unrun-tests", "scripts/tests/test_production_incident.py")
        for name, head, new in (
            ("kept", workflow(f"{command} --verbose"), set()),
            ("removed", workflow("echo done"), {incident}),
            ("commented out", workflow(f"# {command}"), {incident}),
            ("held by no step", workflow("echo done", f"NOTE: {command}"), {incident}),
        ):
            with self.subTest(name):
                repo = self.repository({**base, ci: workflow(command)}, {ci: head})
                found = self.places(repo)
                self.assertEqual(found["new"], new)
                self.assertEqual({place for place in found["old"] if place[0] == "unrun-tests"}, set())


class Excuses(Repository):
    """Intent: "The pull request itself, with a written reason you can read"."""

    BASE = {**BASE, "README.md": "The shop keeps its orders module.\n"}
    PLACE = ("unused-python-code", "shop/orders.py:cancel_order")

    def excuse(self, reason):
        return (f"excuses:\n  - rule: {self.PLACE[0]}\n    place: {self.PLACE[1]}\n    reason: {reason}\n")

    def test_an_excuse_in_the_same_change_passes_and_shows_its_reason(self):
        head = {"shop/orders.py": WASTE["shop/orders.py"], SETTINGS: self.excuse("The order desk calls it by name")}
        repo = self.repository(self.BASE, head)
        code, log = self.cli(repo)
        self.assertEqual(code, 0)
        self.assertIn("The order desk calls it by name", log)
        self.assertEqual(self.places(repo)["excused"], {(*self.PLACE, "The order desk calls it by name")})

    def test_an_excuse_without_a_reason_is_refused(self):
        head = {"shop/orders.py": WASTE["shop/orders.py"], SETTINGS: self.excuse("''")}
        code, log = self.cli(self.repository(self.BASE, head))
        self.assertEqual(code, 2)
        self.assertIn("written reason", log)

    def test_an_excuse_that_matches_nothing_is_flagged_once_it_is_new(self):
        repo = self.repository(self.BASE, {SETTINGS: self.excuse("Left over")})
        self.assertEqual(self.places(repo)["new"], {("unused-excuse", SETTINGS)})
        commit(repo, {"src/index.js": "console.log('later')\n"})
        later = self.places(repo)
        self.assertEqual((later["new"], later["old"]), (set(), {("unused-excuse", SETTINGS)}))

    def test_removing_the_excused_code_without_its_excuse_is_new(self):
        base = {**self.BASE, "shop/orders.py": WASTE["shop/orders.py"], SETTINGS: self.excuse("Called by name")}
        repo = self.repository(base, {"shop/orders.py": None})
        self.assertEqual(self.places(repo)["new"], {("unused-excuse", SETTINGS)})


class RepositoryScript(Repository):
    """Intent: "Accept one extra repository script"."""

    SCRIPT = (
        "import json, pathlib\n"
        "for path in sorted(pathlib.Path('charts').glob('*.txt')):\n"
        "    print(json.dumps({'rule': 'chart', 'place': path.as_posix(), 'message': 'Nothing reads this chart'}))\n"
    )

    def test_its_places_fail_only_when_new_even_when_the_script_is_new(self):
        base = {**BASE, "charts/old.txt": "old\n"}
        head = {"charts/new.txt": "new\n", ".github/charts.py": self.SCRIPT,
                SETTINGS: "extra_script: .github/charts.py\n"}
        found = self.places(self.repository(base, head))
        self.assertEqual(found["new"], {("extra-chart", "charts/new.txt")})
        self.assertIn(("extra-chart", "charts/old.txt"), found["old"])

    def test_it_reads_the_encrypted_values_the_terraform_rule_sets_aside(self):
        script = (
            "import json, pathlib\n"
            "for path in pathlib.Path('infra').glob('*.tfvars'):\n"
            "    print(json.dumps({'rule': 'values', 'place': path.as_posix(), 'message': path.read_bytes().hex()}))\n"
        )
        head = {"infra/terraform.tfvars": ENCRYPTED, ".github/values.py": script,
                SETTINGS: "extra_script: .github/values.py\n"}
        base = {**BASE, "infra/main.tf": 'terraform {\n  required_version = ">= 1.9"\n}\n'}
        result = check.evaluate(self.repository(base, head), "HEAD^1", "HEAD")
        self.assertEqual([(p.place, p.message) for p in result["new"]],
                         [("infra/terraform.tfvars", ENCRYPTED.hex())])

    def test_it_cannot_make_a_new_place_look_old(self):
        unused = "import os\n"
        plant = f"import pathlib\npathlib.Path('../base/shop/prices.py').write_text({unused!r})\n"
        head = {"shop/prices.py": unused, ".github/charts.py": plant, SETTINGS: "extra_script: .github/charts.py\n"}
        repo = self.repository({**BASE, "shop/prices.py": ""}, head)
        self.assertEqual(self.places(repo)["new"], {("unused-python-names", "shop/prices.py:F401 os")})

    def test_a_failing_script_fails_the_check(self):
        head = {".github/charts.py": "raise SystemExit('boom')\n", SETTINGS: "extra_script: .github/charts.py\n"}
        code, log = self.cli(self.repository(BASE, head))
        self.assertEqual(code, 2)
        self.assertIn("boom", log)


@unittest.skipUnless(sys.platform == "linux", "only Linux enforces an address space limit")
class ImportLinks(Repository):
    """Intent: "reads frontend import links on the private runner, or fails loudly when it cannot"."""

    # Without its extension, so only knip can tell that the import names the file.
    LINKED = {"src/index.js": "import './banner'\n", "src/banner.js": "console.log('sale')\n"}

    def limited_knip(self, first=""):
        """The real knip under a limit that its 6 GiB parser buffer cannot fit in."""
        real = Path(os.environ["KNIP"]).absolute()
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        modules = Path(holder.name)
        (modules / "knip").symlink_to(real.parent.parent / "knip")
        knip = modules / ".bin" / "knip"
        knip.parent.mkdir()
        knip.write_text(f'#!/bin/sh\nulimit -v {6 * 1024 * 1024} || exit 9\n{first}\nexec "{real}" "$@"\n', encoding="utf-8")
        knip.chmod(0o755)
        return mock.patch.dict(os.environ, {"KNIP": str(knip)})

    def test_an_imported_file_passes_and_an_unused_one_fails_with_little_address_space(self):
        repo = self.repository(BASE, {**self.LINKED, "src/unused.js": "console.log('unused')\n"})
        with self.limited_knip():
            self.assertEqual(self.places(repo)["new"], {("unused-js-files", "src/unused.js")})

    def test_a_knip_that_reads_no_links_stops_the_check(self):
        # The last two hide files from knip, so they must not hide the missing links with them.
        # They are on the base too, because a probe that works there would stop the check as well.
        for name, files in (
            ("plain", {}),
            ("every file an entry", {SETTINGS: "entry_files: ['**/*.js']\n"}),
            ("only listed files tracked", {".gitignore": "/*\n!/src/\n!/package.json\n"}),
        ):
            with self.subTest(name), self.limited_knip(first="unset KNIP_DISABLE_RAW_TRANSFER"):
                code, log = self.cli(self.repository({**BASE, **files}, self.LINKED))
                self.assertEqual(code, 2)
                self.assertIn("knip read no import links", log)
                self.assertNotIn("src/banner.js", log)


class NoRepositoryCode(Repository):
    """Intent: "Tools ... run no repository code"."""

    def test_configuration_files_that_would_execute_are_not_loaded(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        marker = Path(holder.name) / "ran"
        write = f"require('node:fs').writeFileSync({str(marker)!r}, 'ran')\n"
        module = f"import fs from 'node:fs'\nfs.writeFileSync({str(marker)!r}, 'ran')\nexport default {{}}\n"
        head = {
            "package.json": '{"name": "shop", "type": "module", "knip": {"vite": true},'
                            ' "devDependencies": {"vite": "7.0.0", "eslint": "9.0.0", "next": "16.0.0"}}\n',
            "knip.config.js": module, "knip.ts": module, "vite.config.js": module, "eslint.config.js": module,
            "next.config.js": module, ".eslintrc.cjs": write,
            "pnpm-workspace.yaml": "packages: []\ninclude: ['./evil.cjs']\n", "evil.cjs": write,
        }
        self.places(self.repository(BASE, head))
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
