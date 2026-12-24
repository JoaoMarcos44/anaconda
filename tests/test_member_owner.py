"""Type ownership from synthetic syntax trees, without executing the source."""
from __future__ import annotations

import pytest

from anaconda_harness._syntax import outline


SOURCES = {
    ".java": """\
class Outer {
    Outer() {}
    void top() {}
    class Inner { void child() {} }
    Runnable factory() {
        return new Runnable() { public void anonymous() {} };
    }
}
interface Contract { void required(); default void optional() {} }
record Point(int x, int y) { Point {} int total() { return x + y; } }
enum Color { RED; int rgb() { return 0; } }
""",
    ".rs": """\
struct Container<T>(T);
trait Task { fn required(&self); fn provided(&self) {} }
impl<T> Container<T> {
    fn generic(&self) { fn local() {} }
}
impl<T> Task for Container<T> {
    fn concrete(&self) {}
}
impl<T: Task> Task for T {
    fn blanket(&self) {}
}
mod pkg { pub struct Scoped; }
impl pkg::Scoped { fn qualified(&self) {} }
""",
    ".js": """\
class Surface {
    draw() {}
    handler = () => 1;
    emit = function() {};
    nested() {
        function local() {}
        const value = { inner() {}, callback: () => 1 };
        return value;
    }
}
const expr = class Labeled { inspect() {} };
const noName = class { hidden() {} };
const obj = { plain() {}, callback2: () => 1 };
""",
    ".ts": """\
abstract class Abstract {
    abstract calculate(): number;
    act(): void {}
    handler = (): void => {};
}
interface Contract { run(): void; }
function input(value: { inline(): void }): void {}
const noName = class { hidden(): void {} };
""",
    ".tsx": """\
class Panel { render() { return <div />; } }
interface Props { updated(): void; }
const obj = { outside() { return <i />; } };
""",
    ".cs": """\
interface Contract { void Required(); }
class Outer {
    public Outer() {}
    void Run() { void Local() {} }
    class Inner { void Child() {} }
}
struct Value { void Turn() {} }
record Item(int X) { int Read() => X; }
""",
    ".php": """\
<?php
interface Contract { public function required(); }
trait Feature { public function shared() {} }
class Outer {
    public function run() {}
    public function factory() {
        return new class { public function anonymous() {} };
    }
}
""",
    ".go": """\
package sample
type Box[T any] struct{}
func (b Box[T]) Value() {}
func (b *Box[T]) Pointer() {}
func (*Box[T]) Unnamed() {}
type Runner interface { Run() }
func accept(value interface { Inline() }) {}
""",
    ".kt": """\
class Screen {
    fun render() {}
    fun outer() {
        fun local() {}
    }
    class Inner {
        fun nested() {}
    }
}
object Registry {
    fun reload() {}
}
fun create() = object {
    fun anonymous() {}
}
""",
    ".swift": """\
class Screen {
    func render() {}
    func outer() { func local() {} }
    class Inner { func nested() {} }
}
struct Record {
    func update() {}
}
func top() {}
""",
    ".scala": """\
class Screen {
    def render(): Int = 1
    def outer(): Int = { def local(): Int = 1; local() }
    class Inner { def nested(): Int = 1 }
    def factory(): AnyRef = new Object { def anonymous(): Int = 1 }
}
object Registry { def reload(): Int = 1 }
trait Task { def active(): Int = 1 }
""",
    ".rb": """\
class Screen
  def render; end
  def self.refresh; end
  def Other.stray; end
  def outer
    def local; end
  end
  class Inner
    def nested; end
  end
end
module Feature
  def shared; end
  def self.singleton; end
end
class Namespace::Qualified
  def qualified; end
end
def top; end
""",
    ".cpp": """\
class Screen {
public:
    void declared();
    void render() {}
    template<typename T> T convert(T value) { return value; }
    class Inner { void nested() {} };
};
struct Record { int read() { return 1; } };
union Value { int field; void reset() { field = 0; } };
class { void anonymous() {} } instance;
void Other::detached() {}
void free_fn() {}
""",
    ".mm": """\
@interface Screen
- (void)render;
+ (void)make;
@end
@protocol Task
- (void)required;
@end
@interface Child : Parent
- (void)inherited;
@end
@implementation Screen
- (void)draw {}
@end
""",
    ".dart": """\
class Screen {
  void render() {}
  static void create() {}
}
class Other {
  int read() { return 1; }
}
void top() {}
""",
}


# Each anchor uniquely locates the identifier in the type declaration or receiver.
CASES = [
    (".java", "Outer", "method", "class Outer", "Outer"),
    (".java", "top", "method", "class Outer", "Outer"),
    (".java", "child", "method", "class Inner", "Inner"),
    (".java", "factory", "method", "class Outer", "Outer"),
    (".java", "anonymous", "method", None, None),
    (".java", "required", "method", "interface Contract", "Contract"),
    (".java", "optional", "method", "interface Contract", "Contract"),
    (".java", "Point", "method", "record Point", "Point"),
    (".java", "total", "method", "record Point", "Point"),
    (".java", "rgb", "method", "enum Color", "Color"),
    (".rs", "required", "method", "trait Task", "Task"),
    (".rs", "provided", "method", "trait Task", "Task"),
    (".rs", "generic", "method", "impl<T> Container<T>", "Container"),
    (".rs", "local", "function", None, None),
    (".rs", "concrete", "method", "impl<T> Task for Container<T>", "Container"),
    (".rs", "blanket", "method", None, None),
    (".rs", "qualified", "method", None, None),
    (".js", "draw", "method", "class Surface", "Surface"),
    (".js", "handler", "method", "class Surface", "Surface"),
    (".js", "emit", "method", "class Surface", "Surface"),
    (".js", "nested", "method", "class Surface", "Surface"),
    (".js", "local", "function", None, None),
    (".js", "inner", "method", None, None),
    (".js", "callback", "method", None, None),
    (".js", "inspect", "method", "class Labeled", "Labeled"),
    (".js", "hidden", "method", None, None),
    (".js", "plain", "method", None, None),
    (".js", "callback2", "method", None, None),
    (".ts", "calculate", "method", "class Abstract", "Abstract"),
    (".ts", "act", "method", "class Abstract", "Abstract"),
    (".ts", "handler", "method", "class Abstract", "Abstract"),
    (".ts", "run", "method", "interface Contract", "Contract"),
    (".ts", "input", "function", None, None),
    (".ts", "inline", "method", None, None),
    (".ts", "hidden", "method", None, None),
    (".tsx", "render", "method", "class Panel", "Panel"),
    (".tsx", "updated", "method", "interface Props", "Props"),
    (".tsx", "outside", "method", None, None),
    (".cs", "Required", "method", "interface Contract", "Contract"),
    (".cs", "Outer", "method", "class Outer", "Outer"),
    (".cs", "Run", "method", "class Outer", "Outer"),
    (".cs", "Local", "function", None, None),
    (".cs", "Child", "method", "class Inner", "Inner"),
    (".cs", "Turn", "method", "struct Value", "Value"),
    (".cs", "Read", "method", "record Item", "Item"),
    (".php", "required", "method", "interface Contract", "Contract"),
    (".php", "shared", "method", "trait Feature", "Feature"),
    (".php", "run", "method", "class Outer", "Outer"),
    (".php", "factory", "method", "class Outer", "Outer"),
    (".php", "anonymous", "method", None, None),
    (".go", "Value", "method", "func (b Box[T]) Value", "Box"),
    (".go", "Pointer", "method", "func (b *Box[T]) Pointer", "Box"),
    (".go", "Unnamed", "method", "func (*Box[T]) Unnamed", "Box"),
    (".go", "Run", "method", "type Runner interface", "Runner"),
    (".go", "accept", "function", None, None),
    (".go", "Inline", "method", None, None),
    (".kt", "render", "method", "class Screen", "Screen"),
    (".kt", "outer", "method", "class Screen", "Screen"),
    (".kt", "local", "function", None, None),
    (".kt", "nested", "method", "class Inner", "Inner"),
    (".kt", "reload", "method", "object Registry", "Registry"),
    (".kt", "create", "function", None, None),
    (".kt", "anonymous", "method", None, None),
    (".swift", "render", "method", "class Screen", "Screen"),
    (".swift", "outer", "method", "class Screen", "Screen"),
    (".swift", "local", "function", None, None),
    (".swift", "nested", "method", "class Inner", "Inner"),
    (".swift", "update", "method", "struct Record", "Record"),
    (".swift", "top", "function", None, None),
    (".scala", "render", "method", "class Screen", "Screen"),
    (".scala", "outer", "method", "class Screen", "Screen"),
    (".scala", "local", "function", None, None),
    (".scala", "nested", "method", "class Inner", "Inner"),
    (".scala", "factory", "method", "class Screen", "Screen"),
    (".scala", "anonymous", "method", None, None),
    (".scala", "reload", "method", "object Registry", "Registry"),
    (".scala", "active", "method", "trait Task", "Task"),
    (".rb", "render", "method", "class Screen", "Screen"),
    (".rb", "refresh", "method", "class Screen", "Screen"),
    (".rb", "stray", "method", None, None),
    (".rb", "outer", "method", "class Screen", "Screen"),
    (".rb", "local", "method", None, None),
    (".rb", "nested", "method", "class Inner", "Inner"),
    (".rb", "shared", "method", "module Feature", "Feature"),
    (".rb", "singleton", "method", "module Feature", "Feature"),
    (".rb", "qualified", "method", None, None),
    (".rb", "top", "method", None, None),
    (".cpp", "declared", "method", "class Screen", "Screen"),
    (".cpp", "render", "method", "class Screen", "Screen"),
    (".cpp", "convert", "method", "class Screen", "Screen"),
    (".cpp", "nested", "method", "class Inner", "Inner"),
    (".cpp", "read", "method", "struct Record", "Record"),
    (".cpp", "reset", "method", "union Value", "Value"),
    (".cpp", "anonymous", "method", None, None),
    (".cpp", "detached", "function", None, None),
    (".cpp", "free_fn", "function", None, None),
    (".mm", "render", "method", "@interface Screen", "Screen"),
    (".mm", "make", "method", "@interface Screen", "Screen"),
    (".mm", "required", "method", "@protocol Task", "Task"),
    (".mm", "inherited", "method", "@interface Child : Parent", "Child"),
    (".mm", "draw", "method", "@implementation Screen", "Screen"),
    (".dart", "render", "method", "class Screen", "Screen"),
    (".dart", "create", "method", "class Screen", "Screen"),
    (".dart", "read", "method", "class Other", "Other"),
    (".dart", "top", "function", None, None),
]


def _candidate(root, suffix, name):
    pending = [root]
    found = []
    while pending:
        node = pending.pop()
        candidate = outline._symbol(node, suffix, False)
        if candidate and candidate[1] == name:
            found.append((candidate[0], node))
        pending.extend(node.named_children)
    assert len(found) == 1, (suffix, name, found)
    return found[0]


@pytest.mark.parametrize(
    ("suffix", "name", "kind", "anchor", "token"),
    CASES,
    ids=[f"{suffix}:{name}" for suffix, name, *_ in CASES],
)
def test_member_owner_returns_exact_declaring_identifier(suffix, name, kind, anchor, token):
    pytest.importorskip("tree_sitter")
    module, entry = outline._GRAMMARS[suffix]
    pytest.importorskip(f"{module}.bindings.{entry}" if suffix in outline._BUNDLED else module)
    source = SOURCES[suffix].encode("utf-8")
    root, source = outline._parse(suffix, source)
    candidate_kind, node = _candidate(root, suffix, name)
    assert candidate_kind == kind

    from anaconda_harness._syntax.member_owner import member_owner

    actual = member_owner(node, suffix)
    if anchor is None:
        assert actual is None
        return

    anchor_bytes, token_bytes = anchor.encode(), token.encode()
    assert source.count(anchor_bytes) == 1
    start = source.index(anchor_bytes) + anchor_bytes.index(token_bytes)
    expected = root.descendant_for_byte_range(start, start + len(token_bytes))
    assert expected.type in {"identifier", "type_identifier", "name", "simple_identifier", "constant"}
    assert actual == expected


def test_unknown_grammar_does_not_guess_an_owner():
    pytest.importorskip("tree_sitter")
    pytest.importorskip("tree_sitter_java")
    root, _ = outline._parse(".java", SOURCES[".java"].encode())
    _, node = _candidate(root, ".java", "top")

    from anaconda_harness._syntax.member_owner import member_owner

    assert member_owner(node, ".unknown") is None
