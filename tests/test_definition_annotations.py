"""The attributes and annotations of a function go with it. `[Authorize]` can be the reason a question is asked."""
import pytest

from anaconda_harness import question_focus
from anaconda_harness.chat_context import ChatSettings, GitScope
from anaconda_harness.conversation import Conversation
from anaconda_harness.experiment_data import fixture_repository

# suffix: (declaration with two attributes, another file that calls it)
SOURCES = {
    ".cs": ('class Api\n{\n    int Other() { return 1; }\n\n    [Authorize(Roles = "admin")]\n    [HttpPost]\n'
            "    public int Remove(int id)\n    {\n        return id;\n    }\n}\n",
            "class Use { int Go(Api a) { return a.Remove(1); } }\n"),
    ".php": ('<?php\nclass Api\n{\n    #[Route("/x", methods: ["POST"])]\n    #[IsGranted("ADMIN")]\n'
             "    public function Remove($id)\n    {\n        return $id;\n    }\n}\n",
             "<?php\nfunction go($a)\n{\n    return $a->Remove(1);\n}\n"),
    ".kt": ('class Api {\n    @Throws(\n        IOException::class,\n    )\n    @PreAuthorize("admin")\n'
            "    fun Remove(id: Int): Int {\n        return id\n    }\n}\n",
            "fun go(a: Api): Int {\n    return a.Remove(1)\n}\n"),
    ".swift": ("class Api {\n    @available(iOS 13, *)\n    @discardableResult\n    func Remove(id: Int) -> Int {\n"
               "        return id\n    }\n}\n", "func go(a: Api) -> Int {\n    return a.Remove(id: 1)\n}\n"),
    ".java": ('class Api {\n    @Transactional\n    @PreAuthorize("admin")\n    int Remove(int id) {\n        return id;\n'
              "    }\n}\n", "class Use {\n    int go(Api a) {\n        return a.Remove(1);\n    }\n}\n"),
    ".rs": ("pub fn other() -> u32 { 1 }\n\n#[inline]\n#[must_use]\npub fn Remove(id: u32) -> u32 {\n    id\n}\n",
            "use crate::api::Remove;\n\npub fn go() -> u32 {\n    Remove(1)\n}\n"),
    ".ts": ('export class Api {\n  @Roles("admin")\n  @Post()\n  Remove(id: number) {\n    return id;\n  }\n}\n',
            'import { Api } from "./Api";\n\nexport function go(a: Api) {\n  return a.Remove(1);\n}\n'),
}


def attributes(source):
    """The lines from the first attribute to the declaration."""
    lines = source.split("\n")
    name = next(n for n, line in enumerate(lines, 1) if "Remove(" in line)
    first = next(n for n, line in enumerate(lines, 1) if line.strip().startswith(("[", "#[", "@")))
    assert first < name
    return first, name


@pytest.mark.parametrize("suffix", SOURCES)
def test_a_function_knows_where_its_attributes_start(suffix):
    source = SOURCES[suffix][0]
    found, = (d for d in question_focus.definitions(f"src/Api{suffix}", source) if d.leaf == "Remove")
    assert (found.start, found.first) == attributes(source)


@pytest.mark.parametrize("question", ["Explain `{name}` in `src/{file}`", "why does `Remove` fail?", "Who calls `Remove`?"])
@pytest.mark.parametrize("suffix", SOURCES)
def test_a_question_about_a_function_shows_its_attributes(tmp_path, suffix, question):
    source, use = SOURCES[suffix]
    name = "Api.Remove" if suffix == ".ts" else "Remove"  # a TypeScript file cited with a bare method goes whole
    comment = "# " if suffix == ".php" else "// "
    padding = "".join(f"{comment}filler {n} {'x' * 40}\n" for n in range(150))  # so the file does not go whole
    fixture_repository(tmp_path / "repo", {f"src/Api{suffix}": source + padding, f"src/Use{suffix}": use}, "annotated")
    preview = Conversation().preview(question.format(file=f"Api{suffix}", name=name), ChatSettings(budget=200_000),
                                     GitScope(tmp_path / "repo", ".", tmp_path / "profile"))
    shown = dict(preview.lines_by_path)[f"src/Api{suffix}"]
    first, declared = attributes(source)
    assert shown is not None and len(shown) < 20
    code = [n for n in range(first, declared + 1) if source.split("\n")[n - 1].strip(" )")]
    assert set(code) <= set(shown)


@pytest.mark.parametrize("path,source,expected", [
    # A comment or a blank line does not end the attributes. A field, an array and a file attribute are not one.
    ("a.cs", '[assembly: X("a")]\nclass A {\n  [Old] int f = g(1);\n  [B]\n  /// doc\n\n  [C, D("s")] [E]\n'
             "  public int R() { return 1; }\n  int[] z = {1};\n  public int S() { return z[0]; }\n}\n", {"A.R": 4, "A.S": 10}),
    ("b.php", "<?php\n#[A]\n// note\nfunction r() {}\n# [old]\nfunction s() {}\n$a = [\n];\nfunction t() {}\n",
     {"r": 2, "s": 6, "t": 9}),
    ("c.kt", '@file:JvmName("X")\nfun r() = 1\nval x = f(1)\nfun s() = 2\n@A @get:B\nfun t() = 3\n', {"r": 2, "s": 4, "t": 5}),
    ("d.rs", "#![allow(dead_code)]\nfn r() {}\n#[cfg(\n    test\n)]\nfn s() {}\n", {"r": 2, "s": 3}),
    ("e.ts", "class A {\n  @Input() x = f(1);\n  r() { return 1; }\n  y = [1]\n  s() { return 2; }\n}\n", {"A.r": 3, "A.s": 5}),
    ("F.java", 'class F {\n  @Value("x")\n  int v = g(1);\n  int r() { return 1; }\n}\n', {"F.r": 4}),
])
def test_only_the_attributes_of_the_function_are_taken(path, source, expected):
    assert {d.name: d.start for d in question_focus.definitions(path, source)} == expected
