"""Evaluate pinned public Python blobs without running their projects."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


MANIFEST = Path(__file__).with_name("holdout_python.json")
CANDIDATE = """
import json
import sys

sys.path.insert(0, sys.argv[1])
from anaconda_harness.slicing import contract_source

observations = []
for source, symbol, budget, include_module in json.loads(sys.stdin.buffer.read()):
    try:
        lines, size, names = contract_source(source, symbol, budget, include_module=include_module)
        rows = list(lines.items())
        if (type(size) is not int or not isinstance(names, list) or not all(isinstance(name, str) for name in names)
                or any(type(number) is not int or not isinstance(text, str) for number, text in rows)):
            raise TypeError("invalid source contract")
        observations.append({"lines": rows, "bytes": size, "names": names})
    except Exception as error:
        observations.append({"error": type(error).__name__})
print(json.dumps(observations, ensure_ascii=True))
"""


class Unavailable(ValueError):
    """Required local input or evaluator dependency is unavailable."""


def command(argv, env, label, *, data=None, timeout=15):
    try:
        return subprocess.run(argv, cwd=MANIFEST.resolve().parent, env=env, input=data,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=timeout, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        raise Unavailable(label) from None


def clone_map(values, projects):
    clones = {}
    for value in values:
        slug, separator, folder = value.partition("=")
        if not separator or not folder or slug not in projects or slug in clones:
            raise Unavailable("Informe um único --clone SLUG=CAMINHO por projeto do manifesto.")
        path = Path(folder).resolve()
        if not path.is_dir():
            raise Unavailable(f"{slug}: diretório do clone indisponível.")
        clones[slug] = path
    if missing := projects.keys() - clones.keys():
        raise Unavailable(f"Clones não informados: {', '.join(sorted(missing))}.")
    return clones


def sources(projects, clones, platform):
    executable = shutil.which("git")
    if executable is None:
        raise Unavailable("Git indisponível.")
    git = Path(executable).resolve()
    if any(git.is_relative_to(clone) for clone in clones.values()):
        raise Unavailable("Use um executável Git fora dos clones públicos.")
    env = {**platform, "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_OPTIONAL_LOCKS": "0",
           "GIT_TERMINAL_PROMPT": "0"}
    texts = {}
    for slug, project in projects.items():
        prefix = [str(git), "-C", str(clones[slug])]
        revision = project["commit"]
        actual = command([*prefix, "rev-parse", "--verify", f"{revision}^{{commit}}"], env,
                         f"{slug}: commit fixado indisponível.")
        if actual.strip() != revision.encode("ascii"):
            raise Unavailable(f"{slug}: commit divergente.")
        for path, expected in project["files"].items():
            label = f"{slug}:{path}"
            oid = command([*prefix, "rev-parse", "--verify", f"{revision}:{path}"], env,
                          f"{label}: caminho fixado indisponível.")
            if oid.strip() != expected["git_blob"].encode("ascii"):
                raise Unavailable(f"{label}: blob Git divergente.")
            blob = command([*prefix, "cat-file", "blob", expected["git_blob"]], env, f"{label}: blob indisponível.")
            if sha256(blob).hexdigest() != expected["sha256"]:
                raise Unavailable(f"{label}: SHA-256 divergente.")
            texts[slug, path] = blob.decode("utf-8")
    return texts


def line_numbers(spans):
    return {number for first, last in spans for number in range(first, last + 1)}


def observe(case, source, body, module):
    physical = re.findall(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+\Z", source)
    body_span = line_numbers([case["body_span"]])
    imports = line_numbers(case.get("unconditional_import_spans", ()))
    guarded = line_numbers(case.get("guarded_annotation_spans", ()))

    def expected(numbers):
        return [[n, physical[n - 1].rstrip("\r\n")] for n in sorted(numbers)]

    def examine(result, required, optional):
        names = result.get("names")
        rows = result.get("lines", [])
        numbers = [number for number, _ in rows]
        ordered = all(left < right for left, right in zip(numbers, numbers[1:]))
        regular = [row for row in rows if row[0] not in optional]
        optional_rows = [row for row in rows if row[0] in optional]
        valid_numbers = all(type(number) is int and 1 <= number <= len(physical) for number in numbers)
        size = result.get("bytes")
        return {
            "names_exact": names is not None and sorted(names) == sorted(case["external"])
                           and not set(names) & set(case.get("exclude", ())),
            "lines_exact": ordered and regular == expected(required),
            "bytes_exact": valid_numbers and type(size) is int and size <= case["budget"]
                           and size == sum(len(physical[n - 1].encode("utf-8")) for n, _ in rows),
            "type_checking_exact": ordered and optional_rows == expected(optional) if optional else None,
            "observed_names": names, "observed_lines": numbers, "observed_bytes": size,
            "error": result.get("error"),
        }

    return {
        "id": case["id"], "cohort": case["cohort"],
        "body": examine(body, body_span, set()),
        "module": examine(module, body_span | imports, guarded) if module is not None else None,
    }


def evaluate(manifest, package_root, clones):
    root = package_root.resolve()
    package = (root / "anaconda_harness").resolve()
    entrypoints = (package / "__init__.py", package / "slicing.py")
    if package != root / "anaconda_harness" or any(not p.is_file() or p.resolve() != p for p in entrypoints):
        raise Unavailable("Informe em --package o diretório que contém o pacote anaconda_harness.")
    if any(root.is_relative_to(clone) or clone.is_relative_to(root) for clone in clones.values()):
        raise Unavailable("Separe o pacote ANACONDA dos clones públicos.")
    platform = {key: value for key, value in os.environ.items() if key.upper() in {"SYSTEMROOT", "WINDIR"}}
    blobs = sources(manifest["projects"], clones, platform)
    jobs = []
    for case in manifest["cases"]:
        params = (blobs[case["project"], case["path"]], case["function"], case["budget"])
        jobs.append((*params, False))
        if "unconditional_import_spans" in case:
            jobs.append((*params, True))
    with TemporaryDirectory(prefix="anaconda-holdout-") as scratch:
        cache = Path(scratch) / "pycache"
        raw = command([sys.executable, "-I", "-B", "-X", f"pycache_prefix={cache}", "-c", CANDIDATE, str(root)],
                      platform, "Pacote ANACONDA indisponível ou interrompido no subprocesso.",
                      data=json.dumps(jobs).encode("ascii"), timeout=30)
    results = json.loads(raw)
    if not isinstance(results, list) or len(results) != len(jobs):
        raise Unavailable("Quantidade de observações do pacote divergente.")
    observations = iter(results)
    return [observe(case, blobs[case["project"], case["path"]], next(observations),
                    next(observations) if "unconditional_import_spans" in case else None)
            for case in manifest["cases"]]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", required=True, type=Path, help="diretório que contém anaconda_harness")
    parser.add_argument("--clone", action="append", default=[], metavar="SLUG=CAMINHO")
    args = parser.parse_args(argv)
    try:
        frozen = MANIFEST.read_bytes()
        manifest = json.loads(frozen)
        if manifest.get("version") != 1:
            raise Unavailable("Versão de manifesto desconhecida.")
        ids = [case["id"] for case in manifest["cases"]]
        if not ids or len(ids) != len(set(ids)):
            raise Unavailable("IDs ausentes ou repetidos no manifesto.")
        rows = evaluate(manifest, args.package, clone_map(args.clone, manifest["projects"]))
    except (OSError, ValueError, RuntimeError, TypeError, AttributeError, IndexError, KeyError) as error:
        print(json.dumps({"status": "unavailable", "error": str(error)}, ensure_ascii=True))
        return 2
    modes = [mode for row in rows for mode in (row["body"], row["module"]) if mode is not None]
    core = ("names_exact", "lines_exact", "bytes_exact")
    metrics = {}
    for key in (*core, "type_checking_exact"):
        observed = [mode[key] for mode in modes if mode[key] is not None]
        metrics[key] = {"passed": sum(observed), "total": len(observed)}
    match = all(metrics[key]["passed"] == metrics[key]["total"] for key in core)
    print(json.dumps({"status": "match" if match else "disagreement", "manifest_sha256": sha256(frozen).hexdigest(),
                      "metrics": metrics, "cases": rows}, ensure_ascii=True, indent=2))
    return 0 if match else 1


if __name__ == "__main__":
    sys.exit(main())
