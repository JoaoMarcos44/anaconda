import com.sun.source.tree.AnnotatedTypeTree;
import com.sun.source.tree.AnnotationTree;
import com.sun.source.tree.ArrayAccessTree;
import com.sun.source.tree.AssignmentTree;
import com.sun.source.tree.BlockTree;
import com.sun.source.tree.CaseTree;
import com.sun.source.tree.CatchTree;
import com.sun.source.tree.ClassTree;
import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.CompoundAssignmentTree;
import com.sun.source.tree.DoWhileLoopTree;
import com.sun.source.tree.EnhancedForLoopTree;
import com.sun.source.tree.ExpressionStatementTree;
import com.sun.source.tree.ForLoopTree;
import com.sun.source.tree.IdentifierTree;
import com.sun.source.tree.IfTree;
import com.sun.source.tree.ImportTree;
import com.sun.source.tree.LabeledStatementTree;
import com.sun.source.tree.LambdaExpressionTree;
import com.sun.source.tree.LiteralTree;
import com.sun.source.tree.MemberReferenceTree;
import com.sun.source.tree.MemberSelectTree;
import com.sun.source.tree.MethodInvocationTree;
import com.sun.source.tree.MethodTree;
import com.sun.source.tree.NewClassTree;
import com.sun.source.tree.ParameterizedTypeTree;
import com.sun.source.tree.ParenthesizedTree;
import com.sun.source.tree.ReturnTree;
import com.sun.source.tree.SwitchTree;
import com.sun.source.tree.SynchronizedTree;
import com.sun.source.tree.Tree;
import com.sun.source.tree.TryTree;
import com.sun.source.tree.TypeParameterTree;
import com.sun.source.tree.UnaryTree;
import com.sun.source.tree.VariableTree;
import com.sun.source.tree.WhileLoopTree;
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
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Base64;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.TreeSet;
import java.util.function.Predicate;
import javax.lang.model.element.Modifier;
import javax.tools.Diagnostic;
import javax.tools.DiagnosticCollector;
import javax.tools.JavaCompiler;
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
        if (args.length == 1 && args[0].equals("--closure-deps")) {
            closureDependencies(compiler);
            return;
        }
        var names = new HashSet<String>();
        var decoder = Base64.getDecoder();
        boolean compactImports = "1".equals(System.getenv("ANACONDA_JAVA_IMPORTS"));
        boolean alsoClosure = "1".equals(System.getenv("ANACONDA_JAVA_CLOSURE"));
        boolean allMethods = args.length == 1 && args[0].equals("--all-methods");
        boolean includeHelpers = args.length == 2 && args[0].equals("+");
        for (int i = includeHelpers ? 1 : 0; !allMethods && i < args.length; i++) {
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
                    var chains = new HashMap<MethodTree, List<ClassTree>>();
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
                                methods(unit, type, type.getSimpleName().toString(), names, positions, spans, owners,
                                        targets, List.of(type), chains);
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
                        var closure = compactImports && names.size() == 1
                                && spans.stream().allMatch(span -> span.first() > 0) ? new ArrayList<Tree>() : null;
                        var closureSpans = new ArrayList<Span>();
                        boolean proven = closure == null
                                || Closure.collect(unit, source, positions, targets, chains, closure, closureSpans);
                        var relevant = target == null || !proven ? null
                                : relevantImports(unit, target, closure, source, positions, true);
                        String symbol = relevant == null ? "-" : "%";
                        if (!proven) {
                            spans.add(new Span("-", 1, unit.getLineMap().getLineNumber(Math.max(0, source.length() - 1))));
                        }
                        for (Span span : closureSpans) {
                            spans.add(new Span(symbol, span.first(), span.last()));
                        }
                        if (allMethods) {
                            addIsolated(unit, unit.getPackage(), "-", "^", source, positions, spans);
                            for (Tree entry : unit.getImports()) {
                                addIsolated(unit, entry, "-", "^", source, positions, spans);
                            }
                        } else {
                            add(unit, unit.getPackage(), relevant == null ? "-" : "%", positions, spans);
                            for (Tree entry : unit.getImports()) {
                                add(unit, entry, relevant == null ? "-" : relevant.contains(entry) ? "%" : "~",
                                    positions, spans);
                            }
                        }
                        for (Span span : spans) {
                            output.printf("%d\t%s\t%d\t%d%n", index, span.name(), span.first(), span.last());
                        }
                    }
                    if (alsoClosure && index == 0 && names.size() == 1) {
                        closureAfterMethods(unit, source, positions, names.iterator().next(), output);
                    }
                } else {
                    output.printf("%d\t!\t0\t0%n", index);
                }
                index++;
            }
        }
    }

    // The answer that `--closure-deps` would give to the same source and name, after a row with only the mark `>`.
    private static void closureAfterMethods(CompilationUnitTree unit, String source, SourcePositions positions, String name,
                                            PrintWriter output) {
        List<String> rows;
        try {
            rows = Closure.dependencies(unit, source, positions, name);
        } catch (RuntimeException | StackOverflowError failure) {
            return; // The methods are already written, and the caller asks for the closure alone.
        }
        output.printf(">%n");
        for (String row : rows) {
            output.printf("0\t%s%n", row);
        }
    }

    // Each stdin line is b64(source)	b64(name); rows carry the same-file closure and the names it cannot resolve.
    private static void closureDependencies(JavaCompiler compiler) throws Exception {
        var decoder = Base64.getDecoder();
        try (var files = compiler.getStandardFileManager(null, null, StandardCharsets.UTF_8);
             var input = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.US_ASCII));
             var output = new PrintWriter(new OutputStreamWriter(System.out, StandardCharsets.UTF_8), true)) {
            int index = 0;
            String line;
            while ((line = input.readLine()) != null) {
                int tab = line.indexOf('	');
                String source = tab < 0 ? "" : new String(decoder.decode(line.substring(0, tab)), StandardCharsets.UTF_8);
                String name = tab < 0 ? "" : new String(decoder.decode(line.substring(tab + 1)), StandardCharsets.UTF_8);
                var file = new SimpleJavaFileObject(URI.create("string:///Evidence.java"), JavaFileObject.Kind.SOURCE) {
                    @Override
                    public CharSequence getCharContent(boolean ignoreEncodingErrors) {
                        return source;
                    }
                };
                var diagnostics = new DiagnosticCollector<JavaFileObject>();
                var task = (JavacTask) compiler.getTask(null, files, diagnostics, List.of("-proc:none"), null, List.of(file));
                var unit = task.parse().iterator().next();
                if (tab < 0 || diagnostics.getDiagnostics().stream().anyMatch(issue -> issue.getKind() == Diagnostic.Kind.ERROR)) {
                    output.printf("%d	!	0	0%n", index);
                } else {
                    var positions = Trees.instance(task).getSourcePositions();
                    for (String row : Closure.dependencies(unit, source, positions, name)) {
                        output.printf("%d	%s%n", index, row);
                    }
                }
                index++;
            }
        }
    }

    private static void methods(CompilationUnitTree unit, ClassTree type, String owner, Set<String> names,
                                SourcePositions positions, List<Span> spans, Map<String, Integer> owners,
                                List<MethodTree> targets, List<ClassTree> chain,
                                Map<MethodTree, List<ClassTree>> chains) {
        if (owners != null) {
            owners.merge(owner, 1, Integer::sum);
        }
        for (Tree member : type.getMembers()) {
            if (member instanceof ClassTree nested) {
                var inner = new ArrayList<>(chain);
                inner.add(nested);
                methods(unit, nested, owner + "." + nested.getSimpleName(), names, positions, spans, owners, targets,
                        inner, chains);
            } else if (member instanceof MethodTree method) {
                String name = method.getName().toString();
                if (names.contains(name)) {
                    add(unit, method, name, positions, spans);
                    targets.add(method);
                    chains.put(method, chain);
                }
                String qualified = owner + "." + name;
                if (names.contains(qualified)) {
                    add(unit, method, qualified, positions, spans);
                    targets.add(method);
                    chains.put(method, chain);
                }
            }
        }
    }

    private static Set<Tree> relevantImports(CompilationUnitTree unit, Tree target, List<Tree> closure,
                                             String source, SourcePositions positions, boolean scanTarget) {
        var headers = new ArrayList<Tree>();
        if (unit.getPackage() != null) {
            headers.add(unit.getPackage());
        }
        headers.addAll(unit.getImports());
        headers.add(target);
        if (headers.stream().anyMatch(tree -> !isolatedLineEdges(source, positions.getStartPosition(unit, tree),
                                                                 positions.getEndPosition(unit, tree)))) {
            return null;
        }
        var identifiers = new HashSet<String>();
        var references = new TreeScanner<Void, Void>() {
            @Override
            public Void visitIdentifier(IdentifierTree identifier, Void unused) {
                identifiers.add(identifier.getName().toString());
                return super.visitIdentifier(identifier, unused);
            }
        };
        if (scanTarget) {
            references.scan(target, null);
        }
        if (closure != null) {
            closure.forEach(tree -> references.scan(tree, null));
        }
        references.scan(unit.getPackage(), null);
        var counts = new HashMap<String, Integer>();
        for (ImportTree entry : unit.getImports()) {
            if (entry.getQualifiedIdentifier() instanceof MemberSelectTree qualified) {
                counts.merge(qualified.getIdentifier().toString(), 1, Integer::sum);
            }
        }
        var relevant = new HashSet<Tree>();
        for (ImportTree entry : unit.getImports()) {
            if (!(entry.getQualifiedIdentifier() instanceof MemberSelectTree qualified)) {
                relevant.add(entry);
                continue;
            }
            String name = qualified.getIdentifier().toString();
            if (name.equals("*") || counts.get(name) > 1 || identifiers.contains(name)) {
                relevant.add(entry);
            }
        }
        return relevant;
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
    private static final class Closure {
        private enum Mode { TARGET, LEAF, INIT }

        private static final int MAX_FIELD_WRITERS = 6;
        private static final int SMALL_TYPE_LINES = 15;
        private static final Set<String> MUTATORS = Set.of(
                "add", "addAll", "addFirst", "addLast", "append", "clear", "compute", "computeIfAbsent",
                "computeIfPresent", "delete", "insert", "merge", "offer", "poll", "pop", "push", "put", "putAll",
                "putIfAbsent", "remove", "removeAll", "removeFirst", "removeIf", "removeLast", "replace",
                "replaceAll", "retainAll", "set", "setLength", "sort");

        private static final Set<String> JAVA_LANG = Set.of(
                "AutoCloseable", "Boolean", "Byte", "Character", "CharSequence", "Class", "Cloneable", "Comparable",
                "Deprecated", "Double", "Enum", "Error", "Exception", "Float", "FunctionalInterface",
                "IllegalArgumentException", "IllegalStateException", "IndexOutOfBoundsException", "Integer",
                "InterruptedException", "Iterable", "Long", "Math", "NullPointerException", "Number",
                "NumberFormatException", "Object", "Override", "Record", "Runnable", "RuntimeException",
                "SafeVarargs", "Short", "String", "StringBuilder", "SuppressWarnings", "System", "Thread",
                "Throwable", "UnsupportedOperationException", "Void");

        private record Work(Tree tree, ClassTree context, Mode mode) {}

        private record Found(Tree tree, List<ClassTree> chain) {}

        private record Missing(String kind, String name, String origin) {}

        private boolean tracking;
        private final Set<Tree> skipped = new HashSet<>();
        private final Set<String> known = new HashSet<>();
        private final Set<Missing> missing = new LinkedHashSet<>();

        private final CompilationUnitTree unit;
        private final String source;
        private final SourcePositions positions;
        private final List<ClassTree> types = new ArrayList<>();
        private final Map<ClassTree, ClassTree> outer = new HashMap<>();
        private final Map<Tree, ClassTree> owner = new HashMap<>();
        private final Set<ClassTree> ancestry = new HashSet<>();
        private final Set<Tree> included = new LinkedHashSet<>();
        private final Set<ClassTree> headers = new LinkedHashSet<>();
        // Members sent only in part: the lines that go out and, for state writers, the fields they write.
        private final Map<Tree, TreeSet<Long>> partial = new HashMap<>();
        private final Map<Tree, Set<String>> writes = new HashMap<>();
        private final ArrayDeque<Work> pending = new ArrayDeque<>();
        // Type variables in scope of the work being processed, mapped to their first bound ("" when unbounded).
        private Map<String, String> bounds = Map.of();

        private Closure(CompilationUnitTree unit, String source, SourcePositions positions) {
            this.unit = unit;
            this.source = source;
            this.positions = positions;
            for (Tree declaration : unit.getTypeDecls()) {
                if (declaration instanceof ClassTree type) {
                    index(type, null);
                }
            }
        }

        static boolean collect(CompilationUnitTree unit, String source, SourcePositions positions,
                               List<MethodTree> targets, Map<MethodTree, List<ClassTree>> chains,
                               List<Tree> trees, List<Span> spans) {
            var closure = new Closure(unit, source, positions);
            for (MethodTree target : targets) {
                closure.ancestry.addAll(chains.get(target));
            }
            for (MethodTree target : targets) {
                var chain = chains.get(target);
                closure.included.add(target);
                closure.pending.add(new Work(target, chain.get(chain.size() - 1), Mode.TARGET));
            }
            for (MethodTree target : targets) {
                var chain = chains.get(target);
                closure.writers(target, chain.get(chain.size() - 1));
            }
            while (!closure.pending.isEmpty()) {
                closure.process(closure.pending.poll());
            }
            closure.included.removeAll(targets);
            return closure.emit(trees, spans);
        }

        static List<String> dependencies(CompilationUnitTree unit, String source, SourcePositions positions,
                                         String name) {
            var closure = new Closure(unit, source, positions);
            var methods = new ArrayList<Found>();
            var classes = new ArrayList<Found>();
            var fields = new ArrayList<Found>();
            for (Tree declaration : unit.getTypeDecls()) {
                if (declaration instanceof ClassTree type) {
                    find(type, type.getSimpleName().toString(), List.of(type), name, methods, classes, fields);
                }
            }
            var roots = closure.start(methods, classes, fields);
            if (roots.isEmpty()) {
                return List.of("-\t0\t0");
            }
            while (!closure.pending.isEmpty()) {
                closure.process(closure.pending.poll());
            }
            closure.included.removeAll(roots);
            var trees = new ArrayList<Tree>(roots.subList(1, roots.size()));
            var spans = new ArrayList<Span>();
            if (!closure.emit(trees, spans)) {
                return List.of("-\t0\t0");
            }
            var rows = new ArrayList<String>();
            var targets = new ArrayList<Span>();
            for (Tree root : roots) {
                var lines = closure.partial.get(root);
                if (lines == null) {
                    add(unit, root, "@", positions, targets);
                } else {
                    ranges("@", lines, targets);
                    closure.identifiers(root, lines, trees);
                }
            }
            spans.forEach(span -> targets.add(new Span("+", span.first(), span.last())));
            boolean whole = !closure.partial.containsKey(roots.get(0));
            var relevant = relevantImports(unit, roots.get(0), trees, source, positions, whole);
            add(unit, unit.getPackage(), "%", positions, targets);
            for (Tree entry : unit.getImports()) {
                if (relevant == null || relevant.contains(entry)) {
                    add(unit, entry, "%", positions, targets);
                }
            }
            targets.forEach(span -> rows.add(span.name() + "\t" + span.first() + "\t" + span.last()));
            var encoder = Base64.getEncoder();
            for (Missing entry : closure.missing) {
                rows.add("?\t" + entry.kind() + "\t"
                        + encoder.encodeToString(entry.name().getBytes(StandardCharsets.UTF_8)) + "\t"
                        + encoder.encodeToString(entry.origin().getBytes(StandardCharsets.UTF_8)));
            }
            return rows;
        }

        private static void find(ClassTree type, String qualified, List<ClassTree> chain, String name,
                                 List<Found> methods, List<Found> classes, List<Found> fields) {
            if (type.getSimpleName().contentEquals(name) || qualified.equals(name)) {
                classes.add(new Found(type, chain));
            }
            for (Tree member : type.getMembers()) {
                String simple = member instanceof ClassTree nested ? nested.getSimpleName().toString()
                        : member instanceof MethodTree method ? method.getName().toString()
                        : member instanceof VariableTree field ? field.getName().toString() : null;
                if (member instanceof ClassTree nested) {
                    var inner = new ArrayList<>(chain);
                    inner.add(nested);
                    find(nested, qualified + "." + simple, inner, name, methods, classes, fields);
                } else if (simple != null && (simple.equals(name) || (qualified + "." + simple).equals(name))) {
                    (member instanceof MethodTree ? methods : fields).add(new Found(member, chain));
                }
            }
        }

        // Methods win over types, types over fields; an ambiguous type or field yields no target.
        private List<Tree> start(List<Found> methods, List<Found> classes, List<Found> fields) {
            tracking = true;
            remember();
            var roots = new ArrayList<Tree>();
            if (!methods.isEmpty()) {
                methods.forEach(found -> ancestry.addAll(found.chain()));
                for (Found found : methods) {
                    var context = found.chain().get(found.chain().size() - 1);
                    roots.add(found.tree());
                    included.add(found.tree());
                    pending.add(new Work(found.tree(), context, Mode.TARGET));
                }
                methods.forEach(found -> writers((MethodTree) found.tree(),
                        found.chain().get(found.chain().size() - 1)));
            } else if (classes.size() == 1) {
                var chain = classes.get(0).chain();
                var type = (ClassTree) classes.get(0).tree();
                ancestry.addAll(chain.subList(0, chain.size() - 1));
                roots.add(type);
                included.add(type);
                var outline = outline(type);
                if (outline != null) {
                    partial.put(type, outline);
                }
                pending.add(new Work(type, type, Mode.LEAF));
            } else if (classes.isEmpty() && fields.size() == 1) {
                var chain = fields.get(0).chain();
                var type = chain.get(chain.size() - 1);
                var field = (VariableTree) fields.get(0).tree();
                ancestry.addAll(chain);
                roots.add(field);
                included.add(field);
                pending.add(new Work(field, type, Mode.INIT));
                initializers(type, field.getName().toString(), field.getModifiers().getFlags().contains(Modifier.STATIC));
            }
            return roots;
        }

        private void remember() {
            new TreeScanner<Void, Void>() {
                @Override
                public Void visitClass(ClassTree type, Void unused) {
                    known.add(type.getSimpleName().toString());
                    for (Tree member : type.getMembers()) {
                        if (member instanceof VariableTree field) {
                            known.add(field.getName().toString());
                        }
                    }
                    return super.visitClass(type, unused);
                }

                @Override
                public Void visitTypeParameter(TypeParameterTree parameter, Void unused) {
                    known.add(parameter.getName().toString());
                    return super.visitTypeParameter(parameter, unused);
                }
            }.scan(unit, null);
        }

        private void missingName(String name) {
            if (name.equals("this") || name.equals("super") || known.contains(name)) {
                return;
            }
            if (!Character.isUpperCase(name.charAt(0))) {
                record("referência", name, staticOrigins(name));
            } else if (constant(name)) {
                record("constante", name, staticOrigins(name));
            } else {
                record("tipo", name, typeOrigins(name));
            }
        }

        private void missingMember(MemberSelectTree select, String type, Map<String, String> variables,
                                   Set<String> unknown, boolean invoked) {
            if (type == null && select.getExpression() instanceof IdentifierTree identifier) {
                String name = identifier.getName().toString();
                if (Character.isUpperCase(name.charAt(0)) && !variables.containsKey(name) && !unknown.contains(name)) {
                    type = name;
                }
            }
            if (type == null || type.isEmpty() || type.equals("#") || known.contains(type) || !named(type).isEmpty()) {
                return;
            }
            String member = select.getIdentifier().toString();
            String kind = !invoked && constant(member) ? "constante" : "membro";
            record(kind, type + "." + member, typeOrigins(type));
        }

        private static boolean constant(String name) {
            return name.length() > 1 && name.equals(name.toUpperCase(Locale.ROOT))
                    && name.chars().anyMatch(Character::isLetter);
        }

        private void record(String kind, String name, List<String> origins) {
            origins.forEach(origin -> missing.add(new Missing(kind, name, origin)));
        }

        // Explicit import first; otherwise every on-demand import and the same package are candidates.
        private List<String> typeOrigins(String name) {
            var explicit = new ArrayList<String>();
            var wildcards = new ArrayList<String>();
            for (ImportTree entry : unit.getImports()) {
                String text = entry.getQualifiedIdentifier().toString();
                if (!entry.isStatic() && text.endsWith("." + name)) {
                    explicit.add(text);
                } else if (!entry.isStatic() && text.endsWith(".*")) {
                    wildcards.add(text);
                }
            }
            if (!explicit.isEmpty()) {
                return external(explicit);
            }
            if (JAVA_LANG.contains(name)) {
                return List.of();
            }
            var origins = new ArrayList<>(external(wildcards));
            origins.add("");
            return origins;
        }

        private List<String> staticOrigins(String name) {
            var explicit = new ArrayList<String>();
            var wildcards = new ArrayList<String>();
            for (ImportTree entry : unit.getImports()) {
                String text = entry.getQualifiedIdentifier().toString();
                if (entry.isStatic() && text.endsWith("." + name)) {
                    explicit.add(text.substring(0, text.length() - name.length() - 1));
                } else if (entry.isStatic() && text.endsWith(".*")) {
                    wildcards.add(text.substring(0, text.length() - 2));
                }
            }
            if (!explicit.isEmpty()) {
                return external(explicit);
            }
            var origins = new ArrayList<>(external(wildcards));
            origins.add("");
            return origins;
        }

        private static List<String> external(List<String> origins) {
            return origins.stream().filter(origin -> !origin.startsWith("java.") && !origin.startsWith("javax."))
                    .toList();
        }

        private void index(ClassTree type, ClassTree parent) {
            types.add(type);
            if (parent != null) {
                outer.put(type, parent);
            }
            for (Tree member : type.getMembers()) {
                owner.put(member, type);
                if (member instanceof ClassTree nested) {
                    index(nested, type);
                }
            }
        }

        // Methods of the target's class that write a field it reads expose state and aliasing defects.
        private void writers(MethodTree target, ClassTree type) {
            var fields = new HashSet<String>();
            for (Tree member : type.getMembers()) {
                if (member instanceof VariableTree field) {
                    fields.add(field.getName().toString());
                }
            }
            var read = reads(target, fields);
            var found = new LinkedHashMap<MethodTree, Set<String>>();
            int count = 0;
            for (Tree member : type.getMembers()) {
                if (!(member instanceof MethodTree method) || method == target || method.getReturnType() == null
                        || method.getBody() == null) {
                    continue;
                }
                var written = written(method.getBody(), fields, locals(method));
                if (!written.isEmpty()) {
                    count++;
                    written.retainAll(read);
                    if (!written.isEmpty()) {
                        found.put(method, written);
                    }
                }
            }
            if (count <= MAX_FIELD_WRITERS) {
                found.forEach((method, names) -> includeWriter(method, type, Mode.LEAF, names));
            }
        }

        private static Set<String> locals(Tree method) {
            var names = new HashSet<String>();
            new TreeScanner<Void, Void>() {
                @Override
                public Void visitVariable(VariableTree variable, Void unused) {
                    names.add(variable.getName().toString());
                    return super.visitVariable(variable, unused);
                }
            }.scan(method, null);
            return names;
        }

        private static Set<String> reads(MethodTree method, Set<String> fields) {
            var shadowed = locals(method);
            var names = new HashSet<String>();
            new TreeScanner<Void, Void>() {
                @Override
                public Void visitIdentifier(IdentifierTree identifier, Void unused) {
                    String name = identifier.getName().toString();
                    if (fields.contains(name) && !shadowed.contains(name)) {
                        names.add(name);
                    }
                    return null;
                }

                @Override
                public Void visitMemberSelect(MemberSelectTree select, Void unused) {
                    String field = selfField(select, fields);
                    if (field != null) {
                        names.add(field);
                    }
                    return super.visitMemberSelect(select, unused);
                }
            }.scan(method.getBody(), null);
            return names;
        }

        private static Set<String> written(Tree body, Set<String> fields, Set<String> shadowed) {
            var names = new HashSet<String>();
            new TreeScanner<Void, Void>() {
                @Override
                public Void visitAssignment(AssignmentTree assignment, Void unused) {
                    add(assignment.getVariable());
                    return super.visitAssignment(assignment, unused);
                }

                @Override
                public Void visitCompoundAssignment(CompoundAssignmentTree assignment, Void unused) {
                    add(assignment.getVariable());
                    return super.visitCompoundAssignment(assignment, unused);
                }

                @Override
                public Void visitUnary(UnaryTree unary, Void unused) {
                    switch (unary.getKind()) {
                        case PREFIX_INCREMENT, PREFIX_DECREMENT, POSTFIX_INCREMENT, POSTFIX_DECREMENT ->
                                add(unary.getExpression());
                        default -> { }
                    }
                    return super.visitUnary(unary, unused);
                }

                @Override
                public Void visitMethodInvocation(MethodInvocationTree invocation, Void unused) {
                    if (invocation.getMethodSelect() instanceof MemberSelectTree select
                            && MUTATORS.contains(select.getIdentifier().toString())) {
                        add(select.getExpression());
                    }
                    return super.visitMethodInvocation(invocation, unused);
                }

                private void add(Tree expression) {
                    String field = base(expression, fields, shadowed);
                    if (field != null) {
                        names.add(field);
                    }
                }
            }.scan(body, null);
            return names;
        }

        private static String base(Tree expression, Set<String> fields, Set<String> shadowed) {
            while (true) {
                if (expression instanceof ArrayAccessTree access) {
                    expression = access.getExpression();
                } else if (expression instanceof ParenthesizedTree parenthesized) {
                    expression = parenthesized.getExpression();
                } else if (expression instanceof IdentifierTree identifier) {
                    String name = identifier.getName().toString();
                    return fields.contains(name) && !shadowed.contains(name) ? name : null;
                } else if (expression instanceof MemberSelectTree select) {
                    String field = selfField(select, fields);
                    if (field != null) {
                        return field;
                    }
                    expression = select.getExpression();
                } else {
                    return null;
                }
            }
        }

        private static String selfField(MemberSelectTree select, Set<String> fields) {
            String name = select.getIdentifier().toString();
            return select.getExpression() instanceof IdentifierTree self && self.getName().contentEquals("this")
                    && fields.contains(name) ? name : null;
        }

        private void include(Tree tree, ClassTree context, Mode mode) {
            if (included.add(tree) || partial.remove(tree) != null) {
                writes.remove(tree);
                pending.add(new Work(tree, context, mode));
            }
        }

        // A state writer goes out as its signature plus the statements that write the wanted fields.
        private void includeWriter(Tree tree, ClassTree context, Mode mode, Set<String> fields) {
            if (included.contains(tree) && !writes.containsKey(tree)) {
                return;
            }
            var wanted = new HashSet<>(writes.getOrDefault(tree, Set.of()));
            if (!wanted.addAll(fields)) {
                return;
            }
            var lines = writerLines(tree, wanted);
            if (lines != null) {
                included.add(tree);
                writes.put(tree, wanted);
                partial.put(tree, lines);
                pending.add(new Work(tree, context, mode));
            }
        }

        // A referenced type goes out as its declaration; its used members join on their own.
        private void reference(ClassTree type) {
            if (included.contains(type)) {
                return;
            }
            var lines = header(type);
            if (lines == null) {
                include(type, type, Mode.LEAF);
                return;
            }
            included.add(type);
            partial.put(type, lines);
            pending.add(new Work(type, type, Mode.LEAF));
        }

        private TreeSet<Long> header(ClassTree type) {
            long begin = positions.getStartPosition(unit, type);
            long brace = bodyStart(begin);
            if (begin < 0 || brace < 0) {
                return null;
            }
            var lines = new TreeSet<Long>();
            range(lines, line(begin), line(brace));
            return lines;
        }

        // A large type target goes out as its declaration, field declarations and constructor signatures.
        private TreeSet<Long> outline(ClassTree type) {
            if (size(type) <= SMALL_TYPE_LINES) {
                return null;
            }
            var lines = header(type);
            if (lines == null) {
                return null;
            }
            for (Tree member : type.getMembers()) {
                if (member instanceof VariableTree field) {
                    range(lines, line(start(field)), line(positions.getEndPosition(unit, field) - 1));
                } else if (member instanceof MethodTree method && method.getReturnType() == null
                        && method.getBody() != null) {
                    range(lines, line(start(method)), line(start(method.getBody())));
                }
            }
            return lines;
        }

        private long size(Tree tree) {
            return line(positions.getEndPosition(unit, tree) - 1) - line(start(tree)) + 1;
        }

        private long start(Tree tree) {
            return positions.getStartPosition(unit, tree);
        }

        private static void range(Set<Long> lines, long first, long last) {
            for (long number = first; number <= last; number++) {
                lines.add(number);
            }
        }

        private static void ranges(String name, TreeSet<Long> lines, List<Span> spans) {
            Long first = null;
            long last = 0;
            for (long number : lines) {
                if (first != null && number != last + 1) {
                    spans.add(new Span(name, first, last));
                    first = null;
                }
                if (first == null) {
                    first = number;
                }
                last = number;
            }
            if (first != null) {
                spans.add(new Span(name, first, last));
            }
        }

        private TreeSet<Long> writerLines(Tree tree, Set<String> wanted) {
            BlockTree body = tree instanceof MethodTree method ? method.getBody()
                    : tree instanceof BlockTree block ? block : null;
            ClassTree type = owner.get(tree);
            if (body == null || type == null || start(tree) < 0 || start(body) < 0) {
                return null;
            }
            var fields = new HashSet<String>();
            for (Tree member : type.getMembers()) {
                if (member instanceof VariableTree field) {
                    fields.add(field.getName().toString());
                }
            }
            var shadowed = locals(tree);
            boolean constructor = tree instanceof MethodTree method && method.getReturnType() == null;
            Predicate<Tree> keep = statement -> !Collections.disjoint(written(statement, fields, shadowed), wanted)
                    || constructor && delegation(statement);
            var lines = new TreeSet<Long>();
            if (!slice(body, keep, lines)) {
                return null;
            }
            range(lines, line(start(tree)), line(start(body)));
            return lines;
        }

        private static boolean delegation(Tree statement) {
            return statement instanceof ExpressionStatementTree expression
                    && expression.getExpression() instanceof MethodInvocationTree invocation
                    && invocation.getMethodSelect() instanceof IdentifierTree select
                    && select.getName().contentEquals("this");
        }

        // Kept statements go out whole, wrapped by the header lines of the control blocks around them.
        private boolean slice(Tree tree, Predicate<Tree> keep, TreeSet<Long> lines) {
            if (tree instanceof BlockTree block) {
                boolean found = false;
                for (Tree statement : block.getStatements()) {
                    found |= slice(statement, keep, lines);
                }
                return found;
            }
            var parts = parts(tree);
            if (parts == null || parts.isEmpty()) {
                if (!keep.test(tree)) {
                    return false;
                }
                range(lines, line(start(tree)), line(positions.getEndPosition(unit, tree) - 1));
                return true;
            }
            boolean found = false;
            for (Tree part : parts) {
                if (slice(part, keep, lines)) {
                    found = true;
                    lines.add(line(start(part)));
                }
            }
            if (!found && !keep.test(tree)) {
                return false;
            }
            var first = parts.get(0);
            long last = first instanceof BlockTree ? line(start(first))
                    : Math.max(line(start(tree)), line(start(first)) - 1);
            range(lines, line(start(tree)), last);
            if (tree instanceof DoWhileLoopTree) {
                lines.add(line(positions.getEndPosition(unit, tree) - 1));
            }
            return true;
        }

        private static List<Tree> parts(Tree tree) {
            var parts = new ArrayList<Tree>();
            if (tree instanceof IfTree branch) {
                parts.add(branch.getThenStatement());
                parts.add(branch.getElseStatement());
            } else if (tree instanceof WhileLoopTree loop) {
                parts.add(loop.getStatement());
            } else if (tree instanceof DoWhileLoopTree loop) {
                parts.add(loop.getStatement());
            } else if (tree instanceof ForLoopTree loop) {
                parts.add(loop.getStatement());
            } else if (tree instanceof EnhancedForLoopTree loop) {
                parts.add(loop.getStatement());
            } else if (tree instanceof LabeledStatementTree labeled) {
                parts.add(labeled.getStatement());
            } else if (tree instanceof SynchronizedTree guarded) {
                parts.add(guarded.getBlock());
            } else if (tree instanceof TryTree attempt) {
                parts.add(attempt.getBlock());
                parts.addAll(attempt.getCatches());
                parts.add(attempt.getFinallyBlock());
            } else if (tree instanceof CatchTree handler) {
                parts.add(handler.getBlock());
            } else if (tree instanceof SwitchTree choice) {
                parts.addAll(choice.getCases());
            } else if (tree instanceof CaseTree option) {
                if (option.getStatements() != null) {
                    parts.addAll(option.getStatements());
                } else {
                    parts.add(option.getBody());
                }
            } else {
                return null;
            }
            parts.removeIf(Objects::isNull);
            return parts;
        }

        private boolean visible(Tree tree, TreeSet<Long> lines) {
            if (lines == null || tree == null) {
                return true;
            }
            long begin = start(tree);
            long end = positions.getEndPosition(unit, tree);
            if (begin < 0 || end <= begin) {
                return true;
            }
            Long next = lines.ceiling(line(begin));
            return next != null && next <= line(end - 1);
        }

        private void identifiers(Tree tree, TreeSet<Long> lines, List<Tree> trees) {
            new TreeScanner<Void, Void>() {
                @Override
                public Void scan(Tree node, Void unused) {
                    return visible(node, lines) ? super.scan(node, unused) : null;
                }

                @Override
                public Void visitIdentifier(IdentifierTree identifier, Void unused) {
                    trees.add(identifier);
                    return null;
                }
            }.scan(tree, null);
        }

        private void process(Work work) {
            bounds = typeBounds(work);
            var variables = new HashMap<String, String>();
            var unknown = new HashSet<String>();
            new TreeScanner<Void, Void>() {
                @Override
                public Void visitVariable(VariableTree variable, Void unused) {
                    String type = simpleType(variable.getType());
                    if (type == null) {
                        unknown.add(variable.getName().toString());
                    } else {
                        variables.put(variable.getName().toString(), type);
                    }
                    return super.visitVariable(variable, unused);
                }
            }.scan(work.tree(), null);
            Mode callees = work.mode() == Mode.INIT ? Mode.INIT : Mode.LEAF;
            var lines = partial.get(work.tree());
            var slice = writes.get(work.tree());
            new TreeScanner<Void, Void>() {
                @Override
                public Void scan(Tree tree, Void unused) {
                    return visible(tree, lines) ? super.scan(tree, unused) : null;
                }

                @Override
                public Void visitIdentifier(IdentifierTree identifier, Void unused) {
                    String name = identifier.getName().toString();
                    boolean local = variables.containsKey(name) || unknown.contains(name);
                    if (local && !(work.tree() instanceof ClassTree)) {
                        return null;
                    }
                    if (!name(name, work.context()) && tracking && !skipped.contains(identifier) && !local) {
                        missingName(name);
                    }
                    return null;
                }

                @Override
                public Void visitAnnotation(AnnotationTree annotation, Void unused) {
                    for (Tree argument : annotation.getArguments()) {
                        if (argument instanceof AssignmentTree assignment) {
                            skipped.add(assignment.getVariable());
                        }
                    }
                    return super.visitAnnotation(annotation, unused);
                }

                @Override
                public Void visitMemberSelect(MemberSelectTree select, Void unused) {
                    String type = receiver(select.getExpression(), work.context(), variables, unknown);
                    if (tracking && select.getExpression() instanceof IdentifierTree root
                            && !Character.isUpperCase(root.getName().charAt(0))) {
                        skipped.add(root);
                    }
                    if (tracking && !skipped.contains(select)) {
                        missingMember(select, type, variables, unknown, false);
                    }
                    if (type != null) {
                        for (ClassTree candidate : named(type)) {
                            field(select.getIdentifier().toString(), lineage(candidate));
                        }
                    }
                    return super.visitMemberSelect(select, unused);
                }

                @Override
                public Void visitMethodInvocation(MethodInvocationTree invocation, Void unused) {
                    if (tracking) {
                        skipped.add(invocation.getMethodSelect());
                    }
                    if (work.mode() != Mode.LEAF) {
                        call(invocation, work.context(), variables, unknown, callees, slice);
                    }
                    return super.visitMethodInvocation(invocation, unused);
                }

                @Override
                public Void visitMemberReference(MemberReferenceTree reference, Void unused) {
                    if (work.mode() != Mode.LEAF) {
                        methodReference(reference, work.context(), variables, unknown, callees);
                    }
                    return super.visitMemberReference(reference, unused);
                }

                @Override
                public Void visitNewClass(NewClassTree creation, Void unused) {
                    String type = simpleType(creation.getIdentifier());
                    for (ClassTree candidate : type == null ? List.<ClassTree>of() : named(type)) {
                        boolean inner = ancestry.contains(candidate);
                        if (!inner && size(candidate) <= SMALL_TYPE_LINES) {
                            include(candidate, candidate, Mode.LEAF);
                        } else if (work.mode() != Mode.LEAF) {
                            methods(List.of(candidate), "<init>", creation.getArguments().size(), callees);
                        }
                    }
                    return super.visitNewClass(creation, unused);
                }
            }.scan(work.tree(), null);
        }

        private void call(MethodInvocationTree invocation, ClassTree context, Map<String, String> variables,
                          Set<String> unknown, Mode mode, Set<String> slice) {
            int arity = invocation.getArguments().size();
            Tree select = invocation.getMethodSelect();
            if (select instanceof IdentifierTree identifier) {
                String name = identifier.getName().toString();
                if (name.equals("this") && slice != null) {
                    for (Tree member : context.getMembers()) {
                        if (member instanceof MethodTree method && method.getName().contentEquals("<init>")
                                && compatible(method, arity)) {
                            includeWriter(method, context, mode, slice);
                        }
                    }
                } else if (name.equals("this")) {
                    methods(List.of(context), "<init>", arity, mode);
                } else if (name.equals("super")) {
                    methods(supers(context), "<init>", arity, mode);
                } else {
                    for (ClassTree scope = context; scope != null; scope = outer.get(scope)) {
                        if (methods(lineage(scope), name, arity, mode)) {
                            return;
                        }
                    }
                    if (tracking) {
                        record("chamada", name, staticOrigins(name));
                    }
                }
            } else if (select instanceof MemberSelectTree member) {
                String name = member.getIdentifier().toString();
                Tree expression = member.getExpression();
                if (expression instanceof IdentifierTree self && self.getName().contentEquals("super")) {
                    methods(supers(context), name, arity, mode);
                    return;
                }
                String type = receiver(expression, context, variables, unknown);
                if (tracking) {
                    missingMember(member, type, variables, unknown, true);
                }
                if (type == null) {
                    return;
                }
                var candidates = type.isEmpty() ? types : named(type);
                for (ClassTree candidate : candidates) {
                    methods(lineage(candidate), name, arity, mode);
                }
            }
        }

        // A method reference carries no arity, so every overload with the name is a candidate.
        private void methodReference(MemberReferenceTree reference, ClassTree context, Map<String, String> variables,
                                     Set<String> unknown, Mode mode) {
            Tree qualifier = reference.getQualifierExpression();
            if (reference.getMode() == MemberReferenceTree.ReferenceMode.NEW) {
                String type = simpleType(qualifier);
                for (ClassTree candidate : type == null ? List.<ClassTree>of() : named(type)) {
                    if (!ancestry.contains(candidate) && size(candidate) <= SMALL_TYPE_LINES) {
                        include(candidate, candidate, Mode.LEAF);
                    } else {
                        methods(List.of(candidate), "<init>", -1, mode);
                    }
                }
                return;
            }
            if (!(qualifier instanceof IdentifierTree identifier)) {
                return;
            }
            String name = reference.getName().toString();
            String root = identifier.getName().toString();
            boolean self = root.equals("this") || root.equals("super");
            boolean found = false;
            String type = null;
            if (root.equals("super")) {
                found = methods(supers(context), name, -1, mode);
            } else {
                type = receiver(qualifier, context, variables, unknown);
                for (ClassTree candidate : type == null ? List.<ClassTree>of() : type.isEmpty() ? types : named(type)) {
                    found |= methods(lineage(candidate), name, -1, mode);
                }
            }
            if (!tracking || found) {
                return;
            }
            if (self) {
                record("chamada", name, staticOrigins(name));
            } else if (type == null && Character.isUpperCase(root.charAt(0)) && !variables.containsKey(root)
                    && !unknown.contains(root) && !known.contains(root)) {
                record("membro", root + "." + name, typeOrigins(root));
            }
        }

        private Map<String, String> typeBounds(Work work) {
            var found = new HashMap<String, String>();
            var scopes = new ArrayList<List<? extends TypeParameterTree>>();
            if (work.tree() instanceof MethodTree method) {
                scopes.add(method.getTypeParameters());
            }
            for (ClassTree scope = work.context(); scope != null; scope = outer.get(scope)) {
                scopes.add(scope.getTypeParameters());
            }
            for (var parameters : scopes) {
                for (TypeParameterTree parameter : parameters) {
                    String bound = parameter.getBounds().isEmpty() ? null : simpleType(parameter.getBounds().get(0));
                    found.putIfAbsent(parameter.getName().toString(), bound == null || bound.equals("#") ? "" : bound);
                }
            }
            return found;
        }

        private String bounded(String type) {
            return type != null && bounds.containsKey(type) ? bounds.get(type) : type;
        }

        private String receiver(Tree expression, ClassTree context, Map<String, String> variables,
                                Set<String> unknown) {
            if (expression instanceof ParenthesizedTree parenthesized) {
                return receiver(parenthesized.getExpression(), context, variables, unknown);
            }
            if (expression instanceof NewClassTree creation) {
                String type = simpleType(creation.getIdentifier());
                return type == null ? "" : type;
            }
            if (expression instanceof IdentifierTree identifier) {
                String name = identifier.getName().toString();
                if (name.equals("this")) {
                    return context.getSimpleName().toString();
                }
                if (unknown.contains(name)) {
                    return "";
                }
                if (variables.containsKey(name)) {
                    return bounded(variables.get(name));
                }
                var declared = fieldType(name, context);
                if (declared != null) {
                    return declared;
                }
                return named(name).isEmpty() ? null : name;
            }
            if (expression instanceof MemberSelectTree select && select.getExpression() instanceof IdentifierTree self
                    && self.getName().contentEquals("this")) {
                var declared = fieldType(select.getIdentifier().toString(), context);
                return declared == null ? "" : declared;
            }
            return "";
        }

        private String fieldType(String name, ClassTree context) {
            for (ClassTree scope = context; scope != null; scope = outer.get(scope)) {
                for (ClassTree type : lineage(scope)) {
                    for (Tree member : type.getMembers()) {
                        if (member instanceof VariableTree field && field.getName().contentEquals(name)) {
                            String declared = bounded(simpleType(field.getType()));
                            return declared == null ? "" : declared;
                        }
                    }
                }
            }
            return null;
        }

        private boolean name(String name, ClassTree context) {
            boolean found = false;
            for (ClassTree scope = context; scope != null && !found; scope = outer.get(scope)) {
                found = field(name, lineage(scope));
            }
            var types = named(name);
            for (ClassTree type : types) {
                if (!ancestry.contains(type)) {
                    reference(type);
                }
            }
            return found || !types.isEmpty();
        }

        private boolean field(String name, List<ClassTree> scopes) {
            boolean found = false;
            for (ClassTree type : scopes) {
                for (Tree member : type.getMembers()) {
                    if (member instanceof VariableTree field && field.getName().contentEquals(name)) {
                        found = true;
                        include(field, type, Mode.INIT);
                        initializers(type, name, field.getModifiers().getFlags().contains(Modifier.STATIC));
                    }
                }
            }
            return found;
        }

        private void initializers(ClassTree type, String name, boolean isStatic) {
            for (Tree member : type.getMembers()) {
                boolean constructor = member instanceof MethodTree method && method.getReturnType() == null
                        && method.getName().contentEquals("<init>");
                if (member instanceof BlockTree || constructor && !isStatic) {
                    if (mentions(member, name) || constructor && delegates(member)) {
                        includeWriter(member, type, Mode.INIT, Set.of(name));
                    }
                }
            }
        }

        private boolean methods(List<ClassTree> scopes, String name, int arity, Mode mode) {
            boolean found = false;
            for (ClassTree type : scopes) {
                for (Tree member : type.getMembers()) {
                    if (member instanceof MethodTree method && method.getName().contentEquals(name)) {
                        found = true;
                        if (arity < 0 || compatible(method, arity)) {
                            include(method, type, mode);
                        }
                    }
                }
            }
            return found;
        }

        private boolean compatible(MethodTree method, int arity) {
            var parameters = method.getParameters();
            if (parameters.size() == arity) {
                return true;
            }
            if (parameters.isEmpty() || arity < parameters.size() - 1) {
                return false;
            }
            var last = parameters.get(parameters.size() - 1);
            long begin = positions.getStartPosition(unit, last);
            long end = positions.getEndPosition(unit, last);
            return begin >= 0 && end > begin && source.substring((int) begin, (int) end).contains("...");
        }

        private List<ClassTree> named(String name) {
            var matches = new ArrayList<ClassTree>();
            for (ClassTree type : types) {
                if (type.getSimpleName().contentEquals(name)) {
                    matches.add(type);
                }
            }
            return matches;
        }

        private List<ClassTree> supers(ClassTree type) {
            var lineage = lineage(type);
            return lineage.subList(1, lineage.size());
        }

        private List<ClassTree> lineage(ClassTree type) {
            var lineage = new ArrayList<ClassTree>();
            var queue = new ArrayDeque<ClassTree>(List.of(type));
            while (!queue.isEmpty()) {
                var current = queue.poll();
                if (lineage.contains(current)) {
                    continue;
                }
                lineage.add(current);
                var parents = new ArrayList<Tree>(current.getImplementsClause());
                if (current.getExtendsClause() != null) {
                    parents.add(0, current.getExtendsClause());
                }
                for (Tree parent : parents) {
                    String name = simpleType(parent);
                    if (name != null) {
                        queue.addAll(named(name));
                    }
                }
            }
            return lineage;
        }

        private static boolean mentions(Tree tree, String name) {
            var found = new boolean[1];
            new TreeScanner<Void, Void>() {
                @Override
                public Void visitIdentifier(IdentifierTree identifier, Void unused) {
                    found[0] |= identifier.getName().contentEquals(name);
                    return null;
                }

                @Override
                public Void visitMemberSelect(MemberSelectTree select, Void unused) {
                    found[0] |= select.getIdentifier().contentEquals(name);
                    return super.visitMemberSelect(select, unused);
                }
            }.scan(tree, null);
            return found[0];
        }

        private static boolean delegates(Tree constructor) {
            var found = new boolean[1];
            new TreeScanner<Void, Void>() {
                @Override
                public Void visitMethodInvocation(MethodInvocationTree invocation, Void unused) {
                    found[0] |= invocation.getMethodSelect() instanceof IdentifierTree select
                            && select.getName().contentEquals("this");
                    return super.visitMethodInvocation(invocation, unused);
                }
            }.scan(constructor, null);
            return found[0];
        }

        private static String simpleType(Tree type) {
            if (type instanceof IdentifierTree identifier) {
                String name = identifier.getName().toString();
                return name.equals("var") ? null : name;
            }
            if (type instanceof MemberSelectTree select) {
                return select.getIdentifier().toString();
            }
            if (type instanceof ParameterizedTypeTree parameterized) {
                return simpleType(parameterized.getType());
            }
            if (type instanceof AnnotatedTypeTree annotated) {
                return simpleType(annotated.getUnderlyingType());
            }
            return type == null ? null : "#";
        }

        private boolean emit(List<Tree> trees, List<Span> spans) {
            for (Tree tree : included) {
                for (ClassTree type = owner.get(tree); type != null; type = outer.get(type)) {
                    headers.add(type);
                }
                if (tree instanceof ClassTree type) {
                    for (ClassTree parent = outer.get(type); parent != null; parent = outer.get(parent)) {
                        headers.add(parent);
                    }
                }
            }
            headers.addAll(ancestry);
            for (ClassTree type : headers) {
                long begin = positions.getStartPosition(unit, type);
                long brace = bodyStart(begin);
                if (begin < 0 || brace < 0) {
                    return false;
                }
                spans.add(new Span("", line(begin), line(brace)));
                trees.add(type.getModifiers());
                trees.addAll(type.getTypeParameters());
                if (type.getExtendsClause() != null) {
                    trees.add(type.getExtendsClause());
                }
                trees.addAll(type.getImplementsClause());
                trees.addAll(type.getPermitsClause());
            }
            for (Tree tree : included) {
                var lines = partial.get(tree);
                if (lines != null) {
                    ranges("", lines, spans);
                    identifiers(tree, lines, trees);
                    continue;
                }
                long begin = positions.getStartPosition(unit, tree);
                long end = positions.getEndPosition(unit, tree);
                if (begin < 0 || end <= begin || end > source.length()) {
                    return false;
                }
                spans.add(new Span("", line(begin), line(end - 1)));
                trees.add(tree);
            }
            return true;
        }

        private long line(long position) {
            return unit.getLineMap().getLineNumber(position);
        }

        private long bodyStart(long begin) {
            int depth = 0;
            for (int index = (int) Math.max(begin, 0); index < source.length(); index++) {
                char character = source.charAt(index);
                if (source.startsWith("//", index)) {
                    index = source.indexOf('\n', index);
                    if (index < 0) {
                        return -1;
                    }
                } else if (source.startsWith("/*", index)) {
                    index = source.indexOf("*/", index + 2);
                    if (index < 0) {
                        return -1;
                    }
                    index++;
                } else if (character == '"' || character == '\'') {
                    index = literalEnd(index, character);
                    if (index < 0) {
                        return -1;
                    }
                } else if (character == '(') {
                    depth++;
                } else if (character == ')') {
                    depth--;
                } else if (character == '{' && depth == 0) {
                    return index;
                }
            }
            return -1;
        }

        private int literalEnd(int index, char quote) {
            if (source.startsWith("\"\"\"", index)) {
                int end = source.indexOf("\"\"\"", index + 3);
                return end < 0 ? -1 : end + 2;
            }
            for (int cursor = index + 1; cursor < source.length(); cursor++) {
                char character = source.charAt(cursor);
                if (character == '\\') {
                    cursor++;
                } else if (character == quote) {
                    return cursor;
                }
            }
            return -1;
        }
    }
}
