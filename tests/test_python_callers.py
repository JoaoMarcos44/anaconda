"""A caller search covers the whole scope and links only calls whose target is proven."""
import pytest

from anaconda_harness import cli, python_callers, retrieval, scope_lookup, snapshot, terminal
from anaconda_harness.experiment_data import fixture_repository

PRICE = "def total(): return 17\n"


def callers(tmp_path, files, query="callers:total", scope="."):
    repo = tmp_path / "repo"
    fixture_repository(repo, files, "Callers [skip ci]")
    return retrieval.search_index(snapshot.inventory(repo, scope), query)


def sites(report):
    return [(hit["path"], hit["start_line"]) for hit in report["results"]]


def filler(count=snapshot.MAX_FILES * 2):
    return {f"app/a{n:03}.py": f"def unrelated_{n}(): return {n}\n" for n in range(count)}


@pytest.fixture(params=["one capture", "whole scope"])
def around(request):
    """The same answer whether or not one capture could hold the scope."""
    return {} if request.param == "one capture" else filler()


@pytest.mark.parametrize("source, lines", [
    ("class Cart:\n    def pay(self): return total()\n", [3]),
    ("class Cart:\n    @staticmethod\n    async def pay(): return total()\n", [4]),
    ("def outer():\n    def inner(): return total()\n    return inner\n", [3]),
    ("def outer():\n    class Local:\n        def pay(self): return total()\n    return Local\n", [4]),
    ("pay = lambda: total()\n", [2]),
    ("def pay(): return sorted([], key=lambda x: total())\n", [2]),
    ("VALUE = total()\n", [2]),
    ("if __name__ == '__main__':\n    total()\n", [3]),
    ("class Cart:\n    value = total()\n", [3]),
    ("@total()\ndef pay(): pass\n", [2]),
    ("class Cart:\n    @total()\n    def pay(self): pass\n", [3]),
    ("def pay(value=total()): pass\n", [2]),
    ("class Cart(total()): pass\n", [2]),
])
def test_finds_a_call_in_every_kind_of_body(tmp_path, around, source, lines):
    report = callers(tmp_path, {**around, "app/price.py": PRICE, "app/z.py": "from .price import total\n" + source})
    assert sites(report) == [("app/z.py", line) for line in lines]
    assert report["coverage"]["unresolved_calls"] == 0


@pytest.mark.parametrize("source", [
    # The name belongs to the function around the call.
    "from .price import total\ndef outer(total):\n    def inner(): return total()\n    return inner\n",
    "from .price import total\ndef outer(total):\n    return lambda: total()\n",
    "from .price import total\ndef outer():\n    total = print\n    class Local:\n        def pay(self): return total()\n",
    # A class body sees its own names. Python renames a private name.
    "from .price import total\nclass Cart:\n    def total(self): pass\n    value = total(None)\n",
    "from .price import total\nclass Cart:\n    total = print\n    value = total()\n",
    "from .price import total as __total\nclass Cart:\n    def pay(self): return __total()\n",
    # The enclosing function replaced the member through another name.
    "from . import price\ndef outer():\n    other = price\n    other.total = print\n    def inner(): return price.total()\n",
    # Not every import in a branch leads to the same function.
    "def pay():\n    try:\n        from .price import total\n    except ImportError:\n        total = print\n    return total()\n",
    "def pay(flag):\n    if flag:\n        from .price import total\n    else:\n        from .other import total\n    return total()\n",
    "def pay(total=None):\n    if total is None:\n        from .price import total\n    return total()\n",
    "def pay():\n    if True:\n        from . import price\n    price.total = print\n    return price.total()\n",
    "def pay():\n    global total\n    if True:\n        from .price import total\n    return total()\n",
    "def pay(items):\n    if items:\n        from .price import total\n    return [total() for total in items]\n",
    ("def outer(flag):\n    if flag:\n        from .price import total\n"
     "    def inner(items): return [total() for total in items]\n    return inner\n"),
    # A method of an unknown object.
    "def pay(cart): return cart.total()\n",
])
def test_leaves_a_call_without_a_proven_target_unlinked(tmp_path, around, source):
    report = callers(tmp_path, {**around, "app/price.py": PRICE, "app/other.py": "def total(): return 1\n",
                                "app/z.py": source}, "callers:total@app/price.py")
    assert not report["results"]
    assert report["coverage"]["matched_functions"] == 1
    assert report["coverage"]["unresolved_calls"] + report["coverage"]["unrelated_calls"] > 0


@pytest.mark.parametrize("source, line", [
    ("def pay(flag):\n    if flag:\n        from .price import total\n        return total()\n", 4),
    ("def pay():\n    try:\n        from .price import total as t\n    finally:\n        pass\n    return t()\n", 6),
    ("def pay(flag):\n    if flag:\n        from . import price\n        return price.total()\n", 4),
    ("def pay(flag):\n    if flag:\n        from .price import total\n    else:\n        from .price import total\n    return total()\n", 6),
    ("def outer():\n    from .price import total\n    def inner(): return total()\n    return inner\n", 3),
])
def test_follows_an_import_that_is_the_only_binding_of_its_name(tmp_path, around, source, line):
    report = callers(tmp_path, {**around, "app/price.py": PRICE, "app/z.py": source})
    assert sites(report) == [("app/z.py", line)]


def test_a_forwarded_name_leads_to_callers_that_never_write_the_original(tmp_path, around):
    report = callers(tmp_path, {
        **around, "app/price.py": PRICE, "app/__init__.py": "from .price import total as charge\n",
        "app/y.py": "import app\ndef pay(): return app.charge()\n", "app/z.py": "from app import charge\ndef pay(): return charge()\n"})
    assert sites(report) == [("app/y.py", 2), ("app/z.py", 2)]


def test_a_large_scope_reports_every_python_file_as_searched(tmp_path):
    files = filler() | {"app/price.py": PRICE, "app/z.py": "from .price import total\ndef pay(): return total()\n",
                        "web/page.ts": "export const total = 1\n"}
    report = callers(tmp_path, files)
    coverage = report["coverage"]
    assert sites(report) == [("app/z.py", 2)]
    assert coverage["read_files"] == coverage["eligible_files"] == coverage["searchable_files"] == len(files) - 1
    assert coverage["unread_files"] == 0 and coverage["python_parsed"] == 2
    assert not coverage["skipped"].get("file_limit") and not coverage["skipped"].get("total_size")


def test_a_large_scope_keeps_policy_privacy_and_syntax_limits(tmp_path):
    use = "from .price import total\ndef pay(): return total()\n"
    repo = tmp_path / "repo"
    fixture_repository(repo, filler() | {
        "app/price.py": PRICE, "app/z.py": use, "app/denied.py": use, "app/broken.py": use + "if:\n",
        "app/private.py": use + "private_token = 'synthetic-sensitive-value'\n"}, "Limits [skip ci]")
    index = snapshot.inventory(repo, ".", permits=lambda path: path != "app/denied.py")
    report = retrieval.search_index(index, "callers:total")
    assert sites(report) == [("app/z.py", 2)]
    assert report["coverage"]["withheld_files"] == report["coverage"]["python_syntax_errors"] == 1
    assert "private.py" not in str(report) and "denied.py" not in str(report)


def test_the_console_says_when_privacy_withheld_a_possible_caller(tmp_path, capsys):
    repo = tmp_path / "repo"
    fixture_repository(repo, filler() | {
        "app/price.py": PRICE, "app/z.py": "from .price import total\nprivate_token = 'synthetic-sensitive-value'\ntotal()\n",
    }, "Withheld [skip ci]")
    terminal.Session(repo=repo, scope=".", data_dir=tmp_path / "profile").execute("/search callers:total")
    out = " ".join(capsys.readouterr().out.split())
    assert "privacy checks withheld 1 file" in out


def test_a_file_above_the_capture_limit_is_searched_too(tmp_path):
    padding = "".join(f"VALUE_{n} = {n}\n" for n in range(4000))
    assert len(padding) > snapshot.MAX_FILE_BYTES
    report = callers(tmp_path, filler() | {
        "app/price.py": PRICE, "app/z.py": "from .price import total\n" + padding + "def pay(): return total()\n"})
    assert sites(report) == [("app/z.py", 4002)]
    assert "file_size" not in report["coverage"]["skipped"]


def test_a_normalized_name_is_found_in_a_large_scope(tmp_path):
    report = callers(tmp_path, filler() | {"app/price.py": "def K(): return 1\n",
                                           "app/z.py": "from .price import \u212a\ndef pay(): return \u212a()\n"}, "callers:K")
    assert sites(report) == [("app/z.py", 2)]


def test_a_prefix_covers_the_whole_scope(tmp_path):
    report = callers(tmp_path, filler() | {
        "app/price.py": "def tax_low(): return 1\ndef tax_high(): return 2\n",
        "app/z.py": "from .price import tax_low, tax_high\ndef pay(): return tax_low()\ndef owe(): return tax_high()\n"},
        "callers:tax_*")
    assert sites(report) == [("app/z.py", 2), ("app/z.py", 3)]


@pytest.mark.parametrize("change", ["too large", "out of time"])
def test_one_capture_still_answers_when_the_scan_cannot_finish(tmp_path, monkeypatch, change):
    if change == "too large":
        monkeypatch.setattr(scope_lookup, "_scannable", lambda entries: False)
    else:
        monkeypatch.setattr(python_callers, "MAX_SECONDS", -1)
    files = filler() | {"app/a_price.py": PRICE, "app/a_z.py": "from .a_price import total\ndef pay(): return total()\n"}
    report = callers(tmp_path, files)
    assert report["coverage"]["unread_files"] > 0 or report["coverage"]["read_files"] < len(files)
    assert report["coverage"]["skipped"]["file_limit"] > 0


def test_a_batch_only_answers_for_its_own_files(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, filler() | {"app/price.py": PRICE, "app/z.py": "from .price import total\ntotal()\n"},
                       "Batches [skip ci]")
    index = snapshot.inventory(repo, ".")
    count = index.for_batch(1).source_batch["count"]
    read = sum(retrieval.search_index(index.for_batch(n), "callers:total")["coverage"]["read_files"]
               for n in range(1, count + 1))
    assert count > 1 and read == len(index.entries)


def test_a_caller_search_writes_nothing(tmp_path, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, filler() | {"app/price.py": PRICE, "app/z.py": "from .price import total\ntotal()\n"},
                       "Local [skip ci]")
    assert cli.main(["search", "callers:total", "--repo", str(repo), "--scope", "app", "--ledger-dir", str(profile)]) == 0
    assert "app/z.py:2" in capsys.readouterr().out
    assert not profile.exists()
