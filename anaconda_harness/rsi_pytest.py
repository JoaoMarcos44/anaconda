"""Pytest evidence collector passed as source to the isolated interpreter."""

from .rsi_suite_evidence import MAX_SUITE_CASES, NO_COLLECTION, UNKNOWN_INPUT


UNPROVEN_CODE = 6  # The reported pytest outcome lacks the required evidence.
PYTEST_RUNNER = """
import sys
if sys.path[:1] == [""]:
    del sys.path[0]
import ast, dataclasses, enum, functools, hashlib, inspect, json, os, pathlib, pytest, struct, types
sys.path.insert(0, os.getcwd())
(offset, required, case_files, receipt, require_red, require_each_red,
 require_complete, collect_suite, added_tests) = json.loads(sys.argv.pop(1))

MAX_CASES = %d

def active_skips(item):
    for marker in item.iter_markers("skipif"):
        reason = marker.kwargs.get("reason")
        conditions = (marker.kwargs["condition"],) if "condition" in marker.kwargs else marker.args
        if type(reason) is str and reason.strip() and any(value is True for value in conditions):
            yield reason

def canonical(path):
    return os.path.normcase(os.path.realpath(path))

required = [(canonical(path), name) for path, _, name in (spec.partition("::") for spec in required)]
case_files = list(map(canonical, case_files))
added_tests = {canonical(path) for path in added_tests if not os.path.lexists(path)}
checkout = pathlib.Path.cwd()
# On Windows the temporary parent can be a junction or an 8.3 alias.
# Compare resolved class files to the physical root, keeping both spellings
# for path parameters supplied by the project.
physical_checkout = checkout.resolve()
native_paths = (type(checkout), type(pathlib.PurePath()))
if receipt:
    receipt = os.path.abspath(receipt)

def covers(path, target):
    return path == target or path.startswith(target + os.sep)

def matches(node, selector):
    name = node.partition("::")[2]
    return not selector or name == selector or ("[" not in selector and name.startswith((selector + "::", selector + "[")))

@functools.lru_cache(maxsize=64)
def declaration(path, qualified):
    # A loop can instantiate one class statement more than once. Count
    # definitions in this scope only, including conditional redefinitions.
    if not path.is_relative_to(physical_checkout) or path.suffix != ".py" or not path.is_file():
        raise ValueError
    with path.open("rb") as stream:
        source = stream.read(1_048_577)
    if len(source) > 1_048_576:
        raise ValueError
    scope = ast.parse(source)
    for name in qualified.split("."):
        found = None
        pending = list(scope.body)
        while pending:
            node = pending.pop()
            if isinstance(node, ast.ClassDef):
                if node.name == name:
                    if found is not None or node not in scope.body:
                        raise ValueError
                    found = node
            elif not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                pending.extend(ast.iter_child_nodes(node))
        if found is None:
            raise ValueError
        scope = found
    return scope.lineno

def class_key(kind):
    # The same factory can create two different types with identical names
    # and fields. A stable global binding and definition are both required.
    module, qualified = kind.__module__, kind.__qualname__
    if type(module) is not str or type(qualified) is not str or "<locals>" in qualified:
        raise ValueError
    owner = sys.modules.get(module)
    if type(owner) is not types.ModuleType:
        raise ValueError
    filename = vars(owner).get("__file__")
    for name in qualified.split("."):
        owner = inspect.getattr_static(owner, name, None)
    if owner is not kind or type(filename) is not str:
        raise ValueError
    path = pathlib.Path(filename).resolve()
    if path.is_relative_to(physical_checkout):
        line = declaration(path, qualified)
    else:
        # Do not open source files outside the checkout. Python 3.13 and
        # newer record the declaration line on ordinary imported classes.
        line = vars(kind).get("__firstlineno__")
        if type(line) is not int or line <= 0:
            raise ValueError
    return module, qualified, path, line

def parameter_digest(params):
    # Only encode bounded data with a known representation. No user formatters or lookups.
    remaining = 65536
    references = {}

    def track(value, digest):
        # For mutable inputs, observing the same object twice differs from two equal
        # copies. Keep the object alive and compare positions, never process-local IDs.
        key = id(value)
        if key not in references:
            references[key] = (len(references), value)
            return digest
        return hashlib.sha256(b"shared" + references[key][0].to_bytes(4, "big") + digest).digest()

    def encode(value, depth=0):
        nonlocal remaining
        remaining -= 8
        if depth > 16 or remaining < 0:
            raise ValueError
        kind = type(value)
        if value is None or kind is bool:
            data = bytes([value is True])
        elif kind is int and value.bit_length() <= remaining * 8:
            data = value.to_bytes((value.bit_length() + 8) // 8, "big", signed=True)
        elif kind is float:
            data = struct.pack("!d", value)
        elif kind is complex:
            data = struct.pack("!dd", value.real, value.imag)
        elif kind is str and len(value) <= remaining:
            data = value.encode("utf8", "surrogatepass")
        elif kind is bytes:
            data = value
        elif kind is dict:
            # Unlike sets, a dict exposes insertion order to the test.
            pairs = [encode(k, depth + 1) + encode(v, depth + 1) for k, v in value.items()]
            return track(value, hashlib.sha256(b"dict" + b"".join(pairs)).digest())
        elif kind is tuple or kind is list or kind is set or kind is frozenset:
            children = [encode(v, depth + 1) for v in value]
            if kind is set or kind is frozenset:
                children.sort()
            digest = hashlib.sha256(kind.__name__.encode() + b"".join(children)).digest()
            return track(value, digest) if kind is list or kind is set else digest
        elif kind is range:
            return hashlib.sha256(b"range" + encode((value.start, value.stop, value.step), depth + 1)).digest()
        elif any(kind is cls for cls in (pathlib.PosixPath, pathlib.WindowsPath, pathlib.PurePosixPath, pathlib.PureWindowsPath)):
            # Worktrees have different temporary names on Windows and macOS.
            if kind in native_paths and ".." not in value.parts:
                for root in (checkout.parts, physical_checkout.parts):
                    if value.parts[:len(root)] == root:
                        local = value.parts[len(root):]
                        return hashlib.sha256(b"checkout-" + kind.__name__.encode() + encode(local, depth + 1)).digest()
            return hashlib.sha256(kind.__name__.encode() + encode(value.parts, depth + 1)).digest()
        elif type(kind) is enum.EnumType:
            descriptor = inspect.getattr_static(value, "__dict__", None)
            if type(descriptor) is not types.GetSetDescriptorType:
                raise ValueError
            attrs = descriptor.__get__(value, kind)
            if (type(attrs) is not dict or len(attrs) > 4
                    or any(type(k) is not str or k not in ("_value_", "_name_", "__objclass__", "_sort_order_") for k in attrs)
                    or any(type(attr) is types.MemberDescriptorType for base in kind.__mro__ for attr in vars(base).values())):
                raise ValueError
            member = (class_key(kind), inspect.getattr_static(value, "_name_"),
                      inspect.getattr_static(value, "_value_"))
            return hashlib.sha256(b"enum" + encode(member, depth + 1)).digest()
        elif type(kind) is type:
            fields = inspect.getattr_static(kind, "__dataclass_fields__", None)
            if (type(fields) is not dict or len(fields) > remaining // 16
                    or inspect.getattr_static(kind, "__getattribute__") is not object.__getattribute__
                    or inspect.getattr_static(kind, "__getattr__", None) is not None):
                raise ValueError
            state = {}
            for name, field in fields.items():
                if type(name) is not str or type(field) is not dataclasses.Field:
                    raise ValueError
                raw = inspect.getattr_static(value, name)
                state[name] = raw.__get__(value, kind) if type(raw) is types.MemberDescriptorType else raw
            # Dataclasses can carry extra state outside the declared fields. Do not
            # claim equivalence if any such attribute could affect the result.
            descriptor = inspect.getattr_static(value, "__dict__", None)
            if descriptor is not None:
                if type(descriptor) is not types.GetSetDescriptorType:
                    raise ValueError
                attributes = descriptor.__get__(value, kind)
                if (type(attributes) is not dict or len(attributes) > len(fields)
                        or any(type(name) is not str or name not in fields for name in attributes)):
                    raise ValueError
            for base in kind.__mro__:
                if any(type(attr) is types.MemberDescriptorType and name not in fields
                       for name, attr in vars(base).items()):
                    raise ValueError
            record = (class_key(kind), state)
            return track(value, hashlib.sha256(b"record" + encode(record, depth + 1)).digest())
        else:
            raise ValueError
        remaining -= len(data)
        if remaining < 0:
            raise ValueError
        return hashlib.sha256(kind.__name__.encode() + b":" + data).digest()

    try:
        return encode(params)
    except (AttributeError, TypeError, ValueError, OverflowError, OSError, SyntaxError, RecursionError):
        return None


def attempted_examples(runner):
    # Python 3.13+ includes skipped examples in tries and exposes a separate counter.
    return runner.tries - getattr(runner, "skips", 0)


def doctest_examples(item):
    # Pytest reports one item even when the doctest runner omits an individual example.
    import doctest
    for example in item.dtest.examples:
        flags = item.runner.optionflags
        for option, enabled in example.options.items():
            flags = flags | option if enabled else flags & ~option
        if not flags & doctest.SKIP:
            yield parameter_digest((example.lineno, example.source, example.want, example.exc_msg, flags))


class Results:
    def __init__(self):
        self.files, self.parameters = {}, {}
        self.functions, self.function_errors = {}, {}
        self.examples = {}
        self.example_count = 0
        self.subtests, self.subreports = {}, {}
        self.enclosing_subtests = {}
        self.selected = None
        self.started = False
        self.errors, self.skips = set(), set()
        self.conditional_skips = set()
        self.skip_reasons = {}
        self.invalid, self.failed, self.subfailures = set(), set(), set()
        self.phases = {when: set() for when in ("setup", "call", "teardown")}
        self.calls = {}
        self.interrupted = False
        self.false_pass = False
        self.finished = None

    def pytest_configure(self, config):
        # pytest 8/9 can parse -o from project addopts after resolving the ini values.
        # Preserve the last override and let pytest apply -W and item markers on top.
        for option in reversed(config.getoption("override_ini") or ()):
            key, _, value = option.partition("=")
            if key == "filterwarnings":
                config.getini(key)[:] = [line.strip() for line in value.splitlines() if line.strip()]
                break

        # A project's tryfirst wrapper can run outside our own wrappers. Observe the whole chain.
        undo = config.pluginmanager.add_hookcall_monitoring(self.before, self.after)
        config.add_cleanup(undo)

    @pytest.hookimpl(tryfirst=True)
    def pytest_collection(self, session):
        # Only drop explicit selectors for files proven new by the patch. Preserve
        # option values, config.args and missing selectors for existing files.
        if added_tests:
            args = session.config.args
            targets = [arg for arg in args if canonical(arg.partition("::")[0]) not in added_tests]
            if len(targets) != len(args):
                session.perform_collect(targets)
                return True

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtestloop(self, session):
        # --collect-only changes which parameters some projects generate.
        if collect_suite:
            return True

    def before(self, name, methods, args):
        if name == "pytest_runtest_protocol":
            self.started = True
        elif name == "pytest_runtest_makereport":
            item, call = args["item"], args["call"]
            self.calls[item.nodeid, call.when] = call.excinfo is not None

    def after(self, outcome, name, methods, args):
        if name == "pytest_runtest_call":
            node = args["item"].nodeid
            # Check the outermost hook result, including project wrappers that run
            # before our observer or replace a successful call with an exception.
            if node in self.functions and self.function_errors.pop(node, self) is not outcome.exception:
                self.invalid.add(node)
        if outcome.exception is not None:
            return
        if name == "pytest_collection":
            # After filters, before fixtures or tests can mutate the parameter values.
            self.selected = set()
            # An ancestor pytest configuration puts the random checkout path in every node ID.
            root = args["session"].config.rootpath
            self.prefix = checkout.relative_to(root).as_posix() + "/" if root in checkout.parents else ""
            for item in args["session"].items:
                node = item.nodeid
                if node in self.selected:
                    self.invalid.add(node)
                self.selected.add(node)
                if require_complete and (reasons := tuple(active_skips(item))):
                    if collect_suite:
                        self.conditional_skips.add(node)
                    else:
                        self.skip_reasons[node] = reasons
                if require_complete or self.files.get(node) in case_files:
                    if isinstance(item, pytest.Function) and not collect_suite:
                        self.functions[node] = item.obj
                    # Functions, doctests and custom items can reuse a node ID at a new location.
                    filename, line, _ = item.location
                    location = filename.replace(os.sep, "/").removeprefix(self.prefix), line
                    callspec = getattr(item, "callspec", None)
                    values = callspec.params if callspec is not None else None
                    if isinstance(item, pytest.DoctestItem):
                        if self.example_count + len(item.dtest.examples) > MAX_CASES:
                            self.parameters[node] = None
                            self.invalid.add(node)
                            continue
                        examples = tuple(doctest_examples(item))
                        self.example_count += len(examples)
                        if not examples or None in examples:
                            self.parameters[node] = None
                            self.invalid.add(node)
                            continue
                        self.examples[node] = examples
                        if case_files:
                            values = (values, examples)
                    self.parameters[node] = parameter_digest((location, values))
                    if require_complete and self.parameters[node] is None:
                        self.invalid.add(node)
        elif name == "pytest_sessionfinish":
            self.finished = args["exitstatus"]
        elif name == "pytest_runtest_makereport":
            self.check_report(args["item"], args["call"], outcome.get_result())
        elif name == "pytest_runtest_logreport":
            self.record(args["report"])

    @pytest.hookimpl(wrapper=True)
    def pytest_make_collect_report(self, collector):
        report = yield
        if report.skipped:
            self.skips.add(canonical(collector.path))
        if (require_red or require_complete) and report.failed:
            self.errors.add(canonical(collector.path))
        return report

    def pytest_exception_interact(self, node, call):
        # During collection even pytest.exit can become a failed report instead of an interrupt.
        if isinstance(call.excinfo.value, (KeyboardInterrupt, SystemExit, pytest.exit.Exception, pytest.xfail.Exception)):
            self.interrupted = True
        elif call.when == "collect":
            self.errors.add(canonical(node.path))

    def pytest_keyboard_interrupt(self, excinfo):
        # pytest also uses Interrupted when collection fails before the first test.
        if not (self.errors and self.selected is not None and not self.started
                and isinstance(excinfo.value, pytest.Session.Interrupted)):
            self.interrupted = True

    def pytest_itemcollected(self, item):
        if item.nodeid in self.files:
            self.invalid.add(item.nodeid)
        self.files[item.nodeid] = canonical(item.path)

    def pytest_deselected(self, items):
        self.invalid.update(item.nodeid for item in items)

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_call(self, item):
        if examples := self.examples.get(item.nodeid):
            # A doctest runner can be shared across items. Count only this call's attempts.
            before = attempted_examples(item.runner)
            try:
                return (yield)
            finally:
                if attempted_examples(item.runner) - before != len(examples) or tuple(doctest_examples(item)) != examples:
                    self.invalid.add(item.nodeid)
                    self.parameters[item.nodeid] = None
        import unittest
        tracked = item.nodeid in self.functions
        if self.files.get(item.nodeid) not in case_files and not tracked:
            return (yield)
        original = self.functions.get(item.nodeid)
        if tracked:
            if original is None:
                self.invalid.add(item.nodeid)
            self.functions[item.nodeid] = None
        case = item.instance if tracked else None
        from contextlib import contextmanager

        # Take a snapshot on entry. The body can change mutable labels and arguments.
        seen = self.subtests.setdefault(item.nodeid, [])
        entries = {}
        failed_children = 0

        @contextmanager
        def measured(instance, msg=None, **kwargs):
            with native_test(instance, msg, **kwargs) as value:
                seen.append(parameter_digest((msg, kwargs)))
                yield value

        @contextmanager
        def measured_case(instance, *args, **kwargs):
            before = failed_children
            row = None
            try:
                with native_case(instance, *args, **kwargs) as value:
                    row = instance._subtest
                    if row is not None:
                        message = row._message
                        label = () if message is unittest.case._subtest_msg_sentinel else (message,)
                        entries[id(row)] = parameter_digest((label, dict(row.params)))
                    yield value
            finally:
                # unittest omits the enclosing reports after an inner failure.
                # Keep each entered block once, without inventing a pytest report.
                if id(row) in entries:
                    entry = entries.pop(id(row))
                    if failed_children > before:
                        self.enclosing_subtests.setdefault(item.nodeid, []).append(entry)

        # On pytest 8 the item itself is unittest's result. Without addSubTest, unittest
        # omits the parameters and stops at the first failure instead of running every row.
        previous = getattr(item, "addSubTest", None)
        failures = []

        def add_subtest(test, subtest, error):
            nonlocal failed_children
            seen.append(entries.pop(id(subtest), None))
            if error is not None:
                failed_children += 1
                if not in_method:
                    self.invalid.add(item.nodeid)
            if previous is not None:
                return previous(test, subtest, error)
            if error is not None:
                exc = error[1]
                if isinstance(exc, (SystemExit, KeyboardInterrupt, pytest.exit.Exception,
                                    pytest.skip.Exception, pytest.xfail.Exception)):
                    self.invalid.add(item.nodeid)
                failures.append(exc)

        # Pytest runs the entire unittest lifecycle in its call phase. Only
        # an exception from the actual method can prove a failing test.
        calls, in_method, method_error = 0, False, None

        @contextmanager
        def running():
            nonlocal calls, in_method, method_error
            calls += 1
            in_method = True
            try:
                yield
            except BaseException as error:
                method_error = error
                raise
            finally:
                in_method = False

        def completed(value):
            # Pytest and unittest ignore return values, even a false comparison
            # or an unconsumed generator. A warning filter is not test evidence.
            if value is not None:
                self.invalid.add(item.nodeid)
            return value

        def observe(method):
            # A custom dispatcher can ignore, substitute or repeat the collected function.
            if method is not original and not (type(method) is type(original) is types.MethodType
                    and method.__func__ is original.__func__ and method.__self__ is original.__self__):
                self.invalid.add(item.nodeid)
            # Preserve binding and signature for dispatchers that inspect the method.
            bound = inspect.ismethod(method)
            function = method.__func__ if bound else method
            if inspect.iscoroutinefunction(function):
                @functools.wraps(function)
                async def observed(*args, **kwargs):
                    with running():
                        return completed(await function(*args, **kwargs))
            else:
                @functools.wraps(function)
                def observed(*args, **kwargs):
                    with running():
                        return completed(function(*args, **kwargs))
            return types.MethodType(observed, method.__self__) if bound else observed

        def call_method(method):
            return invoke(observe(method))

        def checked_failure(report):
            def checked(test, exc_info):
                nonlocal method_error
                if method_error is None or exc_info[1] is not method_error:
                    self.invalid.add(item.nodeid)
                method_error = None
                return report(test, exc_info)
            return checked

        with pytest.MonkeyPatch.context() as patch:
            if isinstance(case, unittest.TestCase):
                invoke = case._callTestMethod
                patch.setattr(case, "_callTestMethod", call_method)
                for name in ("addError", "addFailure"):
                    patch.setattr(item, name, checked_failure(getattr(item, name)))
                native_case = unittest.TestCase.subTest
                patch.setattr(unittest.TestCase, "subTest", measured_case)
                patch.setattr(item, "addSubTest", add_subtest, raising=False)
                if not hasattr(item, "failfast"):
                    patch.setattr(item, "failfast", False, raising=False)
            elif tracked:
                patch.setattr(item, "obj", observe(item.obj))
            if hasattr(pytest, "Subtests"):
                native_test = pytest.Subtests.test
                patch.setattr(pytest.Subtests, "test", measured)
            try:
                result = yield
            except BaseException as error:
                if isinstance(case, unittest.TestCase) and error is not method_error:
                    self.invalid.add(item.nodeid)
                raise
            finally:
                if tracked and (calls != 1 or isinstance(case, unittest.TestCase) and method_error is not None):
                    self.invalid.add(item.nodeid)
                if tracked:
                    self.function_errors[item.nodeid] = method_error
        if failures:
            # pytest 8 consumes one unittest exception per phase. Keep every failure in the call.
            error = BaseExceptionGroup("unittest subtests failed", failures)
            self.function_errors[item.nodeid] = error
            raise error
        return result

    def check_report(self, item, call, report):
        key = item.nodeid, call.when
        # A fixture cannot turn a runtime skip into a skipif by adding a marker after collection.
        if (require_complete and call.when == "setup" and report.skipped and call.excinfo is not None
                and call.excinfo.errisinstance(pytest.skip.Exception)
                and call.excinfo.value.msg in self.skip_reasons.get(item.nodeid, ())
                and call.excinfo.value.msg in active_skips(item)):
            self.conditional_skips.add(item.nodeid)
            return
        if not self.calls[key] and call.excinfo is not None:
            # The unittest adapter attaches exceptions here, including unexpected successes.
            self.calls[key] = True
            subjects = (getattr(item, "obj", None), getattr(item, "cls", None))
            if any(getattr(obj, "__unittest_expecting_failure__", False) for obj in subjects):
                self.invalid.add(item.nodeid)
        # A hook can hide an exception. Conversely a strict XPASS reports failure without one.
        if self.calls[key] and report.passed:
            self.false_pass = True
        if report.failed != self.calls[key] or hasattr(report, "wasxfail"):
            self.invalid.add(item.nodeid)

    def record(self, report):
        node = report.nodeid
        subtest = isinstance(report, getattr(pytest, "SubtestReport", ()))
        if not subtest:
            self.phases[report.when].add(node)
        elif self.files.get(node) in case_files:
            self.subreports[node] = self.subreports.get(node, 0) + 1
        raised = self.calls.pop((node, report.when), None)
        if raised and report.passed:
            self.false_pass = True
        if hasattr(report, "wasxfail"):
            self.invalid.add(node)
        elif report.when == "setup" and node in self.conditional_skips and report.skipped and raised:
            return
        elif report.failed and report.when == "call":
            # pytest 9 can mark a passing parent as failed when it reports a failed subtest.
            if raised:
                self.failed.add(node)
                if subtest:
                    self.subfailures.add(node)
            elif raised is None or subtest or node not in self.subfailures:
                self.invalid.add(node)
        elif not report.passed or raised is not False:
            self.invalid.add(node)

    def proven(self, code):
        if require_red and (code != 1 or self.errors):
            return False
        if self.interrupted or self.finished != code or self.selected is None or (code == 2 and not self.errors):
            return False
        self.invalid.update(node for node, phase in self.calls)
        if require_complete:
            if (self.invalid or self.errors or self.skips or self.failed or self.selected != self.files.keys()
                    or len(self.selected) + self.example_count > MAX_CASES):
                return False
            if collect_suite:
                return code == (0 if self.selected else 5) and not self.started and not any(self.phases.values())
            ran = self.selected - self.conditional_skips
            return (code == 0 and bool(ran)
                    and self.phases["setup"] == self.phases["teardown"] == self.selected
                    and self.phases["call"] == ran)
        completed = set.intersection(*self.phases.values())
        if not required:
            return not self.false_pass and bool(completed - self.invalid - self.failed)
        red = False
        for target, selector in required:
            nodes = {node for node, path in self.files.items() if covers(path, target) and matches(node, selector)}
            error = any(covers(path, target) for path in self.errors)
            if (not nodes and not error) or nodes & self.invalid or any(covers(path, target) for path in self.skips):
                return False
            if not nodes <= self.selected or code != 2 and not nodes <= completed:
                return False
            if require_each_red and not nodes & self.failed:
                return False
            if error or nodes & self.failed:
                red = True
        return red == (code != 0)

    def signature(self, path):
        # A new module may not yet exist on the base. Only that file can lack a case list.
        nodes = [node for node, file in self.files.items() if file == path]
        if not nodes and (require_red or collect_suite or path in self.errors):
            return %r
        digest = hashlib.sha256()
        for node in sorted(nodes):
            params = self.parameters.get(node, bytes(32))
            subtests = self.subtests.get(node, ())
            # A missing or unobserved row makes the comparison inconclusive.
            missing = hasattr(pytest, "SubtestReport") and self.subreports.get(node, 0) != len(subtests)
            if parents := self.enclosing_subtests.get(node):
                subtests = (*subtests, *parents)
            if missing or params is None or None in subtests:
                return %r
            if subtests:
                # Sort fixed-size digests to ignore order while retaining every occurrence.
                params = hashlib.sha256(b"subtests" + params + b"".join(sorted(subtests))).digest()
            digest.update(hashlib.sha256(node.partition("::")[2].encode("utf8", "surrogatepass")).digest())
            digest.update(params)
        return digest.digest()

results = Results()
code = int(pytest.main(sys.argv[1:], plugins=[results]))
if code == 0 or ((required or require_complete) and code in (1, 2)) or (collect_suite and code == 5):
    if not results.proven(code):
        code = %d
    elif receipt:
        with open(receipt, "r+b") as stream:
            if require_complete and not case_files:
                stream.write((len(results.selected) + results.example_count).to_bytes(4, "big"))
                for node in results.selected:
                    params = results.parameters.get(node, bytes(32))
                    identity = node.removeprefix(results.prefix)
                    digest = hashlib.sha256(identity.encode("utf8", "surrogatepass") + params).digest()
                    flag = bytes([node in results.conditional_skips])
                    stream.write(flag + digest)
                    # A docstring can gain new examples while retaining every existing check.
                    for example in results.examples.get(node, ()):
                        stream.write(flag + hashlib.sha256(b"doctest" + digest + example).digest())
            if collect_suite:
                code = 0
            for path in case_files:
                stream.write(results.signature(path))
raise SystemExit(offset + code)
""" % (MAX_SUITE_CASES, NO_COLLECTION, UNKNOWN_INPUT, UNPROVEN_CODE)
