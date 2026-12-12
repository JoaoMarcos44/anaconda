"""Lenses and fault classes in the console and CLI, always behind the existing send gates. No real provider."""
from __future__ import annotations

from contextlib import nullcontext, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from anaconda_harness import cli, lens_ui
from anaconda_harness.ledger import classes_do_achado
from anaconda_harness.provenance import Reply


FONTE = "import subprocess\n\n\ndef rodar(cmd):\n    return subprocess.run(cmd, shell=True)\n"


class CatalogoCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="catalogo-cli-", dir=Path.cwd())
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        previous = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        git_env = patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                                          "GIT_TERMINAL_PROMPT": "0"})
        git_env.start()
        self.addCleanup(git_env.stop)
        self.repo = self.repository({"src/app.py": FONTE, "src/estilo.css": "texto livre\n",
                                     "fora/b.py": "subprocess.run(x, shell=True)\n"})
        self.data = self.root / "perfil"
        self.envios = []

    def repository(self, files):
        repo = self.root / "repo"
        repo.mkdir()

        def git(*args):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

        git("init", "-q")
        git("config", "core.autocrlf", "false")
        for path, text in files.items():
            dest = repo.joinpath(*path.split("/"))
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8", newline="\n")
        git("add", ".")
        git("-c", "user.name=Synthetic Fixture", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", "commit", "-qm", "fixture")
        return repo

    def falso(self, selected, model, _blue, *, skill=None, case_focus=None):
        self.envios.append((dict(selected), case_focus))
        answer = {"summary": "Revisão sintética.", "limitations": [], "findings": [
            {"path": "src/app.py", "line": 5, "quote": "return subprocess.run(cmd, shell=True)",
             "observation": "Hipótese sintética.", "recommendation": "Conferir."}]}
        return Reply(json.dumps(answer), None, {"reported_model": model})

    def cli(self, args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(cli, "review", side_effect=self.falso), \
             patch("anaconda_harness.codex.require_identity_transport"), \
             redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli.main(list(args))
        return code, stdout.getvalue(), stderr.getvalue()

    def console(self, commands, *, reviewer=True):
        stdout, stderr = io.StringIO(), io.StringIO()
        sequence = iter(commands)

        def read_input(_prompt):
            try:
                return next(sequence)
            except StopIteration:
                raise EOFError from None

        transport = patch("anaconda_harness.codex.require_identity_transport") if reviewer else nullcontext()
        with transport, patch("builtins.input", side_effect=read_input), \
             patch.object(cli, "review", side_effect=self.falso), \
             redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli.main(["--console", "--ledger-dir", str(self.data)])
        return code, stdout.getvalue(), stderr.getvalue()

    def base(self, *extra):
        return ["--repo", str(self.repo), "--scope", "src", "--ledger-dir", str(self.data),
                "--model", "fixture-model", *extra]

    # Subcomando e listagem
    def test_subcomando_lentes_lista_lentes_e_cobertura(self):
        code, out, err = self.cli(["lentes"])
        self.assertEqual(code, 0, err)
        for ident in ("injecao", "caminho", "desserializacao", "ssrf_xxe_redirect", "segredos"):
            self.assertIn(ident, out)
        self.assertIn("CWE-89", out)
        code, out, err = self.cli(["lentes", "--cobertura"])
        self.assertEqual(code, 0, err)
        self.assertRegex(out, r"injecao\s.*\d+/\d+")
        self.assertRegex(out, r"xss\s.*0/\d+")
        self.assertEqual(self.envios, [])

    def test_cobertura_fora_de_lentes_e_rejeitada(self):
        code, _, err = self.cli(["ajuda", "--cobertura"])
        self.assertEqual(code, 1)
        self.assertIn("--cobertura", err)

    # Gates
    def test_lente_sem_authorized_nao_envia_nada(self):
        for extra in (["--lente", "injecao"], ["--lentes-auto"], ["--lente", "CWE-89", "--plan"]):
            with self.subTest(extra=extra):
                code, _, err = self.cli(self.base(*extra))
                self.assertEqual(code, 1)
                self.assertIn("--authorized", err)
        self.assertEqual(self.envios, [])
        self.assertFalse(self.data.exists())

    def test_lente_exige_operacao_compativel(self):
        for extra in (["--analyze"], ["--index"], ["--search", "x"], ["--policy"]):
            with self.subTest(extra=extra):
                code, _, err = self.cli(self.base("--authorized", "--lente", "injecao", *extra))
                self.assertEqual(code, 1)
                self.assertIn("--lente", err)
        code, _, err = self.cli(["--lente", "injecao", "--authorized", "pergunta livre"])
        self.assertEqual(code, 1)
        code, _, err = self.cli(self.base("--authorized", "--lente", "inexistente", "--plan"))
        self.assertEqual(code, 1)
        self.assertIn("Lente desconhecida", err)
        self.assertEqual(self.envios, [])

    def test_politica_que_bloqueia_envio_vale_com_lente(self):
        code, _, err = self.cli(["--repo", str(self.repo), "--ledger-dir", str(self.data), "--authorized",
                                 "--set-policy", "--allow-path", "src", "--send-mode", "deny"])
        self.assertEqual(code, 0, err)
        code, _, err = self.cli(self.base("--authorized", "--lente", "injecao"))
        self.assertEqual(code, 1)
        self.assertIn("bloqueia o envio", err)
        self.assertEqual(self.envios, [])

    # Foco da lente pelo case_focus
    def test_lente_explicita_entra_no_prompt_e_no_registro(self):
        code, out, err = self.cli(self.base("--authorized", "--lente", "CWE-89"))
        self.assertEqual(code, 0, err)
        (selected, focus), = self.envios
        self.assertEqual(set(selected), {"src/app.py", "src/estilo.css"})
        self.assertIn("[injecao]", focus["lentes"])
        self.assertNotIn("hypothesis", focus)
        report = json.loads(out)
        self.assertEqual(report["lenses"], ["injecao"])
        self.assertNotIn("investigation_focus", report)

    def test_lentes_auto_seleciona_no_inventario_autorizado(self):
        code, out, err = self.cli(self.base("--authorized", "--lentes-auto", "--plan"))
        self.assertEqual(code, 0, err)
        plan = json.loads(out)
        selecao = plan["lens_selection"]
        self.assertEqual([item["lente"] for item in selecao["lentes"]], ["injecao"])
        self.assertIn("src/app.py:5 (sink)", selecao["lentes"][0]["sinais"])
        self.assertIn("src/estilo.css", selecao["omitidas"])
        self.assertNotIn("fora/b.py", out)
        self.assertEqual(plan["lenses"], ["injecao"])
        self.assertEqual(self.envios, [])

    def test_previa_de_privacidade_vincula_a_lente(self):
        sem = json.loads(self.cli(self.base("--authorized", "--privacy"))[1])
        com = json.loads(self.cli(self.base("--authorized", "--privacy", "--lente", "injecao"))[1])
        self.assertNotEqual(sem["selection_id"], com["selection_id"])
        code, _, err = self.cli(self.base("--authorized", "--lente", "caminho",
                                          f"--expect-selection={com['selection_id']}"))
        self.assertEqual(code, 1)
        self.assertIn("mudou", err)
        self.assertEqual(self.envios, [])

    # Console
    def test_console_investigar_classe_com_lente_e_auditar_com_confirmacao(self):
        code, out, err = self.console([f'/repo "{self.repo}"', "/escopo src", "/investigar CWE-89",
                                       "/auditar", "não", "/auditar", "sim", "/sair"])
        self.assertEqual(code, 0, err)
        self.assertIn("Lente injecao ativada", out)  # summary on screen; the lens text stays in the prompt below
        self.assertIn("Cancelado. Nada foi enviado.", out)
        (selected, focus), = self.envios
        self.assertIn("[injecao]", focus["lentes"])

    def test_console_classe_sem_lente_e_hipotese_humana(self):
        code, out, err = self.console([f'/repo "{self.repo}"', "/escopo src", "/investigar CWE-79",
                                       "/investigar CWE-208", "/investigar CWE-208 criar", "não",
                                       "/investigar CWE-208 criar", "sim", "/caso", "/sair"])
        self.assertEqual(code, 0, err)
        self.assertIn("CWE-79", out)
        self.assertIn("estatico", out)
        self.assertIn("sem lente", out)
        self.assertIn("verificação humana", out)
        self.assertIn("Cancelado. Nada foi registrado.", out)
        self.assertRegex(out, r"investigation_[0-9a-f]{32}")
        self.assertIn("CWE-208", out.split("/caso")[-1] if "/caso" in out else out)
        self.assertEqual(self.envios, [])

    def test_investigar_criar_em_classe_com_lente_e_rejeitado_sem_mudar_lentes(self):
        session = SimpleNamespace(lentes=())
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "tem lente"):
            lens_ui.handle_investigate(session, "CWE-89 criar")
        self.assertEqual(session.lentes, ())

    def test_investigar_classe_estatica_sem_lente_mostra_cobertura_e_indice(self):
        session = SimpleNamespace(lentes=("caminho",))
        saida = io.StringIO()
        with redirect_stdout(saida):
            lens_ui.handle_investigate(session, "CWE-862")
        out = saida.getvalue()
        self.assertIn("sem lente nesta versão", out)
        self.assertIn("Índice de lentes", out)
        self.assertIn("authz 0/", out)
        self.assertEqual(session.lentes, ("caminho",))
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "Somente classes dinâmicas"):
            lens_ui.handle_investigate(session, "CWE-862 criar")
        self.assertEqual(session.lentes, ("caminho",))

    def test_console_lentes_auto_e_off(self):
        code, out, err = self.console([f'/repo "{self.repo}"', "/escopo src", "/lentes auto", "/lentes",
                                       "/lentes off", "/lentes", "/lentes cobertura", "/sair"])
        self.assertEqual(code, 0, err)
        self.assertIn("src/app.py:5", out)
        self.assertIn("src/estilo.css", out)
        self.assertIn("Lentes ativas: injecao", out)
        self.assertIn("Lentes ativas: nenhuma", out)
        self.assertEqual(self.envios, [])

    def test_console_classificar_achado(self):
        code, out, err = self.console([f'/repo "{self.repo}"', "/escopo src", "/auditar", "sim", "/sair"])
        self.assertEqual(code, 0, err)
        finding_id = "finding_" + re.search(r"finding\\?_([0-9a-f]{64})", out).group(1)
        code, out, err = self.console([f'/repo "{self.repo}"', f"/classificar {finding_id} CWE-78",
                                       f"/classificar {finding_id} CWE-999999", "/sair"], reviewer=False)
        self.assertEqual(code, 0, err)
        self.assertIn("CWE-78", out)
        self.assertIn("fora do catálogo", out)
        self.assertEqual([c["class_id"] for c in classes_do_achado(self.data, finding_id)], ["CWE-78"])


if __name__ == "__main__":
    unittest.main()
