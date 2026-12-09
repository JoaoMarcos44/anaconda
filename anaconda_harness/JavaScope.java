import com.sun.source.tree.ClassTree;
import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.MethodTree;
import com.sun.source.tree.Tree;
import com.sun.source.util.JavacTask;
import com.sun.source.util.SourcePositions;
import com.sun.source.util.Trees;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.io.PrintWriter;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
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
        for (String name : args) {
            names.add(new String(decoder.decode(name), StandardCharsets.UTF_8));
        }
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
                    for (Tree declaration : unit.getTypeDecls()) {
                        if (declaration instanceof ClassTree type) {
                            methods(unit, type, names, positions, spans);
                        }
                    }
                    if (!spans.isEmpty()) {
                        add(unit, unit.getPackage(), "-", positions, spans);
                        for (Tree entry : unit.getImports()) {
                            add(unit, entry, "-", positions, spans);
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

    private static void methods(CompilationUnitTree unit, ClassTree type, Set<String> names,
                                SourcePositions positions, List<Span> spans) {
        for (Tree member : type.getMembers()) {
            if (member instanceof ClassTree nested) {
                methods(unit, nested, names, positions, spans);
            } else if (member instanceof MethodTree method) {
                String name = method.getName().toString();
                if (names.contains(name)) {
                    add(unit, method, name, positions, spans);
                }
            }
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
