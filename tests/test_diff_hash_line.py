"""The hashes that Git writes in a diff are not personal data. One in 25 of them, by chance, had the digits of a card number."""
from __future__ import annotations

import hashlib

import pytest

from anaconda_harness import implementation, patch_prompt
from tests.test_implementation import FILES, console, environment as environment, git, response, unique_patch

HEADER = "diff --git a/{0} b/{0}\n{1}index {2} 100644\n--- a/{0}\n+++ b/{0}\n@@ -1 +1 @@\n-x = 1\n+x = {3}\n"
CARD = "4111 1111 1111 1111"


@pytest.mark.parametrize("hashes", ["0fddde6..0360159", "1234567..7654321", "0000000..1111111", "e69de29..1234567", "1" * 40 + ".." + "2" * 40, "abc1234..def5678"])
@pytest.mark.parametrize("extra", ["", "old mode 100644\nnew mode 100755\n", "similarity index 90%\nrename from b.py\nrename to a.py\n"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_the_hash_of_the_header_is_not_checked_as_a_number(hashes, extra, newline):
    diff = HEADER.format("a.py", extra, hashes, 2).replace("\n", newline)
    assert not patch_prompt.sensitive_diff(diff)
    assert not patch_prompt.sensitive_diff(diff + diff.replace("a.py", "b.py"))


def test_no_random_hash_refuses_a_proposal():
    refused = 0
    for number in range(400):
        before, after = (hashlib.sha1(f"{number} {side}".encode()).hexdigest()[:7] for side in "ab")
        refused += patch_prompt.sensitive_diff(HEADER.format("a.py", "", f"{before}..{after}", 2))
    assert refused == 0


@pytest.mark.parametrize("diff", [
    HEADER.format("a.py", "", "0fddde6..0360159", f'"{CARD}"'),
    HEADER.format("a.py", "", f"0fddde6..0360159 {CARD}", 2),
    HEADER.format("a.py", f"index {CARD}\n", "0fddde6..0360159", 2),
    HEADER.format("a.py", "", "0fddde6..0360159", "2\n index 0fddde6..0360159 100644"),
    "index 0fddde6..0360159 100644\n", f"senha: {'caixa' + 'azul'}\nindex 0fddde6..0360159 100644\n",
])
def test_the_same_digits_anywhere_else_are_still_checked(diff):
    assert patch_prompt.sensitive_diff(diff)


def test_a_proposal_with_such_a_hash_is_applied(environment):
    repo, profile = environment
    text = FILES["calc.py"].replace("a - b", "a + b")
    diff = ("diff --git a/calc.py b/calc.py\nindex 1234567..7654321 100644\n--- a/calc.py\n+++ b/calc.py\n"
            "@@ -1,2 +1,2 @@\n def soma(a, b):\n-    return a - b\n+    return a + b\n"
            "diff --git a/tests/test_nova.py b/tests/test_nova.py\nnew file mode 100644\nindex 0000000..1111111\n--- /dev/null\n+++ b/tests/test_nova.py\n"
            "@@ -0,0 +1,5 @@\n+from calc import soma\n+\n+\n+def test_nova():\n+    assert soma(2, 3) == 5\n")
    console(repo, profile, ["/implementar corrigir a soma", "sim", "/sair"], text=response(diff))
    record = unique_patch(profile)
    assert record["estado"] == "VALIDADO", record["motivo"] if "motivo" in record else record
    assert implementation.apply(profile, repo, record["id"])["estado"] == "APLICADO"
    assert (repo / "calc.py").read_text("utf-8") == text and git(repo, "status", "--short", "calc.py").strip() == "M calc.py"
