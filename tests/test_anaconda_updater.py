"""Self-update integration tests using only disposable local Git repositories."""
from __future__ import annotations

import json
import csv
import io
from importlib import metadata
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import venv
import zipfile

from anaconda_harness import updater


BACKEND = r'''
from pathlib import Path
import base64
import csv
import hashlib
import io
import re
import tomllib
import zipfile


def _build(wheel_directory, editable):
    root = Path(__file__).resolve().parent
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    version = project["version"]
    dist = f"anaconda_research_harness-{version}.dist-info"
    requirements = "".join(f"Requires-Dist: {req}\n" for req in project.get("dependencies", []))
    for name, dependencies in project.get("optional-dependencies", {}).items():
        extra = re.sub(r"[-_.]+", "-", name).lower()
        requirements += f"Provides-Extra: {extra}\n"
        for dependency in dependencies:
            req, separator, marker = dependency.partition(" ; ")
            condition = f"({marker}) and " if separator else ""
            requirements += f'Requires-Dist: {req} ; {condition}extra == "{extra}"\n'
    files = {
        f"{dist}/METADATA": f"Metadata-Version: 2.1\nName: anaconda-research-harness\nVersion: {version}\n{requirements}\n".encode(),
        f"{dist}/WHEEL": b"Wheel-Version: 1.0\nGenerator: fixture\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{dist}/entry_points.txt": ("[console_scripts]\n" + "".join(f"{k} = {v}\n" for k, v in project["scripts"].items())).encode(),
    }
    if editable:
        files["fixture_editable.pth"] = (str(root) + "\n").encode()
    else:
        for path in (root / "anaconda_harness").glob("*.py"):
            files["anaconda_harness/" + path.name] = path.read_bytes()
    rows = []
    for name, data in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        rows.append((name, "sha256=" + digest, str(len(data))))
    record = f"{dist}/RECORD"
    out = io.StringIO(newline="")
    csv.writer(out).writerows([*rows, (record, "", "")])
    files[record] = out.getvalue().encode()
    name = f"anaconda_research_harness-{version}-py3-none-any.whl"
    with zipfile.ZipFile(Path(wheel_directory) / name, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, data in files.items():
            archive.writestr(path, data)
    return name


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    return _build(wheel_directory, False)


def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    return _build(wheel_directory, True)
'''


def run(*args, cwd, env=None, check=True):
    result = subprocess.run(args, cwd=cwd, env=env, text=True, encoding="utf-8", errors="strict",
                            capture_output=True, timeout=120)
    if check and result.returncode:
        raise AssertionError(f"command failed ({result.returncode}): {args}\n{result.stdout}\n{result.stderr}")
    return result


class UpdaterMetadataTests(unittest.TestCase):
    def test_launcher_must_be_in_scripts_directory_and_executable(self):
        with tempfile.TemporaryDirectory(prefix="script-record-") as temp:
            root = Path(temp)
            site_dir = root / "site-packages"
            info = site_dir / "anaconda_research_harness-1.0.0.dist-info"
            info.mkdir(parents=True)
            (info / "METADATA").write_text(
                "Name: anaconda-research-harness\nVersion: 1.0.0\n", encoding="utf-8")
            (info / "entry_points.txt").write_text(
                "[console_scripts]\nanaconda = anaconda_harness.cli:main\n", encoding="utf-8")
            record = info / "RECORD"
            dist = metadata.PathDistribution(info)
            scripts = root / "Scripts"
            user_scripts = root / "user" / "Scripts"
            other = root / "package"
            for directory in (scripts, user_scripts, other):
                directory.mkdir(parents=True)
            filename = "anaconda.exe" if os.name == "nt" else "anaconda"

            def write_record(path):
                relative = os.path.relpath(path, site_dir).replace(os.sep, "/")
                with record.open("w", newline="", encoding="utf-8") as stream:
                    csv.writer(stream).writerow((relative, "", ""))

            unrelated = other / filename
            unrelated.write_text("not a launcher", encoding="utf-8")
            write_record(unrelated)
            def script_path(name, scheme=None):
                return str(user_scripts if scheme == "fixture_user" else scripts)

            with patch.object(updater.sysconfig, "get_path", side_effect=script_path), \
                 patch.object(updater.sysconfig, "get_preferred_scheme", return_value="fixture_user"), \
                 patch.object(updater.site, "ENABLE_USER_SITE", True):
                self.assertFalse(updater._scripts_present(dist))
                local = scripts / filename
                local.write_text("launcher", encoding="utf-8")
                local.chmod(0o755)
                write_record(local)
                self.assertTrue(updater._scripts_present(dist))
                user = user_scripts / filename
                user.write_text("user launcher", encoding="utf-8")
                user.chmod(0o755)
                write_record(user)
                self.assertTrue(updater._scripts_present(dist))
                posix = scripts / "anaconda"
                posix.write_text("launcher", encoding="utf-8")
                write_record(posix)
                non_executable = SimpleNamespace(name="posix", access=lambda *_: False, X_OK=os.X_OK)
                with patch.object(updater, "os", non_executable):
                    self.assertFalse(updater._scripts_present(dist))

    def test_optional_requirements_compare_normalized_names_urls_and_markers(self):
        project = {
            "version": "1.0.0",
            "optional-dependencies": {
                "Analytics_Core": [
                    'fixture_dependency[TLS_Support] @ https://example.invalid/pkg.whl ; '
                    'python_version >= "3.12" or sys_platform == "win32"',
                ],
                "Empty.Extra": [],
            },
        }
        complete = (
            "Metadata-Version: 2.1\nName: anaconda-research-harness\nVersion: 1.0.0\n"
            "Provides-Extra: analytics-core\nProvides-Extra: empty-extra\n"
            'Requires-Dist: fixture-dependency[tls-support] @ https://example.invalid/pkg.whl ; '
            '(python_version >= "3.12" or sys_platform == "win32") and extra == "analytics-core"\n\n'
        )
        with tempfile.TemporaryDirectory(prefix="extras-metadata-") as temp:
            root = Path(temp)
            info = root / "anaconda_research_harness-1.0.0.dist-info"
            info.mkdir()
            metadata_file = info / "METADATA"
            dist = metadata.PathDistribution(info)
            env = updater._environment()

            def matches(contents):
                metadata_file.write_text(contents, encoding="utf-8")
                return updater._metadata_matches(dist, project, root, env)

            self.assertTrue(matches(complete))
            self.assertFalse(matches(complete.replace("pkg.whl", "different.whl")))
            self.assertFalse(matches(complete.replace('python_version >= "3.12"', 'python_version >= "3.13"')))
            self.assertFalse(matches(complete.replace("Provides-Extra: empty-extra\n", "")))


class UpdaterIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="update-fixture-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = os.environ.copy()
        self.env.pop("PYTHONPATH", None)
        self.env.update({
            "HOME": str(self.root), "USERPROFILE": str(self.root),
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0", "PIP_NO_INDEX": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_CACHE_DIR": "1",
            "TEMP": str(self.root), "TMP": str(self.root),
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
        })
        self.work = self.root / "upstream"
        self.work.mkdir()
        self.git(self.work, "init", "-q", "-b", "main")
        (self.work / ".gitignore").write_text("__pycache__/\n*.pyc\nignored-local.txt\n", encoding="utf-8")
        (self.work / "anaconda_harness").mkdir()
        (self.work / "anaconda_harness" / "__init__.py").write_text("", encoding="utf-8")
        source = Path(__file__).resolve().parents[1] / "anaconda_harness" / "updater.py"
        shutil.copyfile(source, self.work / "anaconda_harness" / "updater.py")
        shutil.copyfile(source.with_name("executables.py"), self.work / "anaconda_harness" / "executables.py")
        (self.work / "anaconda_harness" / "review.py").write_text(
            "class ProviderError(ValueError):\n    pass\n", encoding="utf-8")
        (self.work / "anaconda_harness" / "cli.py").write_text(textwrap.dedent('''\
            from importlib import metadata
            import os
            import sys
            from . import updater
            def main():
                # The real CLI checks the installed version before dispatching update.
                metadata.version("anaconda-research-harness")
                updater.OFFICIAL_REPOSITORY = os.environ["FIXTURE_REMOTE"]
                try:
                    return updater.update_package()
                except ValueError as exc:
                    print(str(exc), file=sys.stderr)
                    return getattr(exc, "returncode", 1)
        '''), encoding="utf-8")
        (self.work / "fixture_backend.py").write_text(BACKEND, encoding="utf-8")
        self.write_project(extra=False)
        self.git(self.work, "add", ".")
        self.commit(self.work, "initial")
        self.first = self.git(self.work, "rev-parse", "HEAD").stdout.strip()
        self.remote = self.root / "official.git"
        self.git(self.root, "clone", "-q", "--bare", str(self.work), str(self.remote))
        # The receiving side of a local push runs maintenance independently of the client.
        self.git(self.remote, "config", "receive.autogc", "false")
        self.env["FIXTURE_REMOTE"] = self.remote.as_uri()
        self.audited = self.root / "audited-repo"
        self.audited.mkdir()
        self.git(self.audited, "init", "-q")
        # Running pip or importing a fake distribution from the audited cwd is forbidden.
        (self.audited / "pip.py").write_text("raise RuntimeError('executed audited pip')\n", encoding="utf-8")
        poison = self.audited / "anaconda_research_harness-99.0.dist-info"
        poison.mkdir()
        (poison / "METADATA").write_text("Name: anaconda-research-harness\nVersion: 99.0\n", encoding="utf-8")

    def git(self, cwd, *args, check=True):
        return run("git", "-c", "core.hooksPath=/dev/null", *args, cwd=cwd, env=self.env, check=check)

    def commit(self, cwd, message):
        self.git(cwd, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", message)

    def write_project(self, *, extra):
        scripts = 'anaconda = "anaconda_harness.cli:main"\n'
        if extra:
            scripts += 'anaconda-extra = "anaconda_harness.cli:main"\n'
        dependencies = f'dependencies = ["fixture-dependency @ {self.dependency.as_uri()}"]\n' if extra else ""
        (self.work / "pyproject.toml").write_text(
            '[build-system]\nrequires = []\nbuild-backend = "fixture_backend"\nbackend-path = ["."]\n'
            '[project]\nname = "anaconda-research-harness"\nversion = "1.0.0"\n' + dependencies +
            '[project.scripts]\n' + scripts, encoding="utf-8")

    def advance(self):
        self.make_dependency()
        self.write_project(extra=True)
        (self.work / "anaconda_harness" / "new_feature.py").write_text("FEATURE = True\n", encoding="utf-8")
        (self.work / "ignored-local.txt").write_text("upstream content", encoding="utf-8")
        self.git(self.work, "add", ".")
        self.git(self.work, "add", "-f", "ignored-local.txt")
        self.commit(self.work, "new commit, same version")
        self.git(self.work, "push", "-q", str(self.remote), "main")
        return self.git(self.work, "rev-parse", "HEAD").stdout.strip()

    def make_dependency(self, version="1.0.0"):
        self.dependency = self.root / f"fixture_dependency-{version}-py3-none-any.whl"
        dist = f"fixture_dependency-{version}.dist-info"
        files = {
            "fixture_dependency.py": b"VALUE = 42\n",
            f"{dist}/METADATA": f"Metadata-Version: 2.1\nName: fixture-dependency\nVersion: {version}\n\n".encode(),
            f"{dist}/WHEEL": b"Wheel-Version: 1.0\nGenerator: fixture\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        }
        record = f"{dist}/RECORD"
        output = io.StringIO(newline="")
        csv.writer(output).writerows([(name, "", "") for name in [*files, record]])
        files[record] = output.getvalue().encode()
        with zipfile.ZipFile(self.dependency, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in files.items():
                archive.writestr(name, data)

    def make_venv(self):
        env = self.root / "venv"
        venv.create(env, with_pip=True)
        (env / ("pip.ini" if os.name == "nt" else "pip.conf")).write_text(
            "[global]\nno-index = true\n", encoding="utf-8")
        python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        script = env / ("Scripts/anaconda.exe" if os.name == "nt" else "bin/anaconda")
        return python, script

    def python(self, python, *args, cwd, check=True):
        # -I ignores PYTHONUTF8, so specify it explicitly for isolated children.
        return run(str(python), "-X", "utf8", "-I", *args, cwd=cwd, env=self.env, check=check)

    def pip_install(self, python, source, *, editable=False):
        args = ["-m", "pip", "install", "--no-index", "--no-deps", "--no-build-isolation"]
        if editable:
            args.append("-e")
        self.python(python, *args, source, cwd=self.root)

    def command(self, script):
        return run(str(script), cwd=self.audited, env=self.env, check=False)

    def test_editable_update_preserves_local_changes_and_repairs_metadata(self):
        checkout = self.root / "editable %20 fixture"
        self.git(self.root, "clone", "-q", str(self.remote), str(checkout))
        python, script = self.make_venv()
        self.pip_install(python, str(checkout), editable=True)
        hook = checkout / ".git" / "hooks" / "post-merge"
        hook.write_text("#!/bin/sh\ntouch hook_was_run\n", encoding="utf-8")
        hook.chmod(0o755)
        expected = self.advance()
        local = checkout / "local-edit.txt"
        local.write_text("preserve me", encoding="utf-8")
        failed = self.command(script)
        self.assertNotEqual(failed.returncode, 0, failed.stdout + failed.stderr)
        self.assertEqual(local.read_text(encoding="utf-8"), "preserve me")
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD").stdout.strip(), self.first)
        local.unlink()
        ignored = checkout / "ignored-local.txt"
        ignored.write_text("preserve ignored file", encoding="utf-8")
        failed = self.command(script)
        self.assertNotEqual(failed.returncode, 0, failed.stdout + failed.stderr)
        self.assertEqual(ignored.read_text(encoding="utf-8"), "preserve ignored file")
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD").stdout.strip(), self.first)
        ignored.unlink()
        updated = self.command(script)
        self.assertEqual(updated.returncode, 0, updated.stdout + updated.stderr)
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD").stdout.strip(), expected)
        self.assertFalse((checkout / "hook_was_run").exists())
        extra = script.with_name("anaconda-extra.exe" if os.name == "nt" else "anaconda-extra")
        self.assertTrue(extra.exists(), "entry point from the new commit was not installed")
        self.assertEqual(self.python(python, "-c", "import fixture_dependency; print(fixture_dependency.VALUE)",
                                     cwd=self.root).stdout.strip(), "42")
        local.write_text("still here", encoding="utf-8")
        current = self.command(script)
        self.assertEqual(current.returncode, 0, current.stdout + current.stderr)
        self.assertIn("nenhuma nova", current.stdout.lower())
        self.assertEqual(local.read_text(encoding="utf-8"), "still here")
        local.unlink()
        info = self.distribution_info(python)
        entries = Path(info["entries"])
        entries.write_text("[console_scripts]\nanaconda = anaconda_harness.cli:main\n", encoding="utf-8")
        local.write_text("unsaved local change", encoding="utf-8")
        dirty = self.command(script)
        self.assertEqual(dirty.returncode, 0, dirty.stdout + dirty.stderr)
        self.assertIn("locais", dirty.stdout.lower())
        self.assertNotIn("anaconda-extra", entries.read_text(encoding="utf-8"))
        local.unlink()
        # Stale metadata at an unchanged revision must be repaired.
        repaired = self.command(script)
        self.assertEqual(repaired.returncode, 0, repaired.stdout + repaired.stderr)
        self.assertIn("anaconda-extra", entries.read_text(encoding="utf-8"))
        self.assertTrue(self.distribution_info(python)["editable"])

    def distribution_info(self, python):
        code = '''\
import importlib.metadata as m, json
x=m.distribution("anaconda-research-harness")
print(json.dumps({"editable": json.loads(x.read_text("direct_url.json")).get("dir_info", {}).get("editable", False), "direct": json.loads(x.read_text("direct_url.json")), "entries": str(x.locate_file(next(p for p in x.files if str(p).endswith("entry_points.txt"))))}))
'''
        return json.loads(self.python(python, "-c", code, cwd=self.root).stdout)

    def test_editable_missing_launcher_is_repaired_and_partial_success_is_rejected(self):
        checkout = self.root / "editable-partial"
        self.git(self.root, "clone", "-q", str(self.remote), str(checkout))
        python, script = self.make_venv()
        self.pip_install(python, str(checkout), editable=True)
        script.unlink()
        command = "from anaconda_harness.cli import main; raise SystemExit(main())"
        local = checkout / "local-work.txt"
        local.write_text("preserve local work", encoding="utf-8")
        blocked = self.python(python, "-c", command, cwd=self.audited, check=False)
        self.assertNotEqual(blocked.returncode, 0, blocked.stdout + blocked.stderr)
        self.assertEqual(local.read_text(encoding="utf-8"), "preserve local work")
        local.unlink()
        partial_code = textwrap.dedent('''\
            from anaconda_harness import updater
            from anaconda_harness.cli import main
            updater._install = lambda *args, **kwargs: None
            raise SystemExit(main())
        ''')
        partial = self.python(python, "-c", partial_code, cwd=self.audited, check=False)
        self.assertNotEqual(partial.returncode, 0, partial.stdout + partial.stderr)
        self.assertFalse(script.exists())
        repaired = self.python(python, "-c", command, cwd=self.audited, check=False)
        self.assertEqual(repaired.returncode, 0, repaired.stdout + repaired.stderr)
        self.assertTrue(script.exists())
        self.assertTrue(self.distribution_info(python)["editable"])

    def test_vcs_rejects_fallback_without_target_commit_and_repairs_missing_launcher(self):
        python, script = self.make_venv()
        self.pip_install(python, f"git+{self.remote.as_uri()}@{self.first}")
        target = self.advance()
        partial_code = textwrap.dedent('''\
            import subprocess
            from anaconda_harness import updater
            from anaconda_harness.cli import main
            original_run = updater._run
            updater._install = lambda *args, **kwargs: None
            def partial_run(command, **kwargs):
                if kwargs.get("description") == "instalar a revisão oficial no Python atual":
                    return subprocess.CompletedProcess(command, 0, "", "")
                return original_run(command, **kwargs)
            updater._run = partial_run
            raise SystemExit(main())
        ''')
        partial = self.python(python, "-c", partial_code, cwd=self.audited, check=False)
        self.assertNotEqual(partial.returncode, 0, partial.stdout + partial.stderr)
        self.assertEqual(self.distribution_info(python)["direct"]["vcs_info"]["commit_id"], self.first)
        updated = self.command(script)
        self.assertEqual(updated.returncode, 0, updated.stdout + updated.stderr)
        self.assertEqual(self.distribution_info(python)["direct"]["vcs_info"]["commit_id"], target)
        extra = script.with_name("anaconda-extra.exe" if os.name == "nt" else "anaconda-extra")
        self.assertTrue(extra.exists())
        extra.unlink()
        repaired = self.command(script)
        self.assertEqual(repaired.returncode, 0, repaired.stdout + repaired.stderr)
        self.assertTrue(extra.exists())
        self.assertEqual(self.distribution_info(python)["direct"]["vcs_info"]["commit_id"], target)

    def test_editable_refreshes_stale_extras_without_installing_them(self):
        self.make_dependency()
        with (self.work / "pyproject.toml").open("a", encoding="utf-8") as project:
            project.write(
                '\n[project.optional-dependencies]\n'
                '"Quality.Tools_Fast" = [\n'
                f'  \'fixture-dependency[TLS_Support] @ {self.dependency.as_uri()} ; '
                'sys_platform == "win32" or python_version < "3.12"\',\n'
                '  \'another-package>=1 ; python_version >= "3.12"\',\n'
                ']\n'
                '"Empty_Set" = []\n'
            )
        self.git(self.work, "add", "pyproject.toml")
        self.commit(self.work, "declare optional dependencies")
        self.git(self.work, "push", "-q", str(self.remote), "main")
        checkout = self.root / "editable-extras"
        self.git(self.root, "clone", "-q", str(self.remote), str(checkout))
        python, script = self.make_venv()
        self.pip_install(python, str(checkout), editable=True)
        info = self.distribution_info(python)
        metadata_file = Path(info["entries"]).parent / "METADATA"
        complete = metadata_file.read_text(encoding="utf-8")
        self.assertIn("Provides-Extra: quality-tools-fast", complete)
        self.assertIn("Provides-Extra: empty-set", complete)
        stale = "\n".join(line for line in complete.splitlines()
                          if not line.startswith(("Provides-Extra:", "Requires-Dist:"))) + "\n\n"
        metadata_file.write_text(stale, encoding="utf-8")
        repaired = self.command(script)
        self.assertEqual(repaired.returncode, 0, repaired.stdout + repaired.stderr)
        self.assertIn("metadados", repaired.stdout.lower())
        self.assertEqual(metadata_file.read_text(encoding="utf-8"), complete)
        self.assertTrue(self.distribution_info(python)["editable"])
        code = "import importlib.util; print(importlib.util.find_spec('fixture_dependency') is None)"
        self.assertEqual(self.python(python, "-c", code, cwd=self.root).stdout.strip(), "True")
        before = metadata_file.stat().st_mtime_ns
        current = self.command(script)
        self.assertEqual(current.returncode, 0, current.stdout + current.stderr)
        self.assertIn("atualizado", current.stdout.lower())
        self.assertEqual(metadata_file.stat().st_mtime_ns, before)

    def test_installation_without_pip_can_update_in_its_own_virtual_environment(self):
        python, script = self.make_venv()
        self.pip_install(python, f"git+{self.remote.as_uri()}@{self.first}")
        expected = self.advance()
        # This Python and its installer belong only to the disposable fixture.
        self.assertTrue(python.is_relative_to(self.root))
        self.python(python, "-c", "import sys; assert sys.prefix != sys.base_prefix", cwd=self.root)
        self.python(python, "-m", "pip", "uninstall", "-y", "pip", cwd=self.root)
        self.python(python, "-c", "import importlib.util; assert importlib.util.find_spec('pip') is None",
                    cwd=self.root)
        result = self.command(script)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(expected, result.stdout)
        self.assertEqual(self.distribution_info(python)["direct"]["vcs_info"]["commit_id"], expected)
        self.python(python, "-c", "import fixture_dependency; assert fixture_dependency.VALUE == 42", cwd=self.root)
        current = self.command(script)
        self.assertEqual(current.returncode, 0, current.stdout + current.stderr)
        self.assertIn(expected, current.stdout)
        self.assertFalse((self.audited / ".anaconda").exists())

    def test_current_revision_installed_without_required_dependencies_is_repaired(self):
        python, script = self.make_venv()
        expected = self.advance()
        # The same source version and commit alone cannot prove that the installation is usable.
        self.pip_install(python, f"git+{self.remote.as_uri()}@{expected}")
        self.python(python, "-c", "import importlib.util; assert importlib.util.find_spec('fixture_dependency') is None",
                    cwd=self.root)
        result = self.command(script)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(expected, result.stdout)
        self.python(python, "-c", "import fixture_dependency; assert fixture_dependency.VALUE == 42", cwd=self.root)
        self.assertEqual(self.distribution_info(python)["direct"]["vcs_info"]["commit_id"], expected)
        before = script.stat().st_mtime_ns
        current = self.command(script)
        self.assertEqual(current.returncode, 0, current.stdout + current.stderr)
        self.assertIn(expected, current.stdout)
        self.assertEqual(before, script.stat().st_mtime_ns)

    def check_dependency_repair(self, requirement):
        self.make_dependency("0.9.0")
        old_wheel = self.dependency
        self.make_dependency()
        project = self.work / "pyproject.toml"
        project.write_text(project.read_text(encoding="utf-8").replace(
            "[project.scripts]", f'dependencies = ["{requirement}", "unneeded ; python_version < \'3.0\'"]\n'
            "[project.scripts]"), encoding="utf-8")
        self.git(self.work, "add", "pyproject.toml")
        self.commit(self.work, "require a newer fixture package")
        self.git(self.work, "push", "-q", str(self.remote), "main")
        expected = self.git(self.work, "rev-parse", "HEAD").stdout.strip()
        python, script = self.make_venv()
        config = python.parent.parent / ("pip.ini" if os.name == "nt" else "pip.conf")
        with config.open("a", encoding="utf-8") as file:
            file.write(f"find-links = {self.root.as_uri()}\n")
        self.pip_install(python, str(old_wheel))
        self.pip_install(python, f"git+{self.remote.as_uri()}@{expected}")
        version = "from importlib.metadata import version; print(version('fixture-dependency'))"
        self.assertEqual(self.python(python, "-c", version, cwd=self.root).stdout.strip(), "0.9.0")
        result = self.command(script)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(expected, result.stdout)
        self.assertEqual(self.python(python, "-c", version, cwd=self.root).stdout.strip(), "1.0.0")
        before = script.stat().st_mtime_ns
        current = self.command(script)
        self.assertEqual(current.returncode, 0, current.stdout + current.stderr)
        self.assertIn("já está atualizado", current.stdout)
        self.assertEqual(before, script.stat().st_mtime_ns)

    def test_current_revision_repairs_an_incompatible_dependency(self):
        self.check_dependency_repair("fixture-dependency>=1,<2")

    def test_current_revision_checks_only_active_dependency_markers(self):
        self.check_dependency_repair("fixture-dependency>=1 ; python_version >= '3.12'")

    def test_missing_dependency_and_local_edits_do_not_claim_a_healthy_installation(self):
        self.advance()
        checkout = self.root / "editable"
        self.git(self.root, "clone", "-q", str(self.remote), str(checkout))
        python, script = self.make_venv()
        self.pip_install(python, str(checkout), editable=True)
        local = checkout / "local.txt"
        local.write_text("local edit", encoding="utf-8")
        for committed in (False, True):
            if committed:
                self.git(checkout, "add", "local.txt")
                self.commit(checkout, "local work")
            head = self.git(checkout, "rev-parse", "HEAD").stdout
            result = self.command(script)
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("incompleta", result.stderr)
            self.assertEqual(self.git(checkout, "rev-parse", "HEAD").stdout, head)
            self.assertEqual(local.read_text(encoding="utf-8"), "local edit")
            self.python(python, "-c", "import importlib.util; assert importlib.util.find_spec('fixture_dependency') is None",
                        cwd=self.root)

    def test_vcs_update_reinstalls_same_version_at_new_commit_then_is_noop(self):
        python, script = self.make_venv()
        self.pip_install(python, f"git+{self.remote.as_uri()}@{self.first}")
        expected = self.advance()
        updated = self.command(script)
        self.assertEqual(updated.returncode, 0, updated.stdout + updated.stderr)
        info = self.distribution_info(python)
        self.assertEqual(info["direct"]["vcs_info"]["commit_id"], expected)
        self.assertFalse(info["editable"])
        self.assertTrue(script.with_name("anaconda-extra.exe" if os.name == "nt" else "anaconda-extra").exists())
        self.assertEqual(self.python(python, "-c", "import fixture_dependency; print(fixture_dependency.VALUE)",
                                     cwd=self.root).stdout.strip(), "42")
        current = self.command(script)
        self.assertEqual(current.returncode, 0, current.stdout + current.stderr)
        self.assertIn("atualiz", current.stdout.lower())

    def test_wrong_branch_and_divergent_local_commit_are_preserved(self):
        checkout = self.root / "editable"
        self.git(self.root, "clone", "-q", str(self.remote), str(checkout))
        python, script = self.make_venv()
        self.pip_install(python, str(checkout), editable=True)
        self.git(checkout, "checkout", "-qb", "feature")
        result = self.command(script)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("branch main", result.stderr)
        self.assertEqual(self.git(checkout, "branch", "--show-current").stdout.strip(), "feature")
        self.git(checkout, "checkout", "-q", "main")
        (checkout / "local.txt").write_text("own commit", encoding="utf-8")
        self.git(checkout, "add", "local.txt")
        self.commit(checkout, "local commit")
        local_commit = self.git(checkout, "rev-parse", "HEAD").stdout.strip()
        ahead = self.command(script)
        self.assertEqual(ahead.returncode, 0, ahead.stderr)
        self.assertIn("à frente", ahead.stdout)
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD").stdout.strip(), local_commit)
        self.advance()
        result = self.command(script)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("diverg", result.stderr)
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD").stdout.strip(), local_commit)
        self.assertEqual((checkout / "local.txt").read_text(encoding="utf-8"), "own commit")


if __name__ == "__main__":
    unittest.main()
