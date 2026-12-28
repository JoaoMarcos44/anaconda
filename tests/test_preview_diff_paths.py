"""Git path names remain intact in the temporary patch preview."""
import json
from types import SimpleNamespace

import pytest

from anaconda_harness import live_code, patch_ui, theme


HEADER = {"justificativa": "Update files.", "arquivos_tocados": ["cart.py"],
          "testes_novos": [], "riscos": []}
FIRST = ("diff --git a/cart.py b/cart.py\n--- a/cart.py\n+++ b/cart.py\n"
         "@@ -1 +1 @@\n-old\n+new\n")
PATH = "pacote b/pkg/newmod.py"


class Waiting:
    active = True
    m = theme.Mode(rich=True, color=False)

    def __init__(self):
        self.frame = []

    def preview(self, fragments):
        self.frame = list(fragments)

    def defer_preview(self, build):
        if build is not None:
            result = build()
            if result is not None:
                self.preview(result)


def text(waiting):
    return "".join(value for _, value in waiting.frame)


def response(diff, path=PATH):
    return json.dumps({**HEADER, "arquivos_tocados": ["cart.py", path], "patch": diff})


def partial(diff, path=PATH):
    header = {**HEADER, "arquivos_tocados": ["cart.py", path]}
    return json.dumps(header) + "\n<<<PATCH\n" + diff + "unfinished"


def heading(path=PATH):
    return f"diff --git a/{path} b/{path}\n"


@pytest.mark.parametrize("markers", [False, True])
@pytest.mark.parametrize("path", [PATH, "pkg/simple.py"])
def test_second_file_replaces_previous_draft(monkeypatch, markers, path):
    clock = SimpleNamespace(now=1.0)
    monkeypatch.setattr(live_code, "time", SimpleNamespace(monotonic=lambda: clock.now))
    waiting = Waiting()
    section = heading(path) + (f"--- a/{path}\n+++ b/{path}\n" if markers else "")
    with live_code.showing(waiting, patch=True) as preview:
        preview.update(response(FIRST))
        assert "cart.py" in text(waiting)
        clock.now += 1
        preview.update(partial(FIRST + section, path), complete=False)
        assert path in text(waiting)
        assert "cart.py" not in text(waiting) and "+new" not in text(waiting)


def test_first_file_with_space_b_keeps_its_original_source(monkeypatch):
    monkeypatch.setattr(live_code, "time", SimpleNamespace(monotonic=lambda: 1.0))
    waiting = Waiting()
    with live_code.showing(waiting, patch=True, source=(PATH, ((7, "original = 1"),))) as preview:
        original = text(waiting)
        preview.update(partial(heading() + f"--- a/{PATH}\n+++ b/{PATH}\n"), complete=False)
        assert text(waiting) == original
        assert PATH in original and "original = 1" in original and "Current code" in original


@pytest.mark.parametrize("mode,index,label", [
    ("new file", "0000000..e69de29", "New file"),
    ("deleted file", "e69de29..0000000", "File removal"),
])
@pytest.mark.parametrize("path", [PATH, "pkg/simple.py"])
def test_empty_file_metadata_keeps_complete_path(mode, index, label, path):
    waiting = Waiting()
    section = heading(path) + f"{mode} mode 100644\nindex {index}\n"
    with live_code.showing(waiting, patch=True) as preview:
        preview.update(response(FIRST + section, path))
        assert path in text(waiting) and label in text(waiting)
        assert "cart.py" not in text(waiting)
        assert ("class:title", path) in waiting.frame


@pytest.mark.parametrize("extra", [
    "",
    "new file mode 100644\nindex 0000000..e69de29\n",
    "--- a/pkg/a.py\n+++ b/pkg/a.py\n@@ -1 +1 @@\n-old\n+new\n",
])
def test_inconsistent_header_does_not_display_a_file(extra):
    waiting = Waiting()
    malformed = "diff --git a/pkg/a.py b/pkg/b.py\n" + extra
    with live_code.showing(waiting, patch=True) as preview:
        preview.update(response(FIRST))
        assert "cart.py" in text(waiting)
        preview.update(response(FIRST + malformed))
        assert text(waiting) == ""


@pytest.mark.parametrize("header", [
    "diff --git a/pkg/a.py b/pkg/b.py",
    "diff --git a/pkg/a.py b/pkg/a.py trailing",
    "diff --git a/ b/",
])
def test_invalid_header_is_not_used_as_fallback_path(header):
    assert patch_ui._diff_path([header], [""]) == ""


@pytest.mark.parametrize("markers", [
    "--- a/other.py\n",
    f"--- a/{PATH}\n+++ b/other.py\n",
    "--- a/other.py\n+++ b/other.py\n",
])
@pytest.mark.parametrize("hunk", ["", "@@ -1 +1 @@\n-before\n+after\n"])
def test_inconsistent_file_markers_never_label_code_as_a_different_file(markers, hunk):
    waiting = Waiting()
    with live_code.showing(waiting, patch=True) as preview:
        preview.update(response(FIRST))
        assert "cart.py" in text(waiting)
        preview.update(response(FIRST + heading() + markers + hunk))
        assert text(waiting) == ""


@pytest.mark.parametrize("before, after", [
    (f"a/{PATH}", f"b/{PATH}"), ("/dev/null", f"b/{PATH}"), (f"a/{PATH}", "/dev/null"),
])
def test_matching_markers_with_spaces_keep_the_expected_path(before, after):
    waiting = Waiting()
    if before == "/dev/null":
        mode, lines = "new file mode 100644\n", "@@ -0,0 +1 @@\n+after\n"
    elif after == "/dev/null":
        mode, lines = "deleted file mode 100644\n", "@@ -1 +0,0 @@\n-before\n"
    else:
        mode, lines = "", "@@ -1 +1 @@\n-before\n+after\n"
    section = heading() + mode + f"--- {before}\n+++ {after}\n" + lines
    with live_code.showing(waiting, patch=True) as preview:
        preview.update(response(FIRST + section.replace("\n", "\r\n")))
        assert ("class:title", PATH) in waiting.frame
        assert ("-before" in text(waiting)) == (before != "/dev/null")
        assert ("+after" in text(waiting)) == (after != "/dev/null")


@pytest.mark.parametrize("metadata", [
    "new file mode 100644\n--- a/{0}\n+++ b/{0}\n",
    "deleted file mode 100755\n--- a/{0}\n+++ b/{0}\n",
    "new file mode 100644\ndeleted file mode 100644\n",
    "--- /dev/null\n+++ /dev/null\n",
    "--- /dev/null\n+++ b/{0}\n",
    "+++ b/{0}\n--- a/{0}\n",
    "--- a/{0}\n+++ b/{0}\n--- a/{0}\n+++ b/{0}\n",
])
def test_conflicting_file_operations_clear_the_preview(metadata):
    waiting = Waiting()
    diff = heading() + metadata.format(PATH) + "@@ -1 +1 @@\n-before\n+after\n"
    with live_code.showing(waiting, patch=True) as preview:
        preview.update(response(FIRST))
        assert "cart.py" in text(waiting)
        preview.update(response(FIRST + diff))
        assert text(waiting) == ""


@pytest.mark.parametrize("trailer", [
    "--- a/other.py\n",
    "--- a/other.py\n+++ b/other.py\n",
    "--- a/other.py\n+++ b/other.py\n@@ -1 +1 @@\n-old\n+new\n",
    "+++ b/other.py\n",
])
def test_file_markers_after_a_finished_hunk_cannot_start_an_unlabeled_file(trailer):
    waiting = Waiting()
    diff = heading() + f"--- a/{PATH}\n+++ b/{PATH}\n@@ -4 +5 @@\n-old\n+new\n"
    with live_code.showing(waiting, patch=True) as preview:
        preview.update(response(diff + trailer))
        assert text(waiting) == ""


@pytest.mark.parametrize("partial_header", [
    "--- a/{0}\n",
    "index 1234567..7654321 100644\n--- a/{0}\n",
    "new file mode 100644\n--- /dev/null\n",
    "deleted file mode 100755\n--- a/{0}\n",
])
def test_matching_first_marker_keeps_the_path_during_streaming(partial_header):
    waiting = Waiting()
    with live_code.showing(waiting, patch=True) as preview:
        preview.update(partial(FIRST + heading() + partial_header.format(PATH)), complete=False)
        assert PATH in text(waiting) and "cart.py" not in text(waiting)


def test_header_like_code_inside_a_hunk_is_still_rendered_as_code():
    waiting = Waiting()
    section = heading() + f"--- a/{PATH}\n+++ b/{PATH}\n@@ -4 +9 @@\n--- a/other.py\n+++ b/other.py\n"
    with live_code.showing(waiting, patch=True) as preview:
        preview.update(response(FIRST + section))
        assert ("class:title", PATH) in waiting.frame
        assert ("class:diff.del", "--- a/other.py") in waiting.frame
        assert ("class:diff.add", "+++ b/other.py") in waiting.frame


@pytest.mark.parametrize("path", ["pkg/simple.py", PATH, "a b/c b/final.py"])
def test_consistent_header_is_used_as_fallback_path(path):
    assert patch_ui._diff_path([heading(path).rstrip("\n")], [""]) == path
