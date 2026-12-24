"""linker.py — Turn non-Python imports and type references into repo file paths.

exports: _JS | _JVM | LINKED_EXTENSIONS | _MAX_BYTES | reset_index() | link_deps(path, repo_root, raw_deps) | _NOISE_C | _NOISE_GO | _NOISE_PHP | _NOISE_RUST | _NOISE_RUBY | _STRING_OR_COMMENT | _TYPE_TOKEN | _CALL_TOKEN | _SOURCE_SET
used_by: codedna_tool/audit.py → reset_index
         codedna_tool/cli.py → link_deps, reset_index
         codedna_tool/context.py → reset_index
related: codedna_tool/languages/base.py — adapters extract raw import strings; this module resolves them
rules:   Precision over recall: a wrong used_by edge misleads an agent, a missing one is only silence.
Link a name only when the file that DECLARES it is found in this repository.
Never execute, compile or call a toolchain (go, cargo, composer, tsc): plain text reads only.
link_deps must never raise; on any problem it returns raw_deps unchanged.
The index is cached per process. Every command that builds a graph MUST call reset_index()
first, otherwise a second run in the same process sees deleted or renamed files.
↳ tests/test_linker.py::test_reset_index_sees_new_files
Same-package references need no import in Go, Java, Kotlin, C#, PHP and Swift: matching
import statements alone would leave most of their graph empty.
agent:   claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_langs | resolve imports for Go, Java, Kotlin, C#, PHP, Rust, Swift, Ruby and JS/TS aliases, workspaces and require()
message: "name matching is textual: a local variable named like a sibling top-level function called as f() can create a false edge"
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Callable, Iterable, Optional

_JS = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".vue", ".svelte"}
_JVM = {".java", ".kt", ".kts"}
LINKED_EXTENSIONS = frozenset(_JS | _JVM | {".go", ".php", ".cs", ".rs", ".rb", ".swift"})
_MAX_BYTES = 2_000_000

_INDEXES: dict[str, "_Index"] = {}


def reset_index() -> None:
    """Forget every cached repository index.

    Rules:   Call once at the start of each graph-building command, never inside its file loop.
    """
    _INDEXES.clear()


def link_deps(path: Path, repo_root: Path, raw_deps: list[str]) -> list[str]:
    """Return raw_deps with every resolvable import replaced by repo-relative file paths.

    Rules:   Unresolved entries (external packages) are kept as they are; the file itself is
             never its own dependency. Must not raise.
    """
    extension = path.suffix.lower()
    if extension not in LINKED_EXTENSIONS or path.name.lower().endswith(".blade.php"):
        return raw_deps
    try:
        key = str(repo_root)
        if key not in _INDEXES:
            _INDEXES[key] = _Index(repo_root)
        index = _INDEXES[key]
        rel = path.relative_to(repo_root).as_posix()
        found = index.resolver(extension)(rel, _read(path))
    except (OSError, ValueError, RecursionError):
        return raw_deps
    return list(dict.fromkeys([*raw_deps, *sorted(dep for dep in found if dep != rel)]))


# ── Text helpers ─────────────────────────────────────────────────────────────

_NOISE_C = re.compile(
    r'"""[\s\S]*?"""|@"(?:[^"]|"")*"|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|//[^\n]*|/\*[\s\S]*?\*/')
_NOISE_GO = re.compile(r'`[^`]*`|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|//[^\n]*|/\*[\s\S]*?\*/')
_NOISE_PHP = re.compile(
    r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//[^\n]*|#(?!\[)[^\n]*|/\*[\s\S]*?\*/')
# Rules: Rust lifetimes ('a) look like open char literals — only match complete ones.
_NOISE_RUST = re.compile(
    r'r(#*)"[\s\S]*?"\1|"(?:\\.|[^"\\])*"|\'(?:\\[^\n]{1,8}|[^\'\\\n])\'|//[^\n]*|/\*[\s\S]*?\*/')
_NOISE_RUBY = re.compile(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|(?:^|(?<=\s))#[^\n]*', re.MULTILINE)
_STRING_OR_COMMENT = re.compile(
    r'("(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|`(?:\\.|[^`\\])*`)|//[^\n]*|/\*[\s\S]*?\*/')


def _read(path: Path) -> str:
    if path.stat().st_size > _MAX_BYTES:
        return ""
    return path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").lstrip("\ufeff")


def _blank(pattern: re.Pattern, source: str) -> str:
    """Remove strings and comments, keeping line starts so ^ anchors stay valid."""
    return pattern.sub(lambda m: " " + "\n" * m.group(0).count("\n"), source)


def _drop_comments(source: str) -> str:
    """Remove // and /* */ comments but keep string literals (`"@/*"` is not a comment)."""
    return _STRING_OR_COMMENT.sub(lambda m: m.group(1) or " ", source)


_TYPE_TOKEN = re.compile(r"(?<![\w.$@])@?([A-Z]\w*)")
_CALL_TOKEN = re.compile(r"(?<![\w.$>:\\])(?<!fun )(?<!func )(?<!function )([a-z_]\w*)\s*(?:<[^<>()]*>\s*)?\(")


_SOURCE_SET = re.compile(r"(?:^|/)src/(\w+?)(Main|Test)/")


def _reachable(rel: str, files: list[str]) -> list[str]:
    """Drop declarations that rel cannot see.

    Rules:   Production code never depends on test code. In Kotlin Multiplatform the same name is
             declared once per platform: keep the common declaration and the caller's own platform.
    """
    from codedna_tool.scan import is_test_path

    if not is_test_path(rel):
        files = [file for file in files if not is_test_path(file)]
    if len(files) > 1:
        sets = {file: match.group(1) for file in files if (match := _SOURCE_SET.search(file))}
        if "common" in sets.values():
            mine = _SOURCE_SET.search(rel)
            keep = {"common", mine.group(1) if mine else ""}
            files = [file for file in files if sets.get(file, "common") in keep]
    return files


class _Names:
    """Declared top-level names: {namespace: {name: [files]}}."""

    def __init__(self) -> None:
        self.spaces: dict[str, dict[str, list[str]]] = {}
        self.own: dict[str, set[str]] = {}

    def add(self, space: str, name: str, rel: str) -> None:
        files = self.spaces.setdefault(space, {}).setdefault(name, [])
        if rel not in files:
            files.append(rel)
        self.own.setdefault(rel, set()).add(name)

    def files(self, space: str, name: str) -> list[str]:
        return self.spaces.get(space, {}).get(name, [])

    def qualified(self, dotted: str) -> list[str]:
        """Resolve a.b.Type, a.b.Type.Nested or a.b.function to the declaring files."""
        parts = dotted.split(".")
        # Rules: longest namespace first — `a.b.C` is a package before it is a class.
        for cut in range(len(parts) - 1, 0, -1):
            files = self.files(".".join(parts[:cut]), parts[cut])
            if files:
                return files
        return []


class _Index:
    """Lazy per-repository lookup tables, one per language family."""

    def __init__(self, root: Path) -> None:
        from codedna_tool.cli import _DEFAULT_SKIP_DIRS

        self.root = root
        self.by_ext: dict[str, list[str]] = {}
        self.all: set[str] = set()
        self.manifests: dict[str, list[str]] = {}
        self._cache: dict[str, object] = {}
        for folder, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in _DEFAULT_SKIP_DIRS and not d.startswith("."))
            base = Path(folder).relative_to(root).as_posix()
            for name in sorted(files):
                rel = name if base == "." else f"{base}/{name}"
                self.all.add(rel)
                self.by_ext.setdefault(os.path.splitext(name)[1].lower(), []).append(rel)
                if name in {"go.mod", "Cargo.toml", "package.json"} or re.match(
                        r"(?:ts|js)config[\w.-]*\.json$", name):
                    self.manifests.setdefault("tsconfig" if "config" in name else name, []).append(rel)

    def resolver(self, extension: str) -> Callable[[str, str], set[str]]:
        if extension in _JS:
            return self._js
        if extension in _JVM:
            return self._jvm
        return {".go": self._go, ".php": self._php, ".cs": self._csharp, ".rs": self._rust,
                ".rb": self._ruby, ".swift": self._swift}[extension]

    def _cached(self, key: str, build: Callable[[], object]):
        if key not in self._cache:
            self._cache[key] = build()
        return self._cache[key]

    def _sources(self, *extensions: str) -> Iterable[tuple[str, str]]:
        for extension in extensions:
            for rel in self.by_ext.get(extension, []):
                try:
                    yield rel, _read(self.root / rel)
                except OSError:
                    continue

    # ── Java and Kotlin ──────────────────────────────────────────────────────

    _JVM_PACKAGE = re.compile(r"^\s*package\s+([\w.]+)", re.MULTILINE)
    _JVM_TYPE = re.compile(
        r"^(?:(?:public|private|protected|internal|abstract|final|sealed|non-sealed|static|strictfp|open|data|"
        r"inner|value|inline|expect|actual|annotation|enum|fun|@\w+(?:\([^)\n]*\))?)\s+)*"
        r"(?:class|interface|enum|record|@interface|object|typealias)\s+(\w+)", re.MULTILINE)
    _KT_MEMBER = re.compile(
        r"^(?:(?:public|internal|inline|infix|operator|tailrec|suspend|expect|actual|const|lateinit|external|"
        r"@\w+(?:\([^)\n]*\))?)\s+)*(?:fun|val|var)\s+(?:<[^>\n]*>\s*)?(?:[\w.<>?*, ]+\.)?(\w+)", re.MULTILINE)
    _JVM_IMPORT = re.compile(r"^\s*import\s+(?:static\s+)?([\w.]+?)(\.\*)?\s*(?:as\s+\w+\s*)?;?\s*$", re.MULTILINE)

    def _jvm_names(self) -> _Names:
        names = _Names()
        for rel, source in self._sources(".java", ".kt"):
            text = _blank(_NOISE_C, source)
            match = self._JVM_PACKAGE.search(text)
            space = match.group(1) if match else ""
            for found in self._JVM_TYPE.finditer(text):
                names.add(space, found.group(1), rel)
            if rel.endswith(".kt"):
                for found in self._KT_MEMBER.finditer(text):
                    names.add(space, found.group(1), rel)
        return names

    def _jvm(self, rel: str, source: str) -> set[str]:
        names: _Names = self._cached("jvm", self._jvm_names)
        text = _blank(_NOISE_C, source)
        match = self._JVM_PACKAGE.search(text)
        spaces = [match.group(1) if match else ""]
        found: set[str] = set()
        imported: set[str] = set()
        for item in self._JVM_IMPORT.finditer(text):
            if item.group(2):
                if item.group(1) in names.spaces:
                    spaces.append(item.group(1))
                else:
                    found.update(_reachable(rel, names.qualified(item.group(1))))
            else:
                found.update(_reachable(rel, names.qualified(item.group(1))))
                imported.add(item.group(1).rsplit(".", 1)[-1])
        body = self._JVM_IMPORT.sub("", text)
        found |= self._visible(names, rel, body, spaces, imported, calls=rel.endswith((".kt", ".kts")))
        return found

    @staticmethod
    def _visible(names: _Names, rel: str, body: str, spaces: list[str], imported: set[str],
                 calls: bool = False) -> set[str]:
        """Link names used in body and declared in a visible namespace, nearest namespace first."""
        used = set(_TYPE_TOKEN.findall(body))
        if calls:
            used |= set(_CALL_TOKEN.findall(body))
        found: set[str] = set()
        # Rules: a type declared here (nested ones included) or imported explicitly shadows the
        # namespace lookup.
        nested = set(re.findall(r"\b(?:class|struct|interface|enum|record|protocol|object|typealias|actor)\s+(\w+)", body))
        for name in used - imported - nested - names.own.get(rel, set()):
            for space in spaces:
                files = _reachable(rel, names.files(space, name))
                if files:
                    found.update(files)
                    break
        return found

    # ── C# ───────────────────────────────────────────────────────────────────

    _CS_NAMESPACE = re.compile(r"^\s*namespace\s+([\w.]+)", re.MULTILINE)
    _CS_TYPE = re.compile(
        r"^([ \t]*)(?:\[[^\]\n]*\]\s*)*(?:(?:public|internal|private|protected|static|abstract|sealed|partial|"
        r"readonly|ref|unsafe|new|file)\s+)*(?:class|struct|interface|enum|record(?:\s+(?:class|struct))?|"
        r"delegate\s+[\w.<>\[\]?, ]+?)\s+([A-Za-z_]\w*)", re.MULTILINE)
    _CS_USING = re.compile(r"^\s*(global\s+)?using\s+(static\s+)?(?:(\w+)\s*=\s*)?([\w.]+)\s*;", re.MULTILINE)

    def _csharp_names(self) -> tuple[_Names, list[str]]:
        names = _Names()
        list_str_global: list[str] = []
        for rel, source in self._sources(".cs"):
            text = _blank(_NOISE_C, source)
            spaces = self._CS_NAMESPACE.findall(text) or [""]
            types = [(len(m.group(1).expandtabs(4)), m.group(2)) for m in self._CS_TYPE.finditer(text)]
            # Rules: only the outermost types are visible by bare name — nested ones sit deeper.
            int_outer = min((indent for indent, _name in types), default=0)
            for indent, name in types:
                if indent == int_outer:
                    for space in dict.fromkeys(spaces):
                        names.add(space, name, rel)
            for item in self._CS_USING.finditer(text):
                if item.group(1) and not item.group(2) and not item.group(3):
                    list_str_global.append(item.group(4))
        return names, list(dict.fromkeys(list_str_global))

    def _csharp(self, rel: str, source: str) -> set[str]:
        names, list_str_global = self._cached("csharp", self._csharp_names)
        text = _blank(_NOISE_C, source)
        spaces: list[str] = []
        for space in self._CS_NAMESPACE.findall(text) or [""]:
            parts = space.split(".")
            spaces += [".".join(parts[:size]) for size in range(len(parts), 0, -1)]
        found: set[str] = set()
        imported: set[str] = set()
        for item in self._CS_USING.finditer(text):
            if item.group(2) or item.group(3):
                found.update(names.qualified(item.group(4)))
                if item.group(3):
                    imported.add(item.group(3))
            else:
                spaces.append(item.group(4))
        spaces += [*list_str_global, ""]
        body = self._CS_NAMESPACE.sub("", self._CS_USING.sub("", text))
        # [JsonProperty] names the class JsonPropertyAttribute.
        body += " " + " ".join(f"{name}Attribute" for name in re.findall(r"[\[,]\s*([A-Z]\w*)\s*[(\],]", body))
        return found | self._visible(names, rel, body, list(dict.fromkeys(spaces)), imported)

    # ── PHP ──────────────────────────────────────────────────────────────────

    _PHP_NAMESPACE = re.compile(r"^\s*(?:<\?php\s+)?namespace\s+([\w\\]+)\s*[;{]", re.MULTILINE)
    _PHP_TYPE = re.compile(
        r"^\s*(?:(?:abstract|final|readonly)\s+)*(?:class|interface|trait|enum)\s+([A-Za-z_]\w*)", re.MULTILINE)
    _PHP_FUNCTION = re.compile(r"^\s*function\s+&?([A-Za-z_]\w*)\s*\(", re.MULTILINE)
    _PHP_USE = re.compile(r"^use\s+(?:function\s+|const\s+)?([\w\\\s,{}]+);", re.MULTILINE)
    _PHP_PATH = re.compile(r"(?<![\w\\$>])(\\?[A-Za-z_]\w*(?:\\\w+)+|\\[A-Z]\w*)")
    _PHP_BARE = re.compile(r"(?<![\w\\$>])(?<!::)([A-Z]\w*)(?![\w\\])")

    def _php_names(self) -> _Names:
        names = _Names()
        for rel, source in self._sources(".php"):
            if rel.endswith(".blade.php"):
                continue
            text = _blank(_NOISE_PHP, source)
            match = self._PHP_NAMESPACE.search(text)
            space = match.group(1).replace("\\", ".") if match else ""
            types = self._PHP_TYPE.findall(text)
            for name in types:
                names.add(space, name, rel)
            # Rules: old classes declare methods as bare `function x()` — only trust files without types.
            if not types:
                for name in self._PHP_FUNCTION.findall(text):
                    names.add(space, name, rel)
        return names

    def _php(self, rel: str, source: str) -> set[str]:
        names: _Names = self._cached("php", self._php_names)
        text = _blank(_NOISE_PHP, source)
        match = self._PHP_NAMESPACE.search(text)
        space = match.group(1).replace("\\", ".") if match else ""
        found: set[str] = set()
        aliases: dict[str, str] = {}

        def lookup(dotted: str) -> list[str]:
            return names.files(*dotted.rsplit(".", 1)) if "." in dotted else names.files("", dotted)

        for clause in self._PHP_USE.findall(text):
            group = re.match(r"([\w\\]*)\\?\{([^}]*)\}", clause.strip())
            prefix = group.group(1).rstrip("\\") + "\\" if group else ""
            for item in (group.group(2) if group else clause).split(","):
                parts = re.split(r"\s+as\s+", item.strip())
                if not parts[0]:
                    continue
                dotted = (prefix + parts[0]).strip("\\").replace("\\", ".")
                aliases[parts[-1].rsplit("\\", 1)[-1]] = dotted
                found.update(lookup(dotted))
        body = self._PHP_NAMESPACE.sub("", self._PHP_USE.sub("", text))
        for reference in set(self._PHP_PATH.findall(body)):
            head, _, tail = reference.replace("\\", ".").partition(".")
            if not head:
                found.update(lookup(tail))
            else:
                base = aliases.get(head) or (f"{space}.{head}" if space else head)
                found.update(lookup(f"{base}.{tail}"))
        own = names.own.get(rel, set())
        for name in set(self._PHP_BARE.findall(body)) - set(aliases) - own:
            found.update(names.files(space, name))
        for name in set(_CALL_TOKEN.findall(body)) - set(aliases) - own:
            # Rules: PHP falls back to the global namespace for functions, never for classes.
            found.update(names.files(space, name) or names.files("", name))
        return found

    # ── Swift ────────────────────────────────────────────────────────────────

    _SWIFT_TYPE = re.compile(
        r"^(?:(?:public|open|internal|private|fileprivate|final|indirect|package|@\w+(?:\([^)\n]*\))?)\s+)*"
        r"(?:class|struct|enum|protocol|actor|typealias)\s+([A-Z]\w*)", re.MULTILINE)

    @staticmethod
    def _swift_module(rel: str) -> str:
        parts = rel.split("/")
        if "Sources" in parts[:-2]:
            return parts[parts.index("Sources") + 1]
        return ""

    def _swift_names(self) -> _Names:
        names = _Names()
        for rel, source in self._sources(".swift"):
            for name in self._SWIFT_TYPE.findall(_blank(_NOISE_C, source)):
                names.add(self._swift_module(rel), name, rel)
        return names

    def _swift(self, rel: str, source: str) -> set[str]:
        names: _Names = self._cached("swift", self._swift_names)
        text = _blank(_NOISE_C, source)
        imports = re.findall(r"^[ \t]*(?:@\w+[ \t]+)*import[ \t]+(?:\w+[ \t]+)?(\w+)", text, re.MULTILINE)
        return self._visible(names, rel, text, [self._swift_module(rel), *imports], set())

    # ── Go ───────────────────────────────────────────────────────────────────

    _GO_DECL = re.compile(r"^(?:func|type|var|const)\s+([A-Za-z_]\w*)", re.MULTILINE)
    _GO_GROUP = re.compile(r"^(?:type|var|const)\s*\(\n([\s\S]*?)^\)", re.MULTILINE)
    _GO_GROUP_NAME = re.compile(r"^(?:\t| {4})([A-Za-z_]\w*(?:\s*,\s*\w+)*)", re.MULTILINE)
    _GO_IMPORTS = re.compile(r"^import\s+(?:\(([\s\S]*?)^\)|([^\n]+))", re.MULTILINE)
    _GO_SPEC = re.compile(r'(?:^|\s)(?:([\w.]+)\s+)?"([^"]+)"')
    _GO_QUALIFIED = re.compile(r"(?<![\w.])([A-Za-z_]\w*)\.([A-Z]\w*)")
    # `Name Type` at line start is a struct field; `func (r T) Name(` is a method: neither uses Name.
    _GO_FIELD = re.compile(r"^[ \t]+[A-Za-z_]\w*(?:[ \t]*,[ \t]*\w+)*[ \t]+(?=[\w*\[(<])", re.MULTILINE)
    _GO_METHOD = re.compile(r"^(func\s*\([^)]*\))\s*\w+", re.MULTILINE)
    _GO_LOCAL = re.compile(
        r"((?:\b[a-z_]\w*\s*,\s*)*\b[a-z_]\w*)\s*:=|\b(?:var|const)\s+([a-z_]\w*)|"
        r"[(,]\s*((?:[a-z_]\w*\s*,\s*)*[a-z_]\w*)\s+(?:\.\.\.)?[\w*\[(]|^[ \t]+([a-z_]\w*)[ \t]+[\w*\[(]", re.MULTILINE)
    _GO_TOKEN = re.compile(r"(?<![\w.])([A-Za-z_]\w*)(?!\w)(?!\s*:[^=])")

    def _go_modules(self) -> list[tuple[str, str]]:
        modules = []
        for rel in self.manifests.get("go.mod", []):
            match = re.search(r"^module\s+\"?([^\s\"]+)", _read(self.root / rel), re.MULTILINE)
            if match:
                modules.append((match.group(1), os.path.dirname(rel)))
        return sorted(modules, key=lambda item: -len(item[0]))

    def _go_package(self, folder: str) -> tuple[str, dict[str, list[str]]]:
        """Return (package name, {top-level name: files}) of one directory, tests excluded."""
        def build():
            package = ""
            names: dict[str, list[str]] = {}
            for rel in self._cached("go-dirs", self._go_dirs).get(folder, []):
                if rel.endswith("_test.go"):
                    continue
                text = _blank(_NOISE_GO, _read(self.root / rel))
                match = re.search(r"^package\s+(\w+)", text, re.MULTILINE)
                package = package or (match.group(1) if match else "")
                declared = set(self._GO_DECL.findall(text))
                for block in self._GO_GROUP.findall(text):
                    for line in self._GO_GROUP_NAME.findall(block):
                        declared.update(re.split(r"\s*,\s*", line))
                for name in declared - {"_", "init", "main"}:
                    names.setdefault(name, []).append(rel)
            return package, names
        return self._cached(f"go:{folder}", build)

    def _go_dirs(self) -> dict[str, list[str]]:
        folders: dict[str, list[str]] = {}
        for rel in self.by_ext.get(".go", []):
            folders.setdefault(os.path.dirname(rel), []).append(rel)
        return folders

    def _go_folder(self, target: str) -> Optional[str]:
        for module, base in self._cached("go-modules", self._go_modules):
            if target == module or target.startswith(module + "/"):
                folder = "/".join(part for part in (base, target[len(module):].strip("/")) if part)
                if folder in self._cached("go-dirs", self._go_dirs):
                    return folder
        return None

    def _go(self, rel: str, source: str) -> set[str]:
        found: set[str] = set()
        packages: dict[str, dict[str, list[str]]] = {}
        for block, single in self._GO_IMPORTS.findall(source):
            for alias, target in self._GO_SPEC.findall(re.sub(r"//[^\n]*", "", block or single)):
                folder = self._go_folder(target)
                if folder is None or alias in {"_", "."}:
                    continue
                package, names = self._go_package(folder)
                packages[alias or package] = names
        text = _blank(_NOISE_GO, self._GO_IMPORTS.sub("", source))
        for package, name in set(self._GO_QUALIFIED.findall(text)):
            found.update(packages.get(package, {}).get(name, []))
        match = re.search(r"^package\s+(\w+)", text, re.MULTILINE)
        own_package, own_names = self._go_package(os.path.dirname(rel))
        # Rules: `package foo_test` is another package — it reaches foo only through its import.
        if match and match.group(1) == own_package:
            local: set[str] = set()
            for groups in self._GO_LOCAL.findall(text):
                for group in groups:
                    local.update(re.split(r"\s*,\s*", group))
            body = self._GO_FIELD.sub(" ", self._GO_METHOD.sub(r"\1", text))
            for name in set(self._GO_TOKEN.findall(body)):
                files = own_names.get(name, [])
                # Rules: a lowercase name bound anywhere in this file (variable, parameter, field)
                # shadows the package-level one — silence beats a false edge.
                if rel not in files and name not in local:
                    found.update(files)
        return found

    # ── Rust ─────────────────────────────────────────────────────────────────

    _RUST_USE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?use\s+([^;]+);", re.MULTILINE)
    _RUST_INLINE = re.compile(r"(?<![\w:])((?:crate|self|super)(?:::\w+)+)")

    def _rust_crates(self) -> tuple[list[tuple[str, str]], dict[str, str]]:
        """Return ([(crate root dir, root file)] longest first, {crate name: library root file})."""
        roots: list[tuple[str, str]] = []
        libraries: dict[str, str] = {}
        for rel in self.manifests.get("Cargo.toml", []):
            base = os.path.dirname(rel)
            text = _read(self.root / rel)
            package = re.search(r"^\[package\]([\s\S]*?)(?=^\[|\Z)", text, re.MULTILINE)
            name = re.search(r"^name\s*=\s*\"([^\"]+)\"", package.group(1), re.MULTILINE) if package else None
            files = [os.path.normpath(os.path.join(base, item))
                     for item in re.findall(r"^path\s*=\s*\"([^\"]+\.rs)\"", text, re.MULTILINE)]
            files += [os.path.join(base, "src", "lib.rs"), os.path.join(base, "src", "main.rs")]
            for file in dict.fromkeys(files):
                if file in self.all:
                    roots.append((os.path.dirname(file), file))
            library = re.search(r"^\[lib\]([\s\S]*?)(?=^\[|\Z)", text, re.MULTILINE)
            custom = re.search(r"^path\s*=\s*\"([^\"]+)\"", library.group(1), re.MULTILINE) if library else None
            target = os.path.normpath(os.path.join(base, custom.group(1) if custom else "src/lib.rs"))
            if name and target in self.all:
                libraries[name.group(1).replace("-", "_")] = target
        return sorted(roots, key=lambda item: -len(item[0])), libraries

    @staticmethod
    def _rust_paths(tree: str) -> list[str]:
        """Expand `a::{b, c::{d, e}}` into flat paths, dropping aliases."""
        tree = re.sub(r"\s+as\s+\w+", "", tree).strip()
        if "{" not in tree:
            return ["".join(tree.split())]
        head, _, rest = tree.partition("{")
        rest = rest[:rest.rfind("}")] if "}" in rest else rest
        items, depth, start = [], 0, 0
        for position, char in enumerate(rest + ","):
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
            elif char == "," and depth == 0:
                items.append(rest[start:position])
                start = position + 1
        prefix = "".join(head.split())
        return [prefix + path for item in items if item.strip() for path in _Index._rust_paths(item)]

    def _rust(self, rel: str, source: str) -> set[str]:
        roots, libraries = self._cached("rust", self._rust_crates)
        text = _blank(_NOISE_RUST, source)
        base, root_file = next(((d, f) for d, f in roots if f == rel), (None, None))
        if base is None:
            base, root_file = next(((d, f) for d, f in roots if not d or rel.startswith(d + "/")), (None, None))
        folder, name = os.path.split(rel)
        if base is None:
            base, root_file = folder, rel
        # Rules: a module's children live in its own directory — a.rs and a/mod.rs both own a/.
        children = folder if name == "mod.rs" or rel == root_file else os.path.join(folder, name[:-3])

        def walk(start: str, start_file: Optional[str], segments: list[str]) -> Optional[str]:
            here, current = start_file, start
            for segment in segments:
                step = os.path.join(current, segment)
                file = next((f for f in (step + ".rs", os.path.join(step, "mod.rs")) if f in self.all), None)
                if file is None:
                    break
                here, current = file, step
            return here

        def module_file(directory: str) -> Optional[str]:
            if directory == base:
                return root_file
            return next((f for f in (directory + ".rs", os.path.join(directory, "mod.rs")) if f in self.all), None)

        found: set[str] = set()
        paths = [path for tree in self._RUST_USE.findall(text) for path in self._rust_paths(tree)]
        for path in {*paths, *self._RUST_INLINE.findall(self._RUST_USE.sub("", text))}:
            segments = [part for part in path.split("::") if part and part != "*"]
            if not segments:
                continue
            head, rest = segments[0], segments[1:]
            if head == "crate":
                target = walk(base, root_file, rest)
            elif head in {"self", "super"}:
                directory = children
                while head == "super" or (rest and rest[0] == "super"):
                    directory = os.path.dirname(directory)
                    head, rest = ("", rest) if head == "super" else ("", rest[1:])
                target = walk(directory, module_file(directory), rest)
            elif head in libraries:
                target = walk(os.path.dirname(libraries[head]), libraries[head], rest)
            else:
                # `use foo::Bar` where foo is a child module; otherwise an external crate.
                target = walk(children, None, segments)
            if target:
                found.add(target)
        return found

    # ── JavaScript and TypeScript ────────────────────────────────────────────

    _JS_IMPORT = re.compile(
        r"(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire(?:\.resolve)?\s*\(\s*)(['\"`])([^'\"`\n$]+)\1")
    _JS_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".vue", ".svelte", ".d.ts",
                    "/index.ts", "/index.tsx", "/index.js", "/index.jsx", "/index.mjs")

    def _js_file(self, base: str) -> Optional[str]:
        base = os.path.normpath(base)
        if base.startswith(".."):
            return None
        if base in self.all and os.path.splitext(base)[1] in _JS:
            return base
        # NodeNext writes the emitted name (./foo.js) for foo.ts.
        stem = re.sub(r"\.(?:js|jsx|mjs)$", "", base)
        for candidate in dict.fromkeys((base, stem)):
            for suffix in self._JS_SUFFIXES:
                if candidate + suffix in self.all:
                    return candidate + suffix
            if candidate == "." and "index.js" in self.all:
                return "index.js"
        return None

    def _json(self, rel: str) -> dict:
        try:
            text = re.sub(r",(\s*[}\]])", r"\1", _drop_comments(_read(self.root / rel)))
            data = json.loads(text)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _js_config(self) -> tuple[list[tuple[str, str, list[str], bool]], dict[str, tuple[str, dict]]]:
        """Return tsconfig path aliases as (scope dir, pattern, targets, is_base_url) and workspace packages."""
        aliases = []
        for rel in self.manifests.get("tsconfig", []):
            scope = os.path.dirname(rel)
            options = self._json(rel).get("compilerOptions")
            if not isinstance(options, dict):
                continue
            base_url = options.get("baseUrl")
            base = os.path.join(scope, base_url) if isinstance(base_url, str) else scope
            paths = options.get("paths")
            for pattern, targets in (paths.items() if isinstance(paths, dict) else ()):
                if isinstance(targets, list):
                    aliases.append((scope, pattern, [os.path.join(base, t) for t in targets if isinstance(t, str)], False))
            if isinstance(base_url, str):
                aliases.append((scope, "*", [os.path.join(base, "*")], True))
        # Rules: nearest config wins, then explicit paths before baseUrl, then the longest pattern.
        aliases.sort(key=lambda item: (-len(item[0]), item[3], -len(item[1])))
        packages = {}
        for rel in self.manifests.get("package.json", []):
            data = self._json(rel)
            if isinstance(data.get("name"), str) and data["name"]:
                packages[data["name"]] = (os.path.dirname(rel), data)
        return aliases, packages

    def _js(self, rel: str, source: str) -> set[str]:
        aliases, packages = self._cached("js", self._js_config)
        folder = os.path.dirname(rel)
        found: set[str] = set()
        for _quote, target in self._JS_IMPORT.findall(_drop_comments(source)):
            if target.startswith("."):
                file = self._js_file(os.path.join(folder, target))
            else:
                file = self._js_alias(folder, target, aliases) or self._js_package(target, packages)
            if file:
                found.add(file)
        return found

    def _js_alias(self, folder: str, target: str, aliases) -> Optional[str]:
        for scope, pattern, targets, _is_base in aliases:
            if scope and folder != scope and not folder.startswith(scope + "/"):
                continue
            prefix, star, suffix = pattern.partition("*")
            if star:
                if not (target.startswith(prefix) and target.endswith(suffix)):
                    continue
                middle = target[len(prefix):len(target) - len(suffix)]
            elif target != pattern:
                continue
            else:
                middle = ""
            for item in targets:
                file = self._js_file(item.replace("*", middle))
                if file:
                    return file
        return None

    def _js_package(self, target: str, packages: dict[str, tuple[str, dict]]) -> Optional[str]:
        parts = target.split("/")
        size = 2 if target.startswith("@") else 1
        entry = packages.get("/".join(parts[:size]))
        if entry is None:
            return None
        base, data = entry
        rest = "/".join(parts[size:])
        if rest:
            candidates = [rest, f"src/{rest}"]
        else:
            candidates = [data.get("source"), "src/index", "index", data.get("main"), data.get("module")]
        for candidate in candidates:
            file = self._js_file(os.path.join(base, candidate)) if isinstance(candidate, str) else None
            if file:
                return file
        return None

    # ── Ruby ─────────────────────────────────────────────────────────────────

    _RUBY_REQUIRE = re.compile(r"^\s*(?:require|autoload\s+:\w+,|load)\s*\(?\s*['\"]([^'\"]+)['\"]", re.MULTILINE)
    _RUBY_CONSTANT = re.compile(r"(?<![\w:.@$])(?:::)?([A-Z]\w*(?:::[A-Z]\w*)*)")

    def _ruby_roots(self) -> tuple[list[str], dict[str, list[str]]]:
        """Return (lib load paths, {squashed constant: files} for Rails autoload directories)."""
        libraries: set[str] = set()
        constants: dict[str, list[str]] = {}
        rails = [os.path.dirname(os.path.dirname(rel)) for rel in self.by_ext.get(".rb", [])
                 if rel == "config/application.rb" or rel.endswith("/config/application.rb")]
        for rel in self.by_ext.get(".rb", []):
            parts = rel.split("/")
            for position, part in enumerate(parts[:-1]):
                if part == "lib":
                    libraries.add("/".join(parts[:position + 1]))
            for app in rails:
                inner = rel[len(app) + 1:] if app and rel.startswith(app + "/") else (rel if not app else "")
                pieces = inner.split("/")
                if len(pieces) < 3 or pieces[0] != "app":
                    continue
                pieces = pieces[2:] if pieces[2] != "concerns" else pieces[3:]
                key = "::".join(pieces)[:-3].replace("_", "").lower()
                constants.setdefault(key, []).append(rel)
        return sorted(libraries), constants

    def _ruby(self, rel: str, source: str) -> set[str]:
        libraries, constants = self._cached("ruby", self._ruby_roots)
        found: set[str] = set()
        for target in self._RUBY_REQUIRE.findall(source):
            name = target if target.endswith(".rb") else target + ".rb"
            found.update(f"{base}/{name}" for base in libraries if f"{base}/{name}" in self.all)
        if constants:
            own = next((key.split("::") for key, files in constants.items() if rel in files), [])
            for constant in set(self._RUBY_CONSTANT.findall(_blank(_NOISE_RUBY, source))):
                parts = constant.lower().replace("_", "").split("::")
                # Rules: Ruby looks a constant up from the innermost module outwards; a trailing
                # segment may be a constant inside the class file, so shorten until a file matches.
                files: list[str] = []
                for depth in range(len(own), -1, -1):
                    for size in range(len(parts), 0, -1):
                        files = constants.get("::".join([*own[:depth], *parts[:size]]), [])
                        if files:
                            break
                    if files:
                        break
                found.update(files)
        return found
