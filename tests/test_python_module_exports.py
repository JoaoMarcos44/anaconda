"""A public module can keep forwarding names after a source split."""
from collections import Counter

import pytest

from anaconda_harness import python_calls
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_calls import call_destinations
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.snapshot import inventory


IMPLEMENTATION = "shop/pricing.py"
PUBLIC = "shop/api.py"
CLIENT = "shop/cart.py"
QUESTION = "Explain total() in shop/pricing.py for `checkout`"
FORWARD = "from .pricing import total as charge\n"
CLIENT_CODE = "from shop.api import charge as fee\ndef checkout(): return fee()\n"


def project(root, public, client=CLIENT_CODE, **extra):
    repo = root / "repo"
    files = {
        IMPLEMENTATION: "def total(): return 17\n", "shop/other.py": "def total(): return 55\n",
        PUBLIC: public, CLIENT: client, **extra,
    }
    commit = fixture_repository(repo, files, "Public interface fixture [skip ci]")
    return GitScope(repo, ".", root / "profile"), commit, files


def selected(preview, files):
    """An unabridged source uses None instead of listing every line."""
    return {path: tuple(range(1, len(files[path].splitlines()) + 1)) if rows is None else rows
            for path, rows in preview.lines_by_path}


def check(project_data, proof):
    scope, commit, files = project_data
    line = len(files[CLIENT].splitlines())
    queries = {q: q for q in ("checkout", "calls:checkout", "callers:total")}
    links = call_destinations(inventory(scope.location, "."), commit, len(files), CLIENT, line, queries)
    for targets in links.values():
        assert ((IMPLEMENTATION, 1) in targets) == bool(proof)
        assert not any(path == PUBLIC for path, _ in targets)
    chat = Conversation()
    full = chat.preview(QUESTION, ChatSettings(budget=3200), scope)
    expected = {IMPLEMENTATION: (1,)}
    if proof:
        expected.update({PUBLIC: proof, CLIENT: tuple(range(1, line + 1))})
        tight = chat.preview(QUESTION, ChatSettings(budget=full.prompt_bytes - 1), scope)
        assert selected(tight, files) == {IMPLEMENTATION: (1,)}
    assert full.commit == commit and selected(full, files) == expected


@pytest.mark.parametrize("client", [
    CLIENT_CODE,
    "import shop.api as prices\ndef checkout(): return prices.charge()\n",
    "def checkout():\n    from .api import charge\n    return charge()\n",
    "def checkout():\n    from . import api\n    local = api.charge\n    return local()\n",
])
def test_module_forwarding_keeps_only_the_matching_name_and_both_imports(tmp_path, client):
    public = "from .pricing import (\n    total as spare,\n    total as charge,\n)\nVERSION = 2\n"
    check(project(tmp_path, public, client), (1, 3, 4))


@pytest.mark.parametrize("public, proof", [
    ("from . import pricing as p\ncharge = p.total\np.total = None\n", (1, 2)),
    ("from . import pricing as p\np.total = None\ncharge = p.total\n", ()),
    ("from .other import total as charge\n", ()),
    (FORWARD + "if enabled: charge = None\n", ()),
    (FORWARD + "from .other import *\n", ()),
    (FORWARD + "from .other import total as charge\n", ()),
    (FORWARD + "import shop.api as api\napi.charge = None\n", ()),
    ("from .inner import charge\n", ()),
    ("from .cart import fee as charge\n", ()),
])
def test_module_export_requires_one_stable_step_from_the_definition(tmp_path, public, proof):
    check(project(tmp_path, public, **{"shop/inner.py": FORWARD}), proof)


def test_public_module_cannot_override_an_ambiguous_path(tmp_path):
    check(project(tmp_path, FORWARD, **{"src/shop/api.py": "from .other import total as charge\n"}), ())


@pytest.mark.parametrize("count", [15, 16])
def test_public_and_client_assignments_share_the_proof_limit(tmp_path, count):
    steps = "".join(f"f{i+1} = f{i}\n" for i in range(count))
    public = "from .pricing import total as f0\n" + steps
    client = f"from .api import f{count} as use\ndef checkout():\n    call = use\n    return call()\n"
    check(project(tmp_path, public, client), tuple(range(1, count + 2)) if count == 15 else ())


def test_two_callers_share_the_public_map_and_leave_unrelated_modules_alone(tmp_path, monkeypatch):
    public = FORWARD + "from .pricing import total as price\n"
    client = ("from .api import charge, price\ndef checkout(): return charge()\n"
              "def invoice(): return price()\n")
    scope, _, files = project(tmp_path, public, client, **{f"shop/spare{i}.py": FORWARD for i in range(12)})
    counts = Counter()
    original = python_calls._module_bindings

    def record(path, *args):
        counts[path] += 1
        return original(path, *args)

    monkeypatch.setattr(python_calls, "_module_bindings", record)
    preview = Conversation().preview(QUESTION + " and `invoice`", ChatSettings(budget=4000), scope)
    assert selected(preview, files) == {IMPLEMENTATION: (1,), PUBLIC: (1, 2), CLIENT: (1, 2, 3)}
    assert counts == {PUBLIC: 1, CLIENT: 1}


@pytest.mark.parametrize("local", [False, True], ids=["global", "local"])
@pytest.mark.parametrize("load", ["import shop.api", "from .api import VERSION", "from . import api as menu"])
@pytest.mark.parametrize("first", [True, False], ids=["captured", "already-changed"])
def test_forwarding_observes_the_original_member_at_module_load(tmp_path, load, first, local):
    public = FORWARD + "VERSION = 1\n"
    change = "rates.total = replacement"
    steps = [load, change] if first else [change, load]
    steps += ["from .api import charge"]
    client = "from . import pricing as rates\n"
    if local:
        client += "def checkout():\n" + "".join("    " + statement + "\n" for statement in steps)
    else:
        client += "\n".join(steps) + "\ndef checkout():\n"
    client += "    return charge()\n"
    scope, commit, files = project(tmp_path, public, client)
    queries = {q: q for q in ("checkout", "calls:checkout", "callers:total")}
    links = call_destinations(inventory(scope.location, "."), commit, len(files), CLIENT, 6, queries)
    for targets in links.values():
        assert ((IMPLEMENTATION, 1) in targets) is first
    preview = Conversation().preview(QUESTION, ChatSettings(budget=3200), scope)
    evidence = selected(preview, files)
    assert (CLIENT in evidence) is first and (PUBLIC in evidence) is first
    if first:
        assert evidence[PUBLIC] == (1,)
        assert evidence[CLIENT] == ((2, 3, 5, 6) if local else (2, 4, 5, 6))
