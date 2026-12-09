"""Record complete pytest item outcomes for the local RSI benchmark."""
from __future__ import annotations

import ast
from bisect import bisect_right
from fnmatch import fnmatch
import hashlib
import io
import json
import os
from os.path import relpath
from pathlib import Path, PurePosixPath
import re
import stat
from struct import pack
import tokenize

import pytest


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("O oráculo contém chaves duplicadas.")
    return result


def _relative_file(name: str) -> bool:
    path = PurePosixPath(name)
    return bool(path.parts and not path.is_absolute() and ".." not in path.parts
                and path.as_posix() == name and not any(char in name for char in "\\:\0"))


def _valid_hash(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _terminal_id(nodeid: str, root: Path, invocation: Path) -> str:
    if invocation == root:
        return nodeid
    module, separator, item = nodeid.partition("::")
    path = root / module
    try:
        label = relpath(path, invocation)
    except ValueError:
        label = str(path)
    return label + separator + item


def _read_oracle(path: Path) -> tuple[str, str, dict[str, str]]:
    try:
        raw = path.read_bytes()
        data = json.loads(raw, object_pairs_hook=_unique_object)
    except (OSError, ValueError) as error:
        raise pytest.UsageError(f"Não foi possível ler o oráculo RSI. {error}") from error
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise pytest.UsageError("Versão do oráculo RSI inválida.")
    collector = data.get("collector_sha256")
    files = data.get("files")
    if (not _valid_hash(collector) or not isinstance(files, dict) or not files
            or not all(_relative_file(name) and _valid_hash(digest) for name, digest in files.items())):
        raise pytest.UsageError("Arquivos ou hashes do oráculo RSI inválidos.")
    return hashlib.sha256(raw).hexdigest(), collector, files


def _file_hash(path: Path) -> str | None:
    try:
        if path.is_file():
            with path.open("rb") as stream:
                return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        pass
    return None


def _approved_file_hash(root: Path, name: str) -> str | None:
    try:
        resolved = (root / name).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    return _file_hash(resolved) if resolved.is_relative_to(root) else None


def _phase_status(report: pytest.TestReport) -> str:
    if hasattr(report, "wasxfail"):
        if report.skipped:
            return "xfailed"
        if report.passed:
            return "xpassed"
    if (report.when == "call" and report.failed and isinstance(report.longrepr, str)
            and report.longrepr.startswith("[XPASS(strict)] ")):
        return "xpassed_strict"
    return report.outcome


def _item_status(phases: dict[str, str], subtests: list[str]) -> str | None:
    expected = ["setup", "call", "teardown"] if phases.get("setup") == "passed" else ["setup", "teardown"]
    if list(phases) != expected:
        return None
    if "failed" in (phases["setup"], phases["teardown"]):
        return "error"
    if "failed" in subtests or phases.get("call") == "failed":
        return "failed"
    for status in ("xpassed_strict", "xfailed", "skipped", "xpassed"):
        if status in phases.values() or status in subtests:
            return status
    return "passed"


def _parameter_digest(params: dict) -> str | None:
    """Fingerprint bounded, exact builtins without invoking parameter methods."""
    digest = hashlib.sha256(b"anaconda-rsi-pytest-parameters-v1\0")
    budget = 64 * 1024

    def write(tag: bytes, length: int, payload: bytes = b""):
        nonlocal budget
        budget -= 5 + len(payload)
        if budget < 0:
            raise ValueError
        digest.update(tag + length.to_bytes(4, "big"))
        digest.update(payload)

    def encode(value, depth=0):
        kind = type(value)
        if depth > 16:
            raise ValueError
        if value is None:
            tag, payload = b"n", b""
        elif kind is bool:
            tag, payload = b"b", bytes([value])
        elif kind is int:
            size = (value.bit_length() + 8) // 8
            if size > budget:
                raise ValueError
            tag, payload = b"i", value.to_bytes(size, "big", signed=True)
        elif kind is float:
            tag, payload = b"f", pack("!d", value)
        elif kind is str and len(value) <= budget:
            tag, payload = b"s", value.encode("utf-8", "surrogatepass")
        elif kind is bytes:
            tag, payload = b"y", value
        elif kind is tuple and len(value) <= budget // 5:
            write(b"t", len(value))
            for entry in value:
                encode(entry, depth + 1)
            return
        else:
            raise ValueError
        write(tag, len(payload), payload)

    if type(params) is not dict or len(params) > budget // 10 or any(type(name) is not str for name in params):
        return None
    try:
        for name in sorted(params):
            encode(name)
            encode(params[name])
    except ValueError:
        return None
    return digest.hexdigest()


def _assertion_site(root: Path, name: str, line: int, cache: dict) -> str | None:
    """Fingerprint one unambiguous assertion in bounded Python source under root."""
    if type(name) is not str or type(line) is not int or line < 1:
        return None
    try:
        path = Path(name)
        if path.suffix != ".py":
            return None
        if path.is_absolute():
            if not path.is_relative_to(root):
                return None
        elif ".." in path.parts:
            return None
        else:
            path = root / path
        path = path.resolve(strict=True)
        if not path.is_relative_to(root):
            return None
        limit = 256 * 1024
        initial = path.stat()
        if not stat.S_ISREG(initial.st_mode) or initial.st_size > limit:
            return None
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
        try:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
                return None
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(limit + 1)
            after = os.fstat(fd)
        finally:
            os.close(fd)
        if len(raw) != before.st_size or any(getattr(before, attr) != getattr(after, attr) for attr in
                                            ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")):
            return None

        source_hash = hashlib.sha256(raw).digest()
        indexed = cache.get(path)
        if indexed is None or indexed[0] != source_hash:
            tree = ast.parse(raw)
            semicolons = {token.start[0] for token in tokenize.tokenize(io.BytesIO(raw).readline)
                          if token.type == tokenize.OP and token.string == ";"}
            records = []
            stack = [(tree, ())]
            while stack:
                node, location = stack.pop()
                if isinstance(node, ast.Assert):
                    records.append((node.lineno, node.end_lineno, location,
                                    ast.dump(node.test, include_attributes=False)))
                for field, value in ast.iter_fields(node):
                    if isinstance(value, ast.AST) and not isinstance(value, ast.expr):
                        stack.append((value, (*location, (field, None))))
                    elif isinstance(value, list):
                        stack.extend((child, (*location, (field, index))) for index, child in enumerate(value)
                                     if isinstance(child, ast.AST) and not isinstance(child, ast.expr))
            records.sort(key=lambda record: (record[0], record[1]))
            indexed = (source_hash, [record[0] for record in records], records, semicolons)
            if path not in cache and len(cache) >= 8:
                cache.pop(next(iter(cache)))
            cache[path] = indexed

        _, starts, records, semicolons = indexed
        if line in semicolons:
            return None
        matches = []
        index = bisect_right(starts, line)
        while index:
            index -= 1
            record = records[index]
            if record[1] < line:
                break
            matches.append(record)
        if len(matches) != 1:
            return None
        _, _, location, expression = matches[0]
        identity = ["anaconda-rsi-assertion-site-v1", path.relative_to(root).as_posix(), location, expression]
        return hashlib.sha256(json.dumps(identity, ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()
    except (OSError, ValueError, SyntaxError, UnicodeError, LookupError, tokenize.TokenError, RuntimeError, MemoryError):
        return None


class _OutcomesRecorder:
    def __init__(self, config: pytest.Config, output: Path, revision: str, oracle: Path):
        self.output = output
        self.revision = revision
        self.root = config.rootpath.resolve()
        self.oracle_hash, self.expected_collector, self.expected_files = _read_oracle(oracle)
        self.collector = Path(__file__).absolute()
        self.initial_collector = _file_hash(self.collector)
        if self.initial_collector is None:
            raise pytest.UsageError("Não foi possível verificar o coletor RSI.")
        self.initial_files = self._observed_files()
        patterns = config.getini("python_files")
        self.expected_modules = {
            name for name in self.expected_files if name.endswith(".py")
            and any(fnmatch(PurePosixPath(name).name, pattern) or fnmatch(name, pattern) for pattern in patterns)
        }
        self.collected: list[str] = []
        self.phases: dict[str, dict[str, str]] = {}
        self.call_failure_kinds: dict[str, str | None] = {}
        self.assertion_site_digests: dict[str, str | None] = {}
        self.assertion_site_cache: dict = {}
        self.parameter_digests: dict[str, str | None] = {}
        self.subtests: dict[str, list[tuple[str, str]]] = {}
        self.incomplete = config.getoption("collectonly")

    def _observed_files(self) -> dict[str, str | None]:
        return {name: _approved_file_hash(self.root, name) for name in self.expected_files}

    @pytest.hookimpl(trylast=True)
    def pytest_collection_finish(self, session: pytest.Session):
        controls = [Path(plugin.__file__) for _, plugin in session.config.pluginmanager.list_name_plugin()
                    if getattr(plugin, "__file__", None) and Path(plugin.__file__).name == "conftest.py"]
        if session.config.inipath:
            controls.append(session.config.inipath)
        for path in controls:
            path = path.resolve()
            if not path.is_relative_to(self.root) or path.relative_to(self.root).as_posix() not in self.expected_files:
                self.incomplete = True
        self.collected = [item.nodeid for item in session.items]
        self.phases = {nodeid: {} for nodeid in self.collected}
        modules = set()
        for item in session.items:
            module = item.nodeid.partition("::")[0]
            modules.add(module)
            callspec = getattr(item, "callspec", None) if isinstance(item, pytest.Function) else None
            if callspec is not None:
                self.parameter_digests[item.nodeid] = _parameter_digest(callspec.params)
            if module not in self.expected_files or session.config.rootpath / module != item.path:
                self.incomplete = True
        if len(self.phases) != len(self.collected) or not self.expected_modules <= modules:
            self.incomplete = True

    def pytest_collectreport(self, report: pytest.CollectReport):
        if report.failed or report.skipped:
            self.incomplete = True

    def pytest_deselected(self, items: list[pytest.Item]):
        if items:
            self.incomplete = True

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_runtest_makereport(self, item: pytest.Item, call: pytest.CallInfo):
        result = yield
        report = result.get_result()
        if type(report) is pytest.TestReport and report.when == "call":
            kind = None
            site = None
            if _phase_status(report) == "failed" and call.excinfo is not None and call.excinfo.type is AssertionError:
                kind = "assertion"
                traceback = call.excinfo.tb
                while traceback.tb_next is not None:
                    traceback = traceback.tb_next
                site = _assertion_site(self.root, traceback.tb_frame.f_code.co_filename,
                                       traceback.tb_lineno, self.assertion_site_cache)
            elif report.passed and call.excinfo is None and any(
                    state == "failed" for _, state in self.subtests.get(report.nodeid, [])):
                kind = "subtests"
            self.call_failure_kinds[report.nodeid] = kind
            self.assertion_site_digests[report.nodeid] = site

    @pytest.hookimpl(trylast=True)
    def pytest_runtest_logreport(self, report: pytest.TestReport):
        phases = self.phases.get(report.nodeid)
        if phases is None or report.when not in ("setup", "call", "teardown"):
            self.incomplete = True
        # Subtests publish separate reports for the same nodeid as their enclosing item.
        elif hasattr(report, "context") and report.when == "call":
            self.subtests.setdefault(report.nodeid, []).append((report.head_line, _phase_status(report)))
        elif type(report) is not pytest.TestReport:
            self.incomplete = True
        elif report.when in phases or report.outcome not in ("passed", "failed", "skipped"):
            self.incomplete = True
        else:
            phases[report.when] = _phase_status(report)

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int):
        outcomes = {}
        for nodeid, phases in self.phases.items():
            status = _item_status(phases, [state for _, state in self.subtests.get(nodeid, [])])
            if status is not None:
                outcomes[nodeid] = status

        final_collector = _file_hash(self.collector)
        final_files = self._observed_files()
        # Preserve a discrepancy detected before execution if a test restored the file.
        files = {
            name: self.initial_files[name] if self.initial_files[name] != expected else final_files[name]
            for name, expected in self.expected_files.items()
        }
        collector = self.initial_collector
        if collector == self.expected_collector and final_collector is not None:
            collector = final_collector
        terminal = session.config.pluginmanager.get_plugin("terminalreporter")
        exit_code = int(exitstatus)
        failed = any(status in ("failed", "error", "xpassed_strict") for status in outcomes.values())
        complete = (terminal is not None and not self.incomplete and not session.shouldstop and not session.shouldfail
                    and bool(self.collected) and len(outcomes) == len(self.collected) and exit_code == int(failed)
                    and self.initial_collector == final_collector == self.expected_collector
                    and files == self.expected_files)
        payload = {"version": 1, "commit": self.revision, "oracle_sha256": self.oracle_hash,
                   "collector_sha256": collector, "files": files, "collected": self.collected,
                   "outcomes": outcomes, "phase_outcomes": self.phases,
                   "call_failure_kinds": {nodeid: self.call_failure_kinds.get(nodeid)
                                          for nodeid, phases in self.phases.items() if phases.get("call") == "failed"},
                   "assertion_site_digests": {nodeid: self.assertion_site_digests.get(nodeid)
                                              for nodeid, phases in self.phases.items()
                                              if phases.get("call") == "failed"
                                              and self.call_failure_kinds.get(nodeid) == "assertion"},
                   "parameter_digests": self.parameter_digests,
                   "complete": complete, "exit_code": exit_code,
                   "subtests": {nodeid: [name for name, _ in rows] for nodeid, rows in self.subtests.items()},
                   "subtest_outcomes": {nodeid: [state for _, state in rows] for nodeid, rows in self.subtests.items()}}
        # The short terminal summary renders failed node IDs relative to the invocation directory.
        payload["terminal_ids"] = {nodeid: _terminal_id(nodeid, self.root, session.config.invocation_params.dir)
                                   for nodeid, state in outcomes.items() if state in ("failed", "error", "xpassed_strict")}
        if terminal is not None:
            # The terminal counts reports. A passed call with a teardown error contributes to both totals.
            payload["terminal_counts"] = {
                name: sum(report.count_towards_summary for report in reports)
                for name, reports in terminal.stats.items()
                if name in ("passed", "failed", "error", "skipped", "xfailed", "xpassed", "subtests passed")
            }
        raw = (json.dumps(payload, ensure_ascii=True, sort_keys=True) + "\n").encode("utf-8")
        try:
            with self.output.open("xb") as stream:
                stream.write(raw)
        except OSError as error:
            pytest.exit(f"Não foi possível gravar os resultados RSI. {error}", returncode=pytest.ExitCode.USAGE_ERROR)
        if terminal is not None:
            terminal.write_line("")
            terminal.write_line("ANACONDA_RSI_OUTCOMES_SHA256 " + hashlib.sha256(raw).hexdigest())


def pytest_addoption(parser: pytest.Parser):
    group = parser.getgroup("anaconda-rsi")
    group.addoption("--rsi-outcomes", type=Path, help="Arquivo novo para os resultados do pytest por item.")
    group.addoption("--rsi-revision", help="SHA Git completo da revisão testada.")
    group.addoption("--rsi-oracle", type=Path, help="Oráculo do operador com os hashes dos arquivos aprovados.")


def pytest_configure(config: pytest.Config):
    output = config.getoption("--rsi-outcomes")
    revision = config.getoption("--rsi-revision")
    oracle = config.getoption("--rsi-oracle")
    if output is revision is oracle is None:
        return
    if output is None or revision is None or oracle is None or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise pytest.UsageError("Informe --rsi-outcomes, --rsi-revision e --rsi-oracle com um SHA Git completo.")
    if output.exists() or output.is_symlink():
        raise pytest.UsageError("O arquivo de resultados RSI já existe.")
    recorder = _OutcomesRecorder(config, output.absolute(), revision, oracle)
    config.pluginmanager.register(recorder, name="anaconda-rsi-outcomes")
