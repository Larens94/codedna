"""linker.py — Turn non-Python imports and type references into repo file paths.

exports: _JS | _JVM | LINKED_EXTENSIONS | _MAX_BYTES | reset_index() | link_deps(path, repo_root, raw_deps, focus) | _NOISE_C | _NOISE_GO | _NOISE_PHP | _NOISE_RUST | _NOISE_RUBY | _STRING_OR_COMMENT | _TYPE_TOKEN | _CALL_TOKEN | _SOURCE_SET | _WORD | _DECLARATIONS | _NAMESPACE | _PARALLEL_FILES
used_by: codedna_tool/audit.py → reset_index
         codedna_tool/cli.py → link_deps, reset_index
         codedna_tool/context.py → reset_index
         tests/test_linker.py
related: codedna_tool/languages/base.py — adapters extract raw import strings; this module resolves them
rules:   Precision over recall: a wrong used_by edge misleads an agent, a missing one is only silence.
Link a name only when the file that DECLARES it is found in this repository.
Never execute, compile or call a toolchain (go, cargo, composer, tsc): plain text reads only.
link_deps must never raise; on any problem it returns raw_deps unchanged.
The index is cached per process. Every command that builds a graph MUST call reset_index()
first, otherwise a second run in the same process sees deleted or renamed files.
↳ tests/test_linker.py::test_reset_index_sees_new_files
Rust: never drop code by accident. A string continued with a backslash at line end once blanked
the rest of the file. ↳ tests/test_linker.py::test_edges_point_to_declaring_files
Same-package references need no import in Go, Java, Kotlin, C#, PHP and Swift: matching
import statements alone would leave most of their graph empty.
agent:   claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_langs | resolve imports for Go, Java, Kotlin, C#, PHP, Rust, Swift, Ruby and JS/TS aliases, workspaces and require()
message: "name matching is textual: a local variable named like a sibling top-level function called as f() can create a false edge"
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_limits | add VB.NET, Rust re-exports, globs and macros; single-file lookup reads only declaring files, in parallel on large repositories
"""

from __future__ import annotations

import json
import multiprocessing
import os
import re
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Callable, Iterable, Optional

_JS = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".vue", ".svelte"}
_JVM = {".java", ".kt", ".kts"}
LINKED_EXTENSIONS = frozenset(_JS | _JVM | {".go", ".php", ".cs", ".vb", ".rs", ".rb", ".swift"})
_MAX_BYTES = 2_000_000

_INDEXES: dict[str, "_Index"] = {}


def reset_index() -> None:
    """Forget every cached repository index.

    Rules:   Call once at the start of each graph-building command, never inside its file loop.
    """
    _INDEXES.clear()


def link_deps(path: Path, repo_root: Path, raw_deps: list[str], focus: bool = False) -> list[str]:
    """Return raw_deps with every resolvable import replaced by repo-relative file paths.

    Rules:   Unresolved entries (external packages) are kept as they are; the file itself is
             never its own dependency. Must not raise.
             focus=True is for ONE file: it indexes only declarations of words that occur in it and
             MUST return the same links as focus=False. Never use it in a loop over files.
             ↳ tests/test_linker.py::test_focused_lookup_equals_full_index
    """
    extension = path.suffix.lower()
    if extension not in LINKED_EXTENSIONS or path.name.lower().endswith(".blade.php"):
        return raw_deps
    try:
        source = _read(path)
        rel = path.relative_to(repo_root).as_posix()
        if focus:
            index = _Index(repo_root, _words(source))
        else:
            index = _INDEXES.get(str(repo_root)) or _INDEXES.setdefault(str(repo_root), _Index(repo_root))
        found = index.resolver(extension)(rel, source)
    except (OSError, ValueError, RecursionError):
        return raw_deps
    return list(dict.fromkeys([*raw_deps, *sorted(dep for dep in found if dep != rel)]))


# ── Text helpers ─────────────────────────────────────────────────────────────

_NOISE_C = re.compile(
    r'"""[\s\S]*?"""|@"(?:[^"]|"")*"|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|//[^\n]*|/\*[\s\S]*?\*/')
_NOISE_GO = re.compile(r'`[^`]*`|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|//[^\n]*|/\*[\s\S]*?\*/')
_NOISE_PHP = re.compile(
    r'"(?:\\[\s\S]|[^"\\])*"|\'(?:\\[\s\S]|[^\'\\])*\'|//[^\n]*|#(?!\[)[^\n]*|/\*[\s\S]*?\*/')
# Rules: Rust lifetimes ('a) look like open char literals — only match complete ones.
_NOISE_RUST = re.compile(
    r'\bb?r(#*)"[\s\S]*?"\1|"(?:\\[\s\S]|[^"\\])*"|\'(?:\\[^\n]{1,8}|[^\'\\\n])\'|//[^\n]*|/\*[\s\S]*?\*/')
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


_WORD = re.compile(rb"[\w\x80-\xff]+")


def _words(source: str) -> set[bytes]:
    # [JsonProperty] in C# and VB names the class JsonPropertyAttribute.
    words = set(_WORD.findall(source.encode("utf-8")))
    return words | {word + b"Attribute" for word in words}


def _keywords(names: str, whole_line: str = "") -> list[re.Pattern]:
    """One pattern per declaration keyword.

    Rules:   Keep them separate: a pattern that starts with one literal word is several times
             faster than an alternation, and this runs on every file of the language.
    """
    flags = re.IGNORECASE if names[:1].isupper() else 0
    return [re.compile(rb"%s\s+([\w\x80-\xff]+)" % name.encode(), flags) for name in names.split()] + [
        re.compile(rb"%s\b([^\n]*)" % name.encode(), flags) for name in whole_line.split()]


# Rules: must match every declaration the indexers below recognise. Matching more is harmless.
_DECLARATIONS = {
    ".java": _keywords("class interface enum record"),
    ".kt": _keywords("class interface object typealias", "fun val var"),
    ".cs": _keywords("class struct interface enum record", "delegate"),
    ".vb": _keywords("Class Structure Interface Enum Module Sub Function"),
    ".php": _keywords("class interface trait enum", "function"),
    ".swift": _keywords("class struct enum protocol actor typealias"),
}


def _by_line(keyword: re.Pattern, declaration: re.Pattern, text: str) -> Iterable[re.Match]:
    """Yield declaration matches, tried only on lines that contain a keyword.

    Rules:   Same result as declaration.finditer(text), about ten times faster on large sources.
    """
    done = -1
    for hit in keyword.finditer(text):
        start = text.rfind("\n", 0, hit.start()) + 1
        if start > done:
            done = start
            match = declaration.match(text, start)
            if match:
                yield match


_NAMESPACE = {
    ".java": re.compile(rb"package\s+([\w.]+)"), ".kt": re.compile(rb"package\s+([\w.]+)"),
    ".cs": re.compile(rb"namespace\s+([\w.\x80-\xff]+)"), ".php": re.compile(rb"namespace\s+([\w\\]+)"),
    ".vb": re.compile(rb"namespace\s+([\w.\x80-\xff]+)", re.IGNORECASE),
}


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


_PARALLEL_FILES = 2000
_TASK: Optional[tuple["_Index", Callable[[str, str], object]]] = None


def _run_job(job: tuple[str, int, int]) -> list[tuple[str, object]]:
    index, extract = _TASK
    extension, start, stop = job
    return [(rel, extract(rel, source)) for rel, source in index._sources(extension, part=slice(start, stop))]


class _Index:
    """Lazy per-repository lookup tables, one per language family."""

    def __init__(self, root: Path, focus: Optional[set[bytes]] = None) -> None:
        from codedna_tool.cli import _DEFAULT_SKIP_DIRS

        self.root = root
        self.focus = focus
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
        return {".go": self._go, ".php": self._php, ".cs": self._csharp, ".vb": self._vbnet, ".rs": self._rust,
                ".rb": self._ruby, ".swift": self._swift}[extension]

    def _cached(self, key: str, build: Callable[[], object]):
        if key not in self._cache:
            self._cache[key] = build()
        return self._cache[key]

    def _widen_focus(self) -> None:
        """Add namespaces that apply without being written in the file: global usings, VB project settings."""
        for rel in self.by_ext.get(".cs", []):
            data = (self.root / rel).read_bytes()
            if b"global" in data:
                for space in re.findall(rb"global\s+using\s+([\w.]+)", data):
                    self.focus.update(_WORD.findall(space))
        for _folder, root, imports in self._cached("vb-projects", self._vb_projects):
            self.focus.update(_WORD.findall(" ".join([root, *imports]).encode()))

    def _sources(self, *extensions: str, part: slice = slice(None)) -> Iterable[tuple[str, str]]:
        for extension in extensions:
            for rel in self.by_ext.get(extension, [])[part]:
                try:
                    if self.focus is None or self._relevant(rel, extension):
                        yield rel, _read(self.root / rel)
                except OSError:
                    continue

    def _declared(self, extract: Callable[[str, str], object], *extensions: str) -> Iterable[tuple[str, object]]:
        """Yield (rel, extract(rel, source)) in a stable order, using several processes on large repositories.

        Rules:   extract must only read. Any problem with processes falls back to the plain loop.
        """
        total = sum(len(self.by_ext.get(extension, [])) for extension in extensions)
        workers = min(4, os.cpu_count() or 1)
        if total >= _PARALLEL_FILES and workers > 1 and "fork" in multiprocessing.get_all_start_methods():
            global _TASK
            size = max(1, total // (workers * 8))
            jobs = [(extension, start, start + size) for extension in extensions
                    for start in range(0, len(self.by_ext.get(extension, [])), size)]
            _TASK = (self, extract)
            try:
                with ProcessPoolExecutor(workers, mp_context=multiprocessing.get_context("fork")) as pool:
                    parts = list(pool.map(_run_job, jobs))
                return [item for part in parts for item in part]
            except (OSError, RuntimeError, ImportError):
                pass
            finally:
                _TASK = None
        return [(rel, extract(rel, source)) for rel, source in self._sources(*extensions)]

    def _relevant(self, rel: str, extension: str) -> bool:
        """True when the file may declare one of the words in focus."""
        data = (self.root / rel).read_bytes()
        if extension == ".cs" and b"global" in data and re.search(rb"global\s+using", data):
            return True
        # A name is only visible when its namespace is spelled in the caller or in project settings.
        if extension in _NAMESPACE:
            spaces = _NAMESPACE[extension].findall(data)
            if spaces and not any(self.focus.issuperset(_WORD.findall(space)) for space in spaces):
                return False
        patterns = _DECLARATIONS[extension]
        if extension == ".vb" and re.search(rb"^\s*(?:\w+\s+)*Module\s", data, re.MULTILINE | re.IGNORECASE):
            return True
        for pattern in patterns:
            found = pattern.findall(data)
            if not self.focus.isdisjoint(found):
                return True
            if pattern.pattern.endswith(rb"([^\n]*)") and any(
                    not self.focus.isdisjoint(_WORD.findall(line)) for line in found):
                return True
        return False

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
        def extract(rel: str, source: str) -> tuple[str, list[str]]:
            text = _blank(_NOISE_C, source)
            match = self._JVM_PACKAGE.search(text)
            declared = self._JVM_TYPE.findall(text)
            if rel.endswith(".kt"):
                declared += self._KT_MEMBER.findall(text)
            return match.group(1) if match else "", declared

        names = _Names()
        for rel, (space, declared) in self._declared(extract, ".java", ".kt"):
            for name in declared:
                names.add(space, name, rel)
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
    _CS_KEYWORD = re.compile(r"\b(?:class|struct|interface|enum|record|delegate)\b")
    _CS_USING = re.compile(r"^\s*(global\s+)?using\s+(static\s+)?(?:(\w+)\s*=\s*)?([\w.]+)\s*;", re.MULTILINE)

    def _csharp_names(self) -> tuple[_Names, list[str]]:
        def extract(_rel: str, source: str) -> tuple[list[str], list[str], list[str]]:
            text = _blank(_NOISE_C, source)
            types = [(len(m.group(1).expandtabs(4)), m.group(2)) for m in _by_line(self._CS_KEYWORD, self._CS_TYPE, text)]
            # Rules: only the outermost types are visible by bare name — nested ones sit deeper.
            int_outer = min((indent for indent, _name in types), default=0)
            return (list(dict.fromkeys(self._CS_NAMESPACE.findall(text) or [""])),
                    [name for indent, name in types if indent == int_outer],
                    [m.group(4) for m in self._CS_USING.finditer(text) if m.group(1) and not m.group(2) and not m.group(3)])

        if self.focus is not None:
            self._widen_focus()
        names = _Names()
        list_str_global: list[str] = []
        for rel, (spaces, types, usings) in self._declared(extract, ".cs"):
            list_str_global += usings
            for name in types:
                for space in spaces:
                    names.add(space, name, rel)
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

    # ── VB.NET ───────────────────────────────────────────────────────────────

    _VB_NOISE = re.compile(r'"(?:[^"\n]|"")*"|(?:\'|\bREM\b)[^\n]*', re.IGNORECASE)
    _VB_LINE = re.compile(
        r"^[ \t]*(?:<[^\n]*>[ \t]*)?(?P<end>End[ \t]+)?"
        r"(?P<mods>(?:(?:Public|Private|Protected|Friend|Partial|MustInherit|NotInheritable|Shared|Overridable|"
        r"Overrides|Async|Iterator|ReadOnly|WriteOnly|Default|Shadows)[ \t]+)*)"
        r"(?P<kind>Namespace|Class|Structure|Interface|Enum|Module|Delegate[ \t]+(?:Sub|Function)|"
        r"Sub|Function|Property|Const)\b[ \t]*(?P<name>[\w.]*)", re.MULTILINE | re.IGNORECASE)
    _VB_KEYWORD = re.compile(
        r"\b(?:Namespace|Class|Structure|Interface|Enum|Module|Delegate|Sub|Function|Property|Const)\b", re.IGNORECASE)
    _VB_IMPORT = re.compile(r"^[ \t]*Imports[ \t]+([^\n]+)", re.MULTILINE | re.IGNORECASE)
    # `x As T`, `New T`, `Of T`, `T.Member`, `T()` name a type; `.T`, `T :=` and `T =` name a member.
    _VB_BINDING = re.compile(r"\b([A-Za-z_]\w*)(?:\(\))?[ \t]+As\b", re.IGNORECASE)

    def _vb_projects(self) -> list[tuple[str, str, list[str]]]:
        """Return (project dir, root namespace, project-wide imports), deepest first."""
        projects = []
        for rel in self.by_ext.get(".vbproj", []):
            text = _read(self.root / rel)
            match = re.search(r"<RootNamespace>\s*([\w.]*)\s*</RootNamespace>", text)
            projects.append((os.path.dirname(rel), match.group(1) if match else "",
                             re.findall(r"<Import\s+Include=\"([\w.]+)\"", text)))
        return sorted(projects, key=lambda item: -len(item[0]))

    def _vb_project(self, rel: str) -> tuple[str, str, list[str]]:
        return next((item for item in self._cached("vb-projects", self._vb_projects)
                     if not item[0] or rel.startswith(item[0] + "/")), ("", "", []))

    def _vb_declared(self, rel: str, text: str) -> tuple[list[tuple[str, str]], list[str]]:
        """Return ([(namespace, visible name)], [namespaces]) of one blanked source."""
        root = self._vb_project(rel)[1]
        stack: list[tuple[str, str]] = []
        names: list[tuple[str, str]] = []
        spaces: list[str] = []
        types = {"class", "structure", "interface", "enum", "module"}

        def space() -> str:
            parts = [name for kind, name in stack if kind == "namespace"]
            # `Namespace Global.X` leaves the project's root namespace.
            if parts and parts[0].lower().startswith("global"):
                parts[0] = parts[0][6:].lstrip(".")
            elif root:
                parts.insert(0, root)
            return ".".join(part for part in parts if part)

        for match in _by_line(self._VB_KEYWORD, self._VB_LINE, text):
            kind, name = match["kind"].lower(), match["name"]
            if match["end"]:
                if stack and stack[-1][0] == kind:
                    stack.pop()
                continue
            enclosing = [item[0] for item in stack if item[0] != "namespace"]
            if kind == "namespace" or kind in types or kind.startswith("delegate"):
                if kind != "namespace" and not enclosing:
                    names.append((space(), name))
                if not kind.startswith("delegate"):
                    stack.append((kind, name))
                if kind == "namespace":
                    spaces.append(space())
            elif enclosing == ["module"] and "private" not in match["mods"].lower() and name:
                # Members of a Module are visible without naming the module.
                names.append((space(), name))
        return names, spaces or [root]

    def _vbnet_names(self) -> _Names:
        names = _Names()
        if self.focus is not None:
            self._widen_focus()
        self._cached("vb-projects", self._vb_projects)
        for rel, declared in self._declared(
                lambda rel, source: self._vb_declared(rel, self._VB_NOISE.sub(" ", source))[0], ".vb"):
            for space, name in declared:
                names.add(space, name, rel)
        return names

    def _vbnet(self, rel: str, source: str) -> set[str]:
        """Resolve VB.NET names, then names a VB project takes from C# files of the repository.

        Rules:   VB is case-insensitive but editors normalise the case of every reference, so names
                 are compared as written: `symbol` the variable must not link to `Symbol` the class.
        """
        names: _Names = self._cached("vbnet", self._vbnet_names)
        text = self._VB_NOISE.sub(" ", source)
        own, declared = self._vb_declared(rel, text)
        spaces: list[str] = []
        for space in declared:
            parts = space.split(".")
            spaces += [".".join(parts[:size]) for size in range(len(parts), 0, -1)]
        found: set[str] = set()
        aliases: set[str] = set()
        tables = [names, self._cached("csharp", self._csharp_names)[0]] if self.by_ext.get(".cs") else [names]
        for clause in self._VB_IMPORT.findall(text):
            for item in clause.split(","):
                alias, equal, target = item.rpartition("=")
                target = target.strip()
                if equal:
                    aliases.add(alias.strip())
                files = next((hit for table in tables if (hit := table.qualified(target))), [])
                found.update(files)
                if not files:
                    spaces.append(target)
        spaces += [*self._vb_project(rel)[2], ""]
        body = self._VB_IMPORT.sub("", text)
        bound = set(self._VB_BINDING.findall(body))
        body = re.sub(r"\b[A-Za-z_]\w*[ \t]*:=", " ", body)
        used = set(_TYPE_TOKEN.findall(body)) - aliases - {name for _space, name in own} - bound
        # A property may share its type's name (`Property Symbol As Symbol`): trust type positions only.
        used |= set(re.findall(r"\b(?:As|New|Of|Inherits|Implements)[ \t]+(?:New[ \t]+)?([A-Z]\w*)", body)) & bound
        used |= {f"{name}Attribute" for name in re.findall(r"[<,][ \t]*([A-Z]\w*)[ \t]*[(>,]", body)}
        for name in used:
            for space in dict.fromkeys(spaces):
                files = next((hit for table in tables if (hit := _reachable(rel, table.files(space, name)))), [])
                if files:
                    found.update(files)
                    break
        return found

    # ── PHP ──────────────────────────────────────────────────────────────────

    _PHP_NAMESPACE = re.compile(r"^\s*(?:<\?php\s+)?namespace\s+([\w\\]+)\s*[;{]", re.MULTILINE)
    _PHP_TYPE = re.compile(
        r"^\s*(?:(?:abstract|final|readonly)\s+)*(?:class|interface|trait|enum)\s+([A-Za-z_]\w*)", re.MULTILINE)
    _PHP_FUNCTION = re.compile(r"^\s*function\s+&?([A-Za-z_]\w*)\s*\(", re.MULTILINE)
    _PHP_USE = re.compile(r"^use\s+(?:function\s+|const\s+)?([\w\\\s,{}]+);", re.MULTILINE)
    _PHP_PATH = re.compile(r"(?<![\w\\$>])(\\?[A-Za-z_]\w*(?:\\\w+)+|\\[A-Z]\w*)")
    _PHP_BARE = re.compile(r"(?<![\w\\$>])(?<!::)([A-Z]\w*)(?![\w\\])")

    def _php_names(self) -> _Names:
        def extract(rel: str, source: str) -> tuple[str, list[str]]:
            if rel.endswith(".blade.php"):
                return "", []
            text = _blank(_NOISE_PHP, source)
            match = self._PHP_NAMESPACE.search(text)
            # Rules: old classes declare methods as bare `function x()` — only trust files without types.
            return (match.group(1).replace("\\", ".") if match else "",
                    self._PHP_TYPE.findall(text) or self._PHP_FUNCTION.findall(text))

        names = _Names()
        for rel, (space, declared) in self._declared(extract, ".php"):
            for name in declared:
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
        for rel, declared in self._declared(
                lambda _rel, source: self._SWIFT_TYPE.findall(_blank(_NOISE_C, source)), ".swift"):
            for name in declared:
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
            # Cargo builds every file in these directories as a program of its own.
            for folder in ("tests", "examples", "benches", "src/bin"):
                programs = [file for file in self.by_ext.get(".rs", []) if os.path.dirname(file) == os.path.join(base, folder)]
                # ... except the ones another program there pulls in with `mod name;`.
                parts = {name for file in programs for name, end in self._RUST_MOD.findall(_read(self.root / file)) if end == ";"}
                files += [file for file in programs if os.path.basename(file)[:-3] not in parts]
                files += [file for file in self.by_ext.get(".rs", []) if os.path.basename(file) == "main.rs"
                          and os.path.dirname(os.path.dirname(file)) == os.path.join(base, folder)]
            for file in dict.fromkeys(files):
                if file in self.all:
                    roots.append((os.path.dirname(file), file))
            library = re.search(r"^\[lib\]([\s\S]*?)(?=^\[|\Z)", text, re.MULTILINE)
            custom = re.search(r"^path\s*=\s*\"([^\"]+)\"", library.group(1), re.MULTILINE) if library else None
            target = os.path.normpath(os.path.join(base, custom.group(1) if custom else "src/lib.rs"))
            if name and target in self.all:
                libraries[name.group(1).replace("-", "_")] = target
        # Sources without a Cargo.toml (examples, snippets): lib.rs or main.rs still starts a crate.
        packages = [os.path.dirname(rel) for rel in self.manifests.get("Cargo.toml", [])]
        roots += [(os.path.dirname(file), file) for file in self.by_ext.get(".rs", [])
                  if os.path.basename(file) in {"lib.rs", "main.rs"}
                  and not any(not base or file.startswith(base + "/") for base in packages)]
        return sorted(roots, key=lambda item: -len(item[0])), libraries

    @staticmethod
    def _rust_paths(tree: str) -> list[str]:
        """Expand `a::{b, c::{d as e}}` into flat paths; an alias stays as a `=e` suffix."""
        tree = re.sub(r"\s+as\s+(\w+)", r"=\1", tree).strip()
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

    _RUST_MOD = re.compile(r"^[ \t]*(?:pub(?:\([^)]*\))?\s+)?mod\s+(?:r#)?(\w+)\s*([;{])", re.MULTILINE)
    _RUST_MOD_PATH = re.compile(r"#\[path\s*=\s*\"([^\"]+)\"\]\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+(\w+)\s*;")
    _RUST_DECL = re.compile(
        r"^[ \t]*(?:pub(?:\([^)]*\))?\s+)?(?:(?:default|async|unsafe|const|extern(?:\s+\"[^\"]*\")?)\s+)*"
        r"(?:struct|enum|union|trait|type|const|static(?:\s+mut)?|fn)\s+(?:r#)?([A-Za-z_]\w*)", re.MULTILINE)
    _RUST_MACRO = re.compile(r"\bmacro_rules!\s*(\w+)")
    _RUST_EXTERN = re.compile(r"^\s*(?:pub\s+)?extern\s+crate\s+(\w+)(?:\s+as\s+(\w+))?\s*;", re.MULTILINE)
    _RUST_PATH = re.compile(r"(?<![\w:.$])((?:r#)?[A-Za-z_]\w*(?:::[A-Za-z_]\w*)+)")

    def _rust_module(self, rel: str) -> "_RustModule":
        return self._cached(f"rust:{rel}", lambda: _RustModule(self, rel, _read(self.root / rel)))

    def _rust_macros(self) -> dict[str, list[str]]:
        macros: dict[str, list[str]] = {}
        for rel in self.by_ext.get(".rs", []):
            source = _read(self.root / rel)
            if "macro_rules!" in source:
                for name in set(self._RUST_MACRO.findall(_blank(_NOISE_RUST, source))):
                    macros.setdefault(name, []).append(rel)
        return macros

    def _rust_owner(self, rel: str) -> tuple[str, str]:
        """Return (directory, file) of the crate root that rel is compiled into."""
        roots, _libraries = self._cached("rust", self._rust_crates)
        own = next((item for item in roots if item[1] == rel), None)
        if own:
            return own
        near = [item for item in roots if not item[0] or rel.startswith(item[0] + "/")]
        near = [item for item in near if len(item[0]) == len(near[0][0])]
        if len(near) > 1:
            # Several programs share a directory (tests/, src/bin): pick the one that declares us.
            first = os.path.relpath(rel, near[0][0] or ".").split(os.sep)[0].removesuffix(".rs")
            near = [item for item in near if first in self._rust_module(item[1]).children] or near
        return near[0] if near else (os.path.dirname(rel), rel)

    def _rust_find(self, rel: str, segments: list[str], depth: int = 0) -> tuple[set[str], bool]:
        """Follow a path from module file rel. Return (files involved, was the last name found).

        Rules:   Return the module the caller names plus the file that declares the item. Files that
                 only pass the name along in between are left out. depth stops circular re-exports.
        """
        module = self._rust_module(rel)
        for position, segment in enumerate(segments):
            if segment in module.children:
                module = self._rust_module(module.children[segment])
                continue
            if segment in module.inline:
                continue
            if segment in module.declares:
                return {module.rel}, True
            if depth < 6:
                rest = segments[position + 1:]
                if segment in module.uses:
                    files, exact = self._rust_resolve(module, [*module.uses[segment], *rest], depth + 1)
                    if files:
                        if rest:
                            # `grep::printer::Stats` names the module behind `printer` as well.
                            files = files | self._rust_resolve(module, module.uses[segment], depth + 1)[0]
                        return (files if depth else files | {module.rel}), exact
                for prefix in module.globs:
                    files, exact = self._rust_resolve(module, [*prefix, segment, *rest], depth + 1)
                    if files and exact:
                        return (files if depth else files | {module.rel}), True
            if module.is_root:
                # #[macro_export] puts a macro at the crate root, wherever it is written.
                files = [file for file in self._cached("rust-macros", self._rust_macros).get(segment, [])
                         if self._rust_owner(file)[1] == module.rel]
                if len(files) == 1:
                    return ({files[0]} if depth else {files[0], module.rel}), True
            return {module.rel}, False
        return {module.rel}, True

    def _rust_resolve(self, module: "_RustModule", segments: list[str], depth: int = 0) -> tuple[set[str], bool]:
        """Resolve a path as written in module. Unknown heads (external crates, std) give no files."""
        _roots, libraries = self._cached("rust", self._rust_crates)
        segments = [part for part in segments if part]
        if not segments:
            return set(), False
        head, rest = segments[0], segments[1:]
        if head == "crate":
            return self._rust_find(self._rust_owner(module.rel)[1], rest, depth)
        if head == "self":
            return self._rust_find(module.rel, rest, depth)
        if head == "super":
            parent = module.parent()
            return self._rust_find(parent, rest, depth) if parent and rest else (set(), False)
        if head in module.children or head in module.inline or (depth and head in module.declares):
            return self._rust_find(module.rel, segments, depth)
        if head in libraries:
            return self._rust_find(libraries[head], rest, depth)
        if head in module.uses and depth < 6 and module.uses[head][:1] != [head]:
            return self._rust_resolve(module, [*module.uses[head], *rest], depth + 1)
        return set(), False

    def _rust(self, rel: str, source: str) -> set[str]:
        module = self._rust_module(rel)
        found: set[str] = set(module.children.values())
        for segments in module.paths:
            files, exact = self._rust_resolve(module, segments)
            # A bare `use crate::x` that ends nowhere still says which module is meant.
            found |= files
        # Names that arrive through `use something::*` are written without any path.
        bare = (set(_TYPE_TOKEN.findall(module.body)) | set(_CALL_TOKEN.findall(module.body)))
        for prefix in module.globs:
            for name in bare - module.declares - set(module.uses):
                files, exact = self._rust_resolve(module, [*prefix, name], 1)
                if exact:
                    found |= files
        macros = self._cached("rust-macros", self._rust_macros)
        crate = self._rust_owner(rel)
        for name in set(re.findall(r"(?<![\w:])(\w+)!\s*[({\[]", module.body)):
            files = [file for file in macros.get(name, []) if self._rust_owner(file) == crate]
            if len(files) == 1:
                found.update(files)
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


class _RustModule:
    """What one Rust file declares, re-exports and refers to.

    Rules:   `mod x { … }` inside the file adds a level: `super` in it means this file, not the parent.
    """

    def __init__(self, index: _Index, rel: str, source: str) -> None:
        self.index, self.rel = index, rel
        text = _blank(_NOISE_RUST, source)
        spans: list[tuple[int, int]] = []
        self.inline: set[str] = set()
        self.children: dict[str, str] = {}
        folder, name = os.path.split(rel)
        roots = index._cached("rust", index._rust_crates)[0]
        self.is_root = any(file == rel for _dir, file in roots)
        self.folder = folder if name == "mod.rs" or self.is_root else os.path.join(folder, name[:-3])
        for match in index._RUST_MOD.finditer(text):
            if match.group(2) == "{":
                self.inline.add(match.group(1))
                depth, position = 1, match.end()
                while depth and position < len(text):
                    brace = re.compile(r"[{}]").search(text, position)
                    if brace is None:
                        break
                    depth += 1 if brace.group() == "{" else -1
                    position = brace.end()
                spans.append((match.start(), position))
            else:
                step = os.path.join(self.folder, match.group(1))
                file = next((f for f in (step + ".rs", os.path.join(step, "mod.rs")) if f in index.all), None)
                if file:
                    self.children[match.group(1)] = file
        for target, child in index._RUST_MOD_PATH.findall(source):
            file = os.path.normpath(os.path.join(folder, target))
            if file in index.all:
                self.children[child] = file
        self.declares = {match.group(1) for match in index._RUST_DECL.finditer(text)}
        self.declares |= set(index._RUST_MACRO.findall(text))
        self.uses: dict[str, list[str]] = {}
        self.globs: list[list[str]] = []
        self.paths: list[list[str]] = []

        def level(position: int, segments: list[str]) -> list[str]:
            nested = sum(start < position < end for start, end in spans)
            while nested and segments[:1] == ["super"]:
                segments, nested = segments[1:], nested - 1
                if not nested or segments[:1] != ["super"]:
                    return segments if segments[:1] == ["super"] else ["self", *segments]
            return segments

        for match in index._RUST_USE.finditer(text):
            inner = any(start < match.start() < end for start, end in spans)
            for path in index._rust_paths(match.group(1)):
                path, _, alias = path.replace("r#", "").partition("=")
                segments = level(match.start(), [part for part in path.split("::") if part])
                if segments[-1:] == ["*"]:
                    if segments[:-1] != ["self"]:
                        self.globs.append(segments[:-1])
                        self.paths.append(segments[:-1])
                    continue
                if segments[-1:] == ["self"] and len(segments) > 1:
                    segments = segments[:-1]
                if segments:
                    self.paths.append(segments)
                    # Rules: a name imported only inside `mod tests { }` is not visible to other files.
                    if not inner or segments[-1] not in self.uses:
                        self.uses[alias or segments[-1]] = segments
        for name, alias in index._RUST_EXTERN.findall(text):
            self.uses[alias or name] = [name]
            self.paths.append([name])
        # Rules: keep the length — `spans` holds positions in text.
        self.body = index._RUST_USE.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), text)
        for match in index._RUST_PATH.finditer(self.body):
            self.paths.append(level(match.start(), match.group(1).replace("r#", "").split("::")))
        self.paths = [list(item) for item in dict.fromkeys(tuple(path) for path in self.paths)]

    def parent(self) -> Optional[str]:
        """Return the file of the enclosing module."""
        if self.is_root:
            return None
        directory = os.path.dirname(self.folder)
        base, root_file = self.index._rust_owner(self.rel)
        if directory == base:
            return root_file
        return next((f for f in (directory + ".rs", os.path.join(directory, "mod.rs")) if f in self.index.all), None)
