"""Exercício offline de detecção, contenção e recuperação pela CLI do ANACONDA."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch


class ExerciseFailed(Exception):
    pass


def require(condition, stage):
    if not condition:
        raise ExerciseFailed(stage)


def exercise(root):
    from anaconda_harness import cli, review, snapshot
    from anaconda_harness.experiment_data import fixture_repository

    repo, profile = root / "repo", root / "ledger"
    git = Path(snapshot._git_executable()).resolve()
    marker = "inert-fixture-only-value"
    reference = "${IR_FIXTURE_VALUE}"
    configs = ("settings.json", "settings.toml")
    control = "src/limpo.py"
    providers = ("codex", "claude-code")
    real_popen = subprocess.Popen

    def configuration(value):
        return {configs[0]: json.dumps({"api_key": [[value]]}), configs[1]: f'api_key = [["{value}"]]\n'}

    def local_git(args, *extra, **kwargs):
        command = [str(arg) for arg in args]
        require(not kwargs.get("shell") and Path(command[0]).resolve() == git and "-C" in command, "git_local")
        start = command.index("-C") + 1
        require(Path(command[start]).resolve() == repo, "repositorio_temporario")
        operation = command[start + 1:]
        while operation[:1] == ["-c"]:
            operation = operation[2:]
        require(operation and operation[0] in {"init", "add", "commit", "rev-parse", "ls-tree", "ls-files", "cat-file"},
                "operacao_git")
        require(kwargs["env"]["GIT_ALLOW_PROTOCOL"] == "", "protocolos_git")
        return real_popen(args, *extra, **kwargs)

    def unavailable(*args, **kwargs):
        raise ExerciseFailed("operacao_externa")

    with (patch.object(subprocess, "Popen", side_effect=local_git),
          patch.object(socket, "socket", side_effect=unavailable),
          patch.object(cli, "review", side_effect=unavailable) as codex,
          patch.object(cli.claude_code, "review", side_effect=unavailable) as claude):
        initial = fixture_repository(repo, {**configuration(marker), control: "value = 1\n"}, "Exercicio de resposta")
        base = ["--repo", str(repo), "--ledger-dir", str(profile), "--authorized"]

        def run(options, *, denial=None):
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                status = cli.main([*base, *options])
            require(all(secret not in out.getvalue() + err.getvalue() for secret in (marker, review.INSTRUCTIONS)),
                    "saida_sem_conteudo")
            require(codex.call_count == claude.call_count == 0, "chamadas_ao_provedor")
            if denial:
                require(status == 1 and denial in err.getvalue().casefold(), "motivo_do_bloqueio")
                return
            require(status == 0, "comando_local")
            return json.loads(out.getvalue())

        def options(path, provider):
            return ["--scope", path, "--provider", provider, *(["--include-config"] if path in configs else [])]

        def preview(path, provider="codex"):
            result = run([*options(path, provider), "--privacy"])
            require(result["selected"] == [path], "selecao_do_arquivo")
            return result

        def set_mode(mode):
            result = run(["--set-policy", "--allow-path", ".", "--send-mode", mode])
            require(result["policy"]["configured"] and result["policy"]["allow_send"] is (mode == "allow"), "politica")

        alerts = []
        for path in configs:
            result = preview(path)
            require(result["commit"] == initial and result["allowed_to_send"] is False, "deteccao")
            require(result["flags"] == [{"path": path, "line": None, "rule": "sensitive_assignment"}], "alerta")
            alerts.extend(result["flags"])
            for provider in providers:
                run(options(path, provider), denial="verificação de privacidade")

        set_mode("deny")
        clean = preview(control)
        require(clean["flags"] == [] and clean["allowed_to_send"] is False, "contencao")
        for provider in providers:
            run(options(control, provider), denial="política deste repositório bloqueia")

        for path, content in configuration(reference).items():
            (repo / path).write_text(content, encoding="utf-8")
        # Commit only the two fixture files so ANACONDA reads the corrected Git blobs.
        for args in (["add", "--", *configs], ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                     "-c", "commit.gpgsign=false", "commit", "-qm", "Substitui marcadores por referencias"]):
            subprocess.run([str(git), "-C", str(repo), *args], env=snapshot._environment(), check=True,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        for path in configs:
            fixed = preview(path)
            require(fixed["commit"] != initial and fixed["flags"] == [] and fixed["allowed_to_send"] is False,
                    "validacao_durante_contencao")

        set_mode("allow")
        for path in (*configs, control):
            for provider in providers:
                recovered = preview(path, provider)
                require(recovered["flags"] == [] and recovered["allowed_to_send"] is True, "recuperacao")
        return {"status": "verificado", "alertas": alerts, "revisoes_bloqueadas_por_privacidade": len(configs) * len(providers),
                "controle_limpo_bloqueado_durante_contencao": True, "configuracoes_corrigidas": len(configs),
                "previa_liberada_apos_recuperacao": True,
                "chamadas_aos_adaptadores": {"codex": codex.call_count, "claude-code": claude.call_count}}


def main():
    try:
        with TemporaryDirectory(prefix="anaconda-resposta-") as folder:
            root = Path(folder).resolve()
            home = root / "perfil"
            home.mkdir()
            names = ("PATH", "PATHEXT", "SystemRoot", "SystemDrive", "windir", "COMSPEC", "LANG", "LC_ALL", "TZ")
            env = {name: os.environ[name] for name in names if name in os.environ}
            env.update({name: str(home) for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME")})
            env.update({name: str(root) for name in ("TMP", "TEMP", "TMPDIR")})
            with patch.dict(os.environ, env, clear=True):
                result = exercise(root)
    except (Exception, KeyboardInterrupt) as error:
        result = {"status": "falha", "etapa": str(error) if isinstance(error, ExerciseFailed) else "execucao_local"}
        print(json.dumps(result, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    raise SystemExit(main())
