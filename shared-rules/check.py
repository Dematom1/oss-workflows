"""Run the shared rules on a revision and on its base, and fail only for new places.

A place is (rule, "path" or "path:name"). It carries no line number, so moving
code does not make an old place new.
"""

import argparse
import ast
import collections
import configparser
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import warnings
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import vulture
import yaml

SETTINGS = ".github/shared-rules.yml"
SETTINGS_KEYS = {"test_commands", "entry_files", "name_prefixes", "excuses", "extra_script"}

VENDORED = {"node_modules", "vendor", "third_party"}
TEST_FILE = re.compile(
    r"(^|/)(tests?|Tests|__tests__|fixtures|testdata|evals)/|(^|/)test[_-][^/]*$|(^|/)conftest\.py$"
    r"|_test\.[^/]*$|\.(test|spec|check)\.[^/]*$"
)
# A file a test runner is meant to pick up, as opposed to a helper beside it.
RUNNABLE_TEST = re.compile(
    r"(^|/)test_[^/]*\.(py|sh)$|_test\.(py|go|sh)$|\.(test|spec|check)\.[cm]?[jt]sx?$"
    r"|\.test\.sh$|\.bats$|\.tftest\.hcl$"
)
FIXTURE = re.compile(r"(^|/)(fixtures|testdata|evals)/")
# Loaded by location or by a framework, never by name.
FOUND_BY_PLACE = re.compile(
    r"(^|/)(alembic\w*/versions|migrations?|charts|\.githooks|\.husky)/"
    r"|(^|/)(__init__|__main__|main|setup|manage)\.py$|(^|/)index\.[cm]js$"
)
SCRIPT_SUFFIXES = {".py", ".sh", ".bash", ".zsh", ".rb", ".mjs", ".cjs"}
JS_ENTRIES = [
    "{index,main,cli,server}.{js,mjs,cjs,ts,mts,tsx,jsx}",
    "src/{index,main,cli,server,router,routeTree.gen}.{js,ts,tsx,jsx}",
    "{,src/}{routes,pages,app}/**/*.{js,jsx,ts,tsx}",
    "{,src/}{middleware,instrumentation}.{js,ts}",
    "{scripts,test,tests,examples,e2e}/**/*.{js,mjs,cjs,ts,mts}",
    "{,src/}server/{routes,api,plugins,middleware,tasks}/**/*.{js,ts}",
    "**/*.{test,spec,stories,check}.{js,mjs,cjs,ts,tsx,jsx}",
    "**/*.config.{js,mjs,cjs,ts,mts}",
    "**/*.d.ts",
]
LOCKFILES = {"package-lock.json", "uv.lock", "bun.lock", "pnpm-lock.yaml", "yarn.lock", "poetry.lock"}
WORD = re.compile(r"[\w-]+")


class ToolError(RuntimeError):
    pass


@dataclass(frozen=True)
class Place:
    rule: str
    place: str
    message: str
    line: int = 0

    @property
    def path(self):
        return self.place.split(":", 1)[0]


def run(args, cwd, ok=(0,), env=None):
    done = subprocess.run(args, cwd=cwd, capture_output=True, text=True, errors="replace", env=env)
    if done.returncode not in ok:
        raise ToolError(f"{Path(args[0]).name} exited {done.returncode}: {done.stderr.strip()[-2000:]}")
    return done.stdout


def tool(name):
    beside = Path(sys.executable).parent / name
    found = str(beside) if beside.exists() else shutil.which(name)
    if not found:
        raise ToolError(f"{name} is not installed")
    return found


class Tree:
    """The tracked files of one revision, without symlinks."""

    def __init__(self, repo, revision, into, settings):
        self.root = Path(into)
        self.settings = settings
        env = {**os.environ, "GIT_INDEX_FILE": str(self.root) + ".index"}
        run(["git", "read-tree", revision], repo, env=env)
        run(["git", "checkout-index", "-a", "-f", f"--prefix={self.root}/"], repo, env=env)
        self.files = []
        for directory, folders, names in os.walk(self.root):
            for name in folders + names:
                path = Path(directory, name)
                if path.is_symlink():
                    path.unlink()
                elif path.is_file():
                    self.files.append(path.relative_to(self.root).as_posix())
        self.files.sort()
        self._texts = {}
        self._words = None

    def text(self, path):
        if path not in self._texts:
            file = self.root / path
            try:
                self._texts[path] = "" if file.stat().st_size > 1_500_000 else file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                self._texts[path] = ""
        return self._texts[path]

    def own_files(self, *suffixes):
        return [
            p for p in self.files
            if (not suffixes or p.endswith(suffixes)) and not VENDORED.intersection(p.split("/")[:-1])
        ]

    def shebang(self, path):
        with open(self.root / path, "rb") as file:
            head = file.read(120)
        return head.split(b"\n", 1)[0].decode("utf-8", "replace") if head.startswith(b"#!") else ""

    def is_entry(self, path):
        # The settings file runs the repository's own rule script.
        return path == self.settings.get("extra_script") or matches(path, self.settings.get("entry_files", []))

    def namers(self, word):
        """Non-test files that contain the word. The settings file never counts."""
        if self._words is None:
            self._words = collections.defaultdict(set)
            for path in self.own_files():
                name = path.rsplit("/", 1)[-1]
                if TEST_FILE.search(path) or path == SETTINGS or name in LOCKFILES or "CHANGELOG" in name:
                    continue
                for found in set(WORD.findall(self.text(path))):
                    self._words[found].add(path)
        return self._words.get(word, set())


def matches(path, globs):
    return any(PurePosixPath(path).full_match(glob) for glob in expand(globs))


def expand(globs):
    for glob in globs:
        brace = re.search(r"\{([^{}]*)\}", glob)
        if brace:
            yield from expand([glob[: brace.start()] + part + glob[brace.end():] for part in brace[1].split(",")])
        else:
            yield glob


def parsed_python(tree):
    """Each Python file with its syntax tree, plus a place for each unreadable one."""
    for path in tree.own_files(".py"):
        try:
            yield path, ast.parse((tree.root / path).read_bytes()), None
        except (SyntaxError, ValueError) as error:
            yield path, None, error


def unused_python_names(tree):
    files = tree.own_files(".py")
    if not files:
        return []
    out = run(
        [tool("ruff"), "check", "--isolated", "--no-cache", "--select=F401,F811,F841",
         "--output-format=json", "--exit-zero", *files],
        tree.root,
    )
    places = []
    for found in json.loads(out):
        if found["code"] not in {"F401", "F811", "F841"}:
            continue
        path = Path(found["filename"]).resolve().relative_to(tree.root.resolve()).as_posix()
        quoted = re.findall(r"`([^`]+)`", found["message"])
        name = quoted[-1] if found["code"] == "F811" and quoted else (quoted[0] if quoted else "")
        last = name.rsplit(".", 1)[-1]
        # pytest collects an imported test by its name, so importing it is using it.
        if found["code"] == "F401" and TEST_FILE.search(path) and re.match(r"Test[A-Z0-9_]|test_|[A-Z]\w*Tests?$", last):
            continue
        # Importing a version is how a package publishes it.
        if found["code"] == "F401" and last == "__version__":
            continue
        places.append(Place("unused-python-names", f"{path}:{found['code']} {name}", found["message"],
                            found["location"]["row"]))
    return places


# Bases that never call a method the project did not name itself.
PASSIVE_BASES = {"BaseModel", "BaseSettings", "Enum", "IntEnum", "StrEnum", "NamedTuple", "TypedDict", "Protocol", "ABC"}
PLAIN_DECORATORS = {"staticmethod", "classmethod", "property", "abstractmethod", "cached_property", "override"}


def decorator_name(node):
    if isinstance(node, ast.Call):
        node = node.func
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")


def library_bases(module):
    """Names this module imports, so a class built on one can be recognised."""
    names = set()
    for node in ast.walk(module):
        if isinstance(node, (ast.Import, ast.ImportFrom)) and not getattr(node, "level", 0):
            origin = getattr(node, "module", None)
            for alias in node.names:
                names.add((alias.asname or alias.name.split(".")[0], (origin or alias.name).split(".")[0]))
    return dict(names)


def unused_python_code(tree):
    sources, places = {}, []
    for path, module, error in parsed_python(tree):
        if error:
            places.append(Place("unused-python-code", f"{path}:unreadable", f"Python cannot parse this file: {error}"))
        elif not TEST_FILE.search(path):
            sources[path] = module
    if not sources:
        return places
    local = {part.removesuffix(".py") for path in tree.own_files(".py") for part in path.split("/")}
    scanner = vulture.Vulture()
    for path in sources:
        scanner.scan((tree.root / path).read_text(encoding="utf-8", errors="replace"), filename=path)

    functions, constants = {}, set()
    for path, module in sources.items():
        imported = library_bases(module)
        for node in module.body:
            targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                constants.update((path, t.id) for t in targets if isinstance(t, ast.Name) and t.id.isupper())
        owner = {}
        for node in ast.walk(module):
            if isinstance(node, ast.ClassDef):
                bases = [ast.unparse(base).split("[")[0].split(".") for base in node.bases]
                external = any(
                    # "enum.Enum" is imported as its first part and known by its last.
                    b[0] in imported and imported[b[0]] not in local and b[-1] not in PASSIVE_BASES for b in bases
                )
                for child in node.body:
                    owner[child] = external
        for node in ast.walk(module):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                functions[(path, node.name, node.lineno)] = (
                    # A decorator hands the function to a framework that calls it,
                    # and a library calls the methods of a class built on its own.
                    any(decorator_name(d) not in PLAIN_DECORATORS for d in node.decorator_list),
                    owner.get(node, False),
                )
                # vulture reports a decorated function at its first decorator.
                for decorator in node.decorator_list:
                    functions[(path, node.name, decorator.lineno)] = functions[(path, node.name, node.lineno)]

    prefixes = tuple(tree.settings.get("name_prefixes", []))
    for item in scanner.get_unused_code(min_confidence=60):
        path, name = str(item.filename), item.name
        if item.typ == "variable":
            if (path, name) not in constants:
                continue
        elif item.typ in {"function", "method", "property"}:
            decorated, library = functions.get((path, name, item.first_lineno), (False, False))
            if decorated or library or (prefixes and name.startswith(prefixes)):
                continue
        else:
            continue
        if tree.is_entry(path) or tree.namers(name) - {path}:
            continue
        places.append(Place("unused-python-code", f"{path}:{name}", f"No code uses the {item.typ} {name}",
                            item.first_lineno))
    return places


def unrun_scripts(tree):
    places = []
    for path in tree.own_files():
        pure = PurePosixPath(path)
        if pure.suffix not in SCRIPT_SUFFIXES and (pure.suffix or not tree.shebang(path)):
            continue
        if TEST_FILE.search(path) or FOUND_BY_PLACE.search(path) or tree.is_entry(path):
            continue
        names = {pure.stem, pure.stem.replace("-", "_")}
        if not any(tree.namers(name) - {path} for name in names):
            places.append(Place("unrun-scripts", path, "No file outside its tests names this script"))
    return places


def workflow_files(tree):
    return [p for p in tree.files if re.match(r"\.github/(workflows/[^/]+|actions/.+/action)\.ya?ml$", p)]


def load_yaml(tree, path):
    try:
        return yaml.safe_load(tree.text(path))
    except yaml.YAMLError:
        return None


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from strings(child)


def commands(workflow):
    """What a workflow may execute: run scripts, action inputs and step variables, not names, conditions or comments."""
    if isinstance(workflow, dict):
        # A step's script can run the commands its variables hold. Other env blocks belong to no one step.
        executed = {"run", "with", "env"} if "run" in workflow or "uses" in workflow else {"run", "with"}
        for key, value in workflow.items():
            if key in executed:
                for text in strings(value):
                    yield " ".join(" ".join(line for line in text.splitlines() if not line.lstrip().startswith("#")).split())
            else:
                yield from commands(value)
    elif isinstance(workflow, list):
        for child in workflow:
            yield from commands(child)


def unrun_tests(tree):
    tests = [p for p in tree.own_files() if RUNNABLE_TEST.search(p) and not FIXTURE.search(p)]
    if not tests:
        return []
    ran = [text for p in workflow_files(tree) for text in commands(load_yaml(tree, p))]
    globs = []
    for command in tree.settings.get("test_commands", []):
        wanted = " ".join(command["run"].split())
        if any(wanted in text for text in ran):
            globs += command["files"]
    return [
        Place("unrun-tests", path, f"No test command in {SETTINGS} that a workflow runs covers this file")
        for path in tests if not matches(path, globs)
    ]


FORBIDDEN = re.compile(
    r"\.tfstate(\.[^/]*)?$|(^|/)\.terraform/|(^|/)\.DS_Store$|\.(bak|orig|rej)$|(^|/)[^/]*\.backup/"
    r"|(^|/)\.[^/]*-backups?/"
)


def forbidden_files(tree):
    return [
        Place("forbidden-files", path, "This file should never be committed")
        for path in tree.files if FORBIDDEN.search(path) and not FIXTURE.search(path)
    ]


JSON_LD_RULES = """
id: json-ld-script
language: {language}
rule:
  kind: call_expression
  pattern: JSON.stringify($$$ARGS)
  not:
    inside:
      # A later step of the same method chain that replaces "<" with an escape.
      # The u003c escape needs two backslashes in the source: with one it is "<" again.
      stopBy:
        not:
          any:
            - kind: member_expression
            - kind: call_expression
      kind: call_expression
      # A string pattern replaces only the first "<" unless the method is replaceAll.
      any:
        - all:
            - has:
                field: function
                regex: '\\.replace(All)?$'
            - has:
                field: arguments
                regex: '^\\(\\s*/</g\\s*,\\s*[''"](\\\\\\\\u003[cC]|&lt;)[''"]\\s*,?\\s*\\)$'
        - all:
            - has:
                field: function
                regex: '\\.replaceAll$'
            - has:
                field: arguments
                regex: '^\\(\\s*[''"]<[''"]\\s*,\\s*[''"](\\\\\\\\u003[cC]|&lt;)[''"]\\s*,?\\s*\\)$'
  inside:
    stopBy: end
    any:
      - kind: jsx_element
        has:
          kind: jsx_opening_element
          regex: 'application/ld\\+json'
      - kind: jsx_self_closing_element
        regex: 'application/ld\\+json'
      - kind: template_string
        regex: '<script[^>]*application/ld\\+json'
      - kind: object
        has:
          kind: pair
          regex: 'application/ld\\+json'
"""


def scan(rules, files, tree):
    if not files:
        return []
    # ast-grep reads sgconfig.yml from the working directory, and that file can
    # load native libraries, so it runs outside the tree.
    with tempfile.TemporaryDirectory() as elsewhere:
        out = run(
            [tool("ast-grep"), "scan", "--inline-rules", rules, "--json=compact",
             *[str(tree.root / f) for f in files]],
            elsewhere, ok=(0, 1),
        )
    return [
        (Path(m["file"]).relative_to(tree.root).as_posix(), m["range"]["start"]["line"] + 1, m["text"])
        for m in json.loads(out or "[]")
    ]


def json_ld_script(tree):
    places = []
    for language, suffixes in (("Tsx", (".tsx", ".jsx", ".js", ".mjs")), ("TypeScript", (".ts", ".mts"))):
        files = [f for f in tree.own_files(*suffixes)
                 if "application/ld+json" in tree.text(f) and not TEST_FILE.search(f)]
        rules = JSON_LD_RULES.format(language=language)
        if language == "TypeScript":
            rules = rules.split("      - kind: jsx_element")[0] + "      - kind: template_string" \
                + rules.split("      - kind: template_string")[1]
        for path, line, text in scan(rules, files, tree):
            places.append(Place("json-ld-script", f"{path}:{' '.join(text.split())}",
                                "JSON.stringify does not escape </script> inside a JSON-LD tag", line))
    return places


def pytest_mode(tree, path):
    """asyncio_mode from the nearest pytest configuration above the file."""
    folder = PurePosixPath(path).parent
    for directory in [folder, *folder.parents]:
        for name in ("pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg"):
            config = (directory / name).as_posix()
            if config not in tree.files:
                continue
            try:
                if name == "pyproject.toml":
                    section = tomllib.loads(tree.text(config)).get("tool", {}).get("pytest", {})
                    section = section.get("ini_options", section) if section else None
                else:
                    parser = configparser.ConfigParser(interpolation=None)
                    parser.read_string(tree.text(config))
                    title = "tool:pytest" if name == "setup.cfg" else "pytest"
                    section = dict(parser[title]) if title in parser else None
            except (tomllib.TOMLDecodeError, configparser.Error):
                section = None
            # pytest.ini counts even when it is empty.
            if section is not None or name == "pytest.ini":
                return str((section or {}).get("asyncio_mode", "")).strip().strip("\"'")
    return ""


def asyncio_mark(tree):
    def bare(node):
        if isinstance(node, ast.Call):
            if node.args or node.keywords:
                return False
            node = node.func
        return isinstance(node, ast.Attribute) and ast.unparse(node) == "pytest.mark.asyncio"

    places = []
    for path, module, error in parsed_python(tree):
        if error or "pytest.mark.asyncio" not in tree.text(path) or pytest_mode(tree, path) != "auto":
            continue

        def visit(node, scope):
            for child in ast.iter_child_nodes(node):
                inner = scope
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    inner = [*scope, child.name]
                    for decorator in child.decorator_list:
                        if bare(decorator):
                            add(".".join(inner), decorator.lineno)
                elif isinstance(child, ast.Assign) and any(getattr(t, "id", "") == "pytestmark" for t in child.targets):
                    values = child.value.elts if isinstance(child.value, (ast.List, ast.Tuple)) else [child.value]
                    if any(bare(v) for v in values):
                        add(".".join([*scope, "pytestmark"]), child.lineno)
                visit(child, inner)

        def add(name, line):
            places.append(Place("asyncio-mark", f"{path}:{name}",
                                "asyncio_mode is auto, so this mark does nothing", line))

        visit(module, [])
    return places


def condition(value):
    return re.sub(r"\s+|\$\{\{|\}\}", "", str(value or ""))


def workflow_repeats(tree):
    places = []
    for path in workflow_files(tree):
        workflow = load_yaml(tree, path)
        if not isinstance(workflow, dict):
            continue
        # YAML 1.1 reads the key "on" as true.
        on = workflow.get("on", workflow.get(True))
        push = on.get("push") if isinstance(on, dict) else None
        if isinstance(push, dict) and push.get("tags") and {"main", "master"} & set(push.get("branches") or []):
            # A workflow that tells the two apart does different work for each.
            if not re.search(r"refs/tags|ref_type|type=(semver|ref,event=tag)", tree.text(path)):
                places.append(Place("workflow-repeats", f"{path}:main-and-tags",
                                    "Runs the same work for a push to main and for its tag"))
        for name, job in (workflow.get("jobs") or {}).items():
            if not isinstance(job, dict):
                continue
            wanted, steps = condition(job.get("if")), job.get("steps") or []
            # "inputs.run" is not a repeat of "inputs.runTests".
            whole = re.compile(rf"(?<![\w.-]){re.escape(wanted)}(?![\w.-])")
            if wanted and len(steps) > 1 and all(whole.search(condition(s.get("if"))) for s in steps):
                places.append(Place("workflow-repeats", f"{path}:{name}",
                                    "Every step repeats the condition its job already has"))
    return places


def shell_negation(tree):
    files = []
    for path in tree.own_files():
        suffix = PurePosixPath(path).suffix
        if suffix in {".sh", ".bash", ".bats"} or (not suffix and re.search(r"\b(ba|da|k)?sh\b", tree.shebang(path))):
            if not FIXTURE.search(path):
                files.append(path)
    if not files:
        return []
    out = run(
        [tool("shellcheck"), "--norc", "--include=SC2251", "--format=json1", *files],
        tree.root, ok=(0, 1),
    )
    places = []
    for found in json.loads(out)["comments"]:
        if found["code"] != 2251:
            continue
        text = tree.text(found["file"]).split("\n")[found["line"] - 1]
        places.append(Place("shell-negation", f"{found['file']}:{' '.join(text.split())}",
                            "A bare ! never stops the script, so this line cannot fail", found["line"]))
    return places


GIT_CRYPT_HEADER = b"\0GITCRYPT\0"


def unused_terraform(tree):
    folders = sorted({PurePosixPath(p).parent.as_posix() for p in tree.own_files(".tf")
                      if ".terraform" not in p.split("/")})
    if not folders:
        return []
    # tflint loads a folder's .tfvars and reads nothing there when one is
    # ciphertext. A value never decides whether a declaration is used, so the
    # encrypted ones are set aside for tflint and put back for whatever reads the tree next.
    encrypted = {}
    for path in tree.own_files(".tfvars", ".tfvars.json"):
        file = tree.root / path
        content = file.read_bytes()
        if content.startswith(GIT_CRYPT_HEADER):
            encrypted[file] = content
            file.unlink()
    try:
        return tflint_places(tree, folders)
    finally:
        for file, content in encrypted.items():
            file.write_bytes(content)


def tflint_places(tree, folders):
    places = []
    with tempfile.NamedTemporaryFile("w", suffix=".hcl") as config:
        # The repository's own .tflint.hcl can name plugin binaries to run.
        config.write('config {\n  call_module_type = "none"\n}\nplugin "terraform" {\n  enabled = true\n}\n')
        config.flush()
        for folder in folders:
            args = [tool("tflint"), f"--config={config.name}", f"--chdir={folder}", "--format=json",
                    "--only=terraform_unused_declarations", "--only=terraform_unused_required_providers"]
            done = subprocess.run(args, cwd=tree.root, capture_output=True, text=True)
            try:
                report = json.loads(done.stdout)
            except ValueError:
                raise ToolError(f"tflint failed in {folder}: {done.stderr.strip()[-2000:]}") from None
            if report["errors"]:
                places.append(Place("unused-terraform", f"{folder}:unreadable",
                                    f"tflint cannot read this folder: {report['errors'][0]['message']}"))
            for issue in report["issues"]:
                name = issue["range"]["filename"]
                if not name.startswith(folder + "/") and folder != ".":
                    name = f"{folder}/{name}"
                declared = re.sub(r" is declared but .*| is missing.*", "", issue["message"])
                places.append(Place("unused-terraform", f"{name}:{declared}", issue["message"],
                                    issue["range"]["start"]["line"]))
    return places


def knip_plugins(knip):
    names = (knip.parent.parent / "knip/dist/types/PluginNames.js").read_text(encoding="utf-8")
    return re.findall(r"'([^']+)'", names)


def knip_unused(knip, folder, home, config):
    """The files knip reports as unused in a folder, relative to it."""
    path = folder / "shared-rules.knip.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    out = run(
        [str(knip), "--config", path.name, "--include", "files", "--reporter", "json", "--no-exit-code",
         "--no-config-hints"],
        folder,
        # knip's faster way to read a file reserves 6 GiB of address space. Where that
        # fails, knip hides the error and reports every imported file as unused.
        env={"PATH": os.environ["PATH"], "HOME": str(home), "KNIP_DISABLE_RAW_TRANSFER": "1"},
    )
    path.unlink()
    return {issue["file"] for issue in json.loads(out)["issues"] if issue.get("files")}


def knip_follows_imports(knip, off):
    # Apart from the checked repository, whose entry files, .gitignore or own folders could hide the answer.
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder).resolve()
        (folder / "package.json").write_text("{}", encoding="utf-8")
        (folder / "importer.js").write_text("import './imported.js'\n", encoding="utf-8")
        (folder / "imported.js").write_text("console.log('imported')\n", encoding="utf-8")
        return not knip_unused(knip, folder, folder, {**off, "entry": ["importer.js"], "project": ["*.js"]})


def named_elsewhere(tree):
    """A test for whether a file outside tests and documents, other than itself, names a file."""
    others = [p for p in tree.own_files()
              if not p.endswith(".md") and p != SETTINGS and not TEST_FILE.search(p)]

    def named(path):
        pure = PurePosixPath(path)
        forms = [re.escape(pure.name)]
        if pure.parent.name:
            forms.append(re.escape(f"{pure.parent.name}/{pure.stem}"))
        name = re.compile(rf"(?<![\w-])(?:{'|'.join(forms)})(?![\w-])")
        return any(p != path and name.search(tree.text(p)) for p in others)

    return named


def unused_js_files(tree):
    packages = [PurePosixPath(p).parent for p in tree.own_files("package.json")
                if PurePosixPath(p).name == "package.json" and not FIXTURE.search(p)]
    if not packages:
        return []
    knip = os.environ.get("KNIP") or shutil.which("knip")
    if not knip:
        raise ToolError("knip is not installed; set KNIP to its binary")
    knip = Path(knip).absolute()
    off = {name: False for name in knip_plugins(knip)}
    if not knip_follows_imports(knip, off):
        manifests = ", ".join((package / "package.json").as_posix() for package in packages)
        raise ToolError(f"knip read no import links, so it would report imported files as unused in {manifests}")
    named = named_elsewhere(tree)
    # knip executes its configuration files, so it gets a copy that holds none of
    # the repository's own and runs with every plugin off.
    with tempfile.TemporaryDirectory() as copy:
        copy = Path(copy).resolve()
        for path in tree.own_files():
            name = PurePosixPath(path).name
            if re.match(r"\.?knip(\.config)?\.[a-z]+$", name) or re.match(r"(pnpm-workspace|\.yarnrc)\.ya?ml$", name):
                continue
            (copy / path).parent.mkdir(parents=True, exist_ok=True)
            if name == "package.json":
                try:
                    manifest = json.loads(tree.text(path))
                    manifest.pop("knip", None)
                    manifest.pop("workspaces", None)
                    (copy / path).write_text(json.dumps(manifest), encoding="utf-8")
                    continue
                except (ValueError, AttributeError):
                    pass
            shutil.copyfile(tree.root / path, copy / path)

        flagged = set()
        for package in packages:
            nested = [other.relative_to(package).as_posix() + "/**" for other in packages
                      if other != package and other.is_relative_to(package)]
            entries = list(expand(JS_ENTRIES))
            # A package can hold unused files in bin/, so only a file something names is a command there:
            # package.json's bin field, a workflow or another script. As an entry, it keeps what it imports used.
            entries += [path.relative_to(package).as_posix()
                        for path in map(PurePosixPath, tree.own_files(".js", ".mjs", ".cjs", ".ts", ".mts"))
                        if path.is_relative_to(package / "bin") and named(path.as_posix())]
            for glob in expand(tree.settings.get("entry_files", [])):
                if package.as_posix() == ".":
                    entries.append(glob)
                elif glob.startswith(package.as_posix() + "/"):
                    entries.append(glob[len(package.as_posix()) + 1:])
                elif glob.startswith("**/"):
                    entries.append(glob)
            unused = knip_unused(knip, copy / package, copy, {
                **off, "entry": entries, "project": ["**/*.{js,jsx,mjs,cjs,ts,tsx,mts,cts}"],
                "ignore": ["public/**", "dist/**", "build/**", *nested],
            })
            flagged.update((package / file).as_posix() for file in unused)

    return [Place("unused-js-files", path, "No file imports or names this file") for path in sorted(flagged)
            if not (tree.is_entry(path) or FIXTURE.search(path) or named(path))]


def extra(tree, script):
    """The repository's own rule script, taken from the revision under check."""
    if not script:
        return []
    interpreter = {".py": [sys.executable], ".sh": ["bash"], ".mjs": ["node"], ".cjs": ["node"]}
    suffix = PurePosixPath(script).suffix
    if suffix not in interpreter:
        raise ToolError(f"extra_script must end in one of {', '.join(interpreter)}: {script}")
    with tempfile.TemporaryDirectory() as home:
        out = run([*interpreter[suffix], str(script)], tree.root,
                  env={"PATH": os.environ["PATH"], "HOME": home, "LANG": "C.UTF-8"})
    places = []
    for line in out.splitlines():
        if not line.strip():
            continue
        try:
            found = json.loads(line)
            places.append(Place(f"extra-{found['rule']}", found["place"], found["message"]))
        except (ValueError, KeyError, TypeError):
            raise ToolError(f"extra_script must print one JSON object with rule, place and message "
                            f"per line, not: {line[:200]}") from None
    return places


RULES = {
    "unused-python-names": unused_python_names,
    "unused-python-code": unused_python_code,
    "unused-js-files": unused_js_files,
    "unused-terraform": unused_terraform,
    "unrun-scripts": unrun_scripts,
    "unrun-tests": unrun_tests,
    "forbidden-files": forbidden_files,
    "json-ld-script": json_ld_script,
    "asyncio-mark": asyncio_mark,
    "workflow-repeats": workflow_repeats,
    "shell-negation": shell_negation,
}


def read_settings(repo, revision):
    done = subprocess.run(["git", "cat-file", "blob", f"{revision}:{SETTINGS}"], cwd=repo, capture_output=True)
    if done.returncode:
        return {}
    try:
        settings = yaml.safe_load(done.stdout)
    except yaml.YAMLError as error:
        raise ToolError(f"{SETTINGS} is not valid YAML: {error}") from None
    # An empty file means no settings; "[]" or "false" is a mistake to report.
    settings = {} if settings is None else settings
    check_settings(settings)
    return settings


def check_settings(settings):
    def fail(why):
        raise ToolError(f"{SETTINGS}: {why}")

    def words(value):
        return isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value)

    if not isinstance(settings, dict) or set(settings) - SETTINGS_KEYS:
        fail(f"only these keys are read: {', '.join(sorted(SETTINGS_KEYS))}")
    for key in ("entry_files", "name_prefixes"):
        if not words(settings.get(key, [])):
            fail(f"{key} must be a list of non-empty strings")
    for key in ("test_commands", "excuses"):
        if not isinstance(settings.get(key, []), list):
            fail(f"{key} must be a list")
    for command in settings.get("test_commands", []):
        if not (isinstance(command, dict) and set(command) == {"run", "files"}
                and words([command["run"]]) and words(command["files"])):
            fail("each test_commands entry needs run (a command) and files (a list of patterns)")
    for excuse in settings.get("excuses", []):
        if not (isinstance(excuse, dict) and set(excuse) == {"rule", "place", "reason"}
                and words(list(excuse.values()))):
            fail(f"each excuse needs a rule, a place and a written reason, and nothing else: {excuse}")


def evaluate(repo, base, head):
    repo = Path(repo).resolve()
    head_settings = read_settings(repo, head)
    try:
        base_settings = read_settings(repo, base)
    except ToolError:
        # A change that repairs broken settings must not be stopped by them.
        base_settings = {}
    with tempfile.TemporaryDirectory() as scratch:
        scratch = Path(scratch).resolve()
        head_tree = Tree(repo, head, scratch / "head", head_settings)
        base_tree = Tree(repo, base, scratch / "base", base_settings)
        script = head_settings.get("extra_script")
        if script:
            if script not in head_tree.files:
                raise ToolError(f"extra_script {script} is not a file in this repository")
            script = head_tree.root / script
        sides = (("head", head_tree), ("base", base_tree))
        found = {side: [p for rule in RULES.values() for p in rule(tree)] for side, tree in sides}
        # Only after both, so the repository's script cannot change what the built-in rules read.
        for side, tree in sides:
            found[side] += extra(tree, script)
        # NUL-separated, because Git quotes unusual paths in its line format.
        fields = iter(run(["git", "diff", "--name-status", "-z", "-M", base, head], repo).split("\0"))
        renames = {}
        for status in fields:
            if status.startswith(("R", "C")):
                old, new = next(fields), next(fields)
                if status.startswith("R"):
                    renames[old] = new
            elif status:
                next(fields)

    def moved(place):
        path, separator, name = place.partition(":")
        return renames.get(path, path) + separator + name

    before = collections.Counter((p.rule, moved(p.place)) for p in found["base"])
    excuses = {(e["rule"], e["place"]): e["reason"] for e in head_settings.get("excuses", [])}
    result = {"new": [], "excused": [], "old": []}
    for place in found["head"]:
        key = (place.rule, place.place)
        old = before[key] > 0
        before[key] -= 1
        if key in excuses:
            result["excused"].append((place, excuses[key]))
        else:
            result["old" if old else "new"].append(place)

    def stale(settings, places):
        here = {(p.rule, p.place) for p in places}
        return [(e["rule"], e["place"]) for e in settings.get("excuses", []) if (e["rule"], e["place"]) not in here]

    already = {(rule, moved(place)) for rule, place in stale(base_settings, found["base"])}
    for rule, place in stale(head_settings, found["head"]):
        entry = Place("unused-excuse", SETTINGS, f"The excuse for {rule} at {place} matches nothing; remove it")
        result["old" if (rule, place) in already else "new"].append(entry)
    return result


def summary(result):
    def cell(text):
        return str(text).replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ").replace("<", "&lt;")

    lines = ["## Shared rules", ""]
    lines.append(f"{len(result['new'])} new, {len(result['excused'])} excused, {len(result['old'])} old. "
                 "Only new places fail this check.")
    if result["new"]:
        lines += ["", "### New places", "", "| Rule | Place | Why |", "| --- | --- | --- |"]
        lines += [f"| {p.rule} | {cell(p.place)} | {cell(p.message)} |" for p in result["new"]]
        lines += ["", f"Fix each one, or excuse it in `{SETTINGS}` with a written reason:", "", "```yaml", "excuses:"]
        for p in result["new"]:
            if p.rule != "unused-excuse":
                lines += [f"  - rule: {p.rule}", f"    place: {json.dumps(p.place)}", "    reason: "]
        lines += ["```"]
    if result["excused"]:
        lines += ["", "### Excused places", "", "| Rule | Place | Reason given |", "| --- | --- | --- |"]
        lines += [f"| {p.rule} | {cell(p.place)} | {cell(reason)} |" for p, reason in result["excused"]]
    if result["old"]:
        counts = collections.Counter(p.rule for p in result["old"])
        lines += ["", "<details><summary>Old places, which never stop a merge</summary>", ""]
        lines += [f"{rule}: {count}" for rule, count in sorted(counts.items())]
        lines += ["", "| Rule | Place |", "| --- | --- |"]
        lines += [f"| {p.rule} | {cell(p.place)} |" for p in result["old"][:500]]
        lines += ["", "</details>"]
    return "\n".join(lines) + "\n"


def annotation(kind, place, message):
    def escape(text, property=False):
        text = str(text).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        return text.replace(":", "%3A").replace(",", "%2C") if property else text

    where = f"file={escape(place.path, True)}" + (f",line={place.line}" if place.line else "")
    return f"::{kind} {where},title={escape(place.rule, True)}::{escape(message)}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    parser.add_argument("--base", default="HEAD^1")
    parser.add_argument("--head", default="HEAD")
    options = parser.parse_args()
    # The checked repository's own warnings are not this check's business.
    warnings.simplefilter("ignore", SyntaxWarning)
    try:
        result = evaluate(options.repo, options.base, options.head)
    except ToolError as error:
        print(f"::error title=shared rules::{' '.join(str(error).split())}")
        return 2
    for place in result["new"]:
        print(annotation("error", place, f"{place.place}: {place.message}"))
    for place, reason in result["excused"]:
        print(annotation("notice", place, f"Excused {place.place}: {reason}"))
    text = summary(result)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as file:
            file.write(text[:900_000])
    return 1 if result["new"] else 0


if __name__ == "__main__":
    sys.exit(main())
