import com.sun.source.tree.ClassTree;
import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.IdentifierTree;
import com.sun.source.tree.ImportTree;
import com.sun.source.tree.LambdaExpressionTree;
import com.sun.source.tree.LiteralTree;
import com.sun.source.tree.MemberSelectTree;
import com.sun.source.tree.MethodInvocationTree;
import com.sun.source.tree.MethodTree;
import com.sun.source.tree.ReturnTree;
import com.sun.source.tree.Tree;
import com.sun.source.tree.VariableTree;
import com.sun.source.util.JavacTask;
import com.sun.source.util.SourcePositions;
import com.sun.source.util.TreeScanner;
import com.sun.source.util.Trees;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.io.PrintWriter;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import javax.lang.model.element.Modifier;
import javax.tools.Diagnostic;
import javax.tools.DiagnosticCollector;
import javax.tools.JavaFileObject;
import javax.tools.SimpleJavaFileObject;
import javax.tools.ToolProvider;

class JavaScope {
    private record Span(String name, long first, long last) {}

    public static void main(String[] args) throws Exception {
        var compiler = ToolProvider.getSystemJavaCompiler();
        if (compiler == null) {
            System.exit(1);
        }
        var names = new HashSet<String>();
        var decoder = Base64.getDecoder();
        boolean compactImports = args.length > 0 && args[0].equals("--imports");
        int prefix = compactImports ? 1 : 0;
        boolean allMethods = args.length == prefix + 1 && args[prefix].equals("--all-methods");
        boolean includeHelpers = args.length == prefix + 2 && args[prefix].equals("+");
        for (int i = prefix + (includeHelpers ? 1 : 0); !allMethods && i < args.length; i++) {
            names.add(new String(decoder.decode(args[i]), StandardCharsets.UTF_8));
        }
        boolean qualifiedLookup = names.stream().anyMatch(name -> name.indexOf('.') >= 0);
        try (var files = compiler.getStandardFileManager(null, null, StandardCharsets.UTF_8);
             var input = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.US_ASCII));
             var output = new PrintWriter(new OutputStreamWriter(System.out, StandardCharsets.UTF_8), true)) {
            int index = 0;
            String line;
            while ((line = input.readLine()) != null) {
                var source = new String(decoder.decode(line), StandardCharsets.UTF_8);
                var file = new SimpleJavaFileObject(URI.create("string:///Evidence.java"), JavaFileObject.Kind.SOURCE) {
                    @Override
                    public CharSequence getCharContent(boolean ignoreEncodingErrors) {
                        return source;
                    }
                };
                var diagnostics = new DiagnosticCollector<JavaFileObject>();
                var task = (JavacTask) compiler.getTask(null, files, diagnostics, List.of("-proc:none"), null, List.of(file));
                var unit = task.parse().iterator().next();
                if (diagnostics.getDiagnostics().stream().noneMatch(issue -> issue.getKind() == Diagnostic.Kind.ERROR)) {
                    var positions = Trees.instance(task).getSourcePositions();
                    var spans = new ArrayList<Span>();
                    var targets = new ArrayList<MethodTree>();
                    Map<String, Integer> owners = qualifiedLookup ? new HashMap<>() : null;
                    if (allMethods) {
                        new TreeScanner<Void, Void>() {
                            @Override
                            public Void visitMethod(MethodTree method, Void unused) {
                                if (method.getReturnType() != null) {
                                    addIsolated(unit, method, "*", "~", source, positions, spans);
                                }
                                return super.visitMethod(method, unused);
                            }
                        }.scan(unit, null);
                    } else {
                        for (Tree declaration : unit.getTypeDecls()) {
                            if (declaration instanceof ClassTree type) {
                                methods(unit, type, type.getSimpleName().toString(), names, positions, spans, owners, targets);
                            }
                        }
                    }
                    if (owners != null) {
                        for (String name : names) {
                            if (owners.entrySet().stream().anyMatch(entry ->
                                    entry.getValue() > 1 && name.startsWith(entry.getKey() + "."))) {
                                spans.removeIf(span -> span.name().equals(name));
                                spans.add(new Span(name, 0, 0));
                            }
                        }
                    }
                    if (!spans.isEmpty()) {
                        MethodTree target = compactImports && names.size() == 1 && spans.size() == 1
                                && spans.get(0).first() > 0 && targets.size() == 1 ? targets.get(0) : null;
                        if (includeHelpers && spans.size() == 1) {
                            helpers(unit, source, spans.get(0).name(), positions, spans);
                        }
                        if (target != null) {
                            relevantImports(unit, target, source, positions, spans);
                        }
                        if (allMethods) {
                            addIsolated(unit, unit.getPackage(), "-", "^", source, positions, spans);
                            for (Tree entry : unit.getImports()) {
                                addIsolated(unit, entry, "-", "^", source, positions, spans);
                            }
                        } else {
                            add(unit, unit.getPackage(), "-", positions, spans);
                            for (Tree entry : unit.getImports()) {
                                add(unit, entry, "-", positions, spans);
                            }
                        }
                        for (Span span : spans) {
                            output.printf("%d\t%s\t%d\t%d%n", index, span.name(), span.first(), span.last());
                        }
                    }
                } else {
                    output.printf("%d\t!\t0\t0%n", index);
                }
                index++;
            }
        }
    }

    private static void methods(CompilationUnitTree unit, ClassTree type, String owner, Set<String> names,
                                SourcePositions positions, List<Span> spans, Map<String, Integer> owners,
                                List<MethodTree> targets) {
        if (owners != null) {
            owners.merge(owner, 1, Integer::sum);
        }
        for (Tree member : type.getMembers()) {
            if (member instanceof ClassTree nested) {
                methods(unit, nested, owner + "." + nested.getSimpleName(), names, positions, spans, owners, targets);
            } else if (member instanceof MethodTree method) {
                String name = method.getName().toString();
                if (names.contains(name)) {
                    add(unit, method, name, positions, spans);
                    targets.add(method);
                }
                String qualified = owner + "." + name;
                if (names.contains(qualified)) {
                    add(unit, method, qualified, positions, spans);
                    targets.add(method);
                }
            }
        }
    }

    private static void relevantImports(CompilationUnitTree unit, MethodTree target, String source,
                                        SourcePositions positions, List<Span> spans) {
        var headers = new ArrayList<Tree>();
        if (unit.getPackage() != null) {
            headers.add(unit.getPackage());
        }
        headers.addAll(unit.getImports());
        headers.add(target);
        if (headers.stream().anyMatch(tree -> !isolatedLineEdges(source, positions.getStartPosition(unit, tree),
                                                                 positions.getEndPosition(unit, tree)))) {
            return;
        }
        var identifiers = new HashSet<String>();
        new TreeScanner<Void, Void>() {
            @Override
            public Void visitIdentifier(IdentifierTree identifier, Void unused) {
                identifiers.add(identifier.getName().toString());
                return super.visitIdentifier(identifier, unused);
            }
        }.scan(target, null);
        var counts = new HashMap<String, Integer>();
        for (ImportTree entry : unit.getImports()) {
            if (entry.getQualifiedIdentifier() instanceof MemberSelectTree qualified) {
                counts.merge(qualified.getIdentifier().toString(), 1, Integer::sum);
            }
        }
        add(unit, target, "%", positions, spans);
        add(unit, unit.getPackage(), "%", positions, spans);
        for (ImportTree entry : unit.getImports()) {
            if (!(entry.getQualifiedIdentifier() instanceof MemberSelectTree qualified)) {
                add(unit, entry, "%", positions, spans);
                continue;
            }
            String name = qualified.getIdentifier().toString();
            if (name.equals("*") || counts.get(name) > 1 || identifiers.contains(name)) {
                add(unit, entry, "%", positions, spans);
            }
        }
    }

    private static void helpers(CompilationUnitTree unit, String source, String targetName,
                                SourcePositions positions, List<Span> spans) {
        if (unit.getImports().stream().anyMatch(ImportTree::isStatic)) {
            return;
        }
        for (Tree declaration : unit.getTypeDecls()) {
            if (!(declaration instanceof ClassTree type) || type.getKind() != Tree.Kind.CLASS
                    || type.getExtendsClause() != null || !type.getImplementsClause().isEmpty()) {
                continue;
            }
            var methods = new HashMap<String, List<MethodTree>>();
            for (Tree member : type.getMembers()) {
                if (member instanceof MethodTree method) {
                    methods.computeIfAbsent(method.getName().toString(), key -> new ArrayList<>()).add(method);
                }
            }
            var targets = methods.get(targetName);
            if (targets == null || targets.size() != 1) {
                continue;
            }
            var target = targets.get(0);
            if (target.getBody() == null || !target.getModifiers().getFlags().contains(Modifier.STATIC)) {
                return;
            }
            var statements = target.getBody().getStatements();
            if (statements.size() == 1 && statements.get(0) instanceof ReturnTree result
                    && result.getExpression() instanceof IdentifierTree identifier) {
                addLiteralField(unit, source, type, target, identifier, positions, spans);
                return;
            }
            var called = new LinkedHashSet<MethodTree>();
            new TreeScanner<Void, Void>() {
                @Override
                public Void visitMethodInvocation(MethodInvocationTree invocation, Void unused) {
                    if (invocation.getMethodSelect() instanceof IdentifierTree identifier) {
                        var candidates = methods.get(identifier.getName().toString());
                        if (candidates != null && candidates.size() == 1) {
                            var helper = candidates.get(0);
                            var flags = helper.getModifiers().getFlags();
                            if (helper != target && helper.getBody() != null && flags.contains(Modifier.PRIVATE)
                                    && flags.contains(Modifier.STATIC)
                                    && helper.getParameters().size() == invocation.getArguments().size()) {
                                called.add(helper);
                            }
                        }
                    }
                    return super.visitMethodInvocation(invocation, unused);
                }

                @Override
                public Void visitClass(ClassTree nested, Void unused) {
                    return null;
                }

                @Override
                public Void visitLambdaExpression(LambdaExpressionTree lambda, Void unused) {
                    return null;
                }
            }.scan(target.getBody(), null);
            for (var helper : called) {
                long begin = positions.getStartPosition(unit, helper);
                long end = positions.getEndPosition(unit, helper);
                if (isolatedLineEdges(source, begin, end)) {
                    add(unit, helper, "+", positions, spans);
                }
            }
            return;
        }
    }

    private static void addLiteralField(CompilationUnitTree unit, String source, ClassTree type, MethodTree target,
                                        IdentifierTree identifier, SourcePositions positions, List<Span> spans) {
        var name = identifier.getName();
        if (target.getParameters().stream().anyMatch(parameter -> parameter.getName().equals(name))) {
            return;
        }
        var fields = type.getMembers().stream().filter(VariableTree.class::isInstance)
                .map(VariableTree.class::cast).toList();
        var matches = fields.stream().filter(field -> field.getName().equals(name)).toList();
        if (matches.size() != 1) {
            return;
        }
        var field = matches.get(0);
        long begin = positions.getStartPosition(unit, field);
        long end = positions.getEndPosition(unit, field);
        if (field.getModifiers().getFlags().containsAll(Set.of(Modifier.PRIVATE, Modifier.STATIC, Modifier.FINAL))
                && field.getInitializer() instanceof LiteralTree
                && isolatedLineEdges(source, begin, end)
                && unit.getLineMap().getLineNumber(begin) == unit.getLineMap().getLineNumber(end - 1)
                && source.charAt((int) end - 1) == ';'
                && fields.stream().noneMatch(other -> other != field && positions.getStartPosition(unit, other) == begin)) {
            add(unit, field, "=", positions, spans);
        }
    }

    private static boolean isolatedLineEdges(String source, long begin, long end) {
        return begin >= 0 && end > begin && end <= source.length()
                && blankLineEdge(source, (int) begin - 1, -1) && blankLineEdge(source, (int) end, 1);
    }

    private static boolean blankLineEdge(String source, int index, int step) {
        for (; index >= 0 && index < source.length(); index += step) {
            char character = source.charAt(index);
            if (character == '\r' || character == '\n') {
                break;
            }
            if (!Character.isWhitespace(character)) {
                return false;
            }
        }
        return true;
    }

    private static void addIsolated(CompilationUnitTree unit, Tree tree, String isolated, String shared,
                                    String source, SourcePositions positions, List<Span> spans) {
        if (tree != null) {
            long begin = positions.getStartPosition(unit, tree);
            long end = positions.getEndPosition(unit, tree);
            add(unit, tree, isolatedLineEdges(source, begin, end) ? isolated : shared, positions, spans);
        }
    }

    private static void add(CompilationUnitTree unit, Tree tree, String name, SourcePositions positions,
                            List<Span> spans) {
        if (tree == null) {
            return;
        }
        long begin = positions.getStartPosition(unit, tree);
        long end = positions.getEndPosition(unit, tree);
        if (begin >= 0 && end > begin) {
            spans.add(new Span(name, unit.getLineMap().getLineNumber(begin), unit.getLineMap().getLineNumber(end - 1)));
        }
    }
}
