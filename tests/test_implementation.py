"""Modo patch: /implementar, /validar, /aplicar, /descartar, /patches e CLI, só com transporte falso."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import sqlite3
import subprocess
from unittest.mock import patch

import pytest

from anaconda_harness import cli, implementation, ledger
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.provenance import Reply
from anaconda_harness.snapshot import _environment, _git_executable


CALC = "def soma(a, b):\n    return a - b\n"
ARQUIVOS = {
    "calc.py": CALC,
    "tests/test_base.py": "from calc import soma\n\n\ndef test_existe():\n    assert callable(soma)\n",
    "benchmarks/avaliador.py": "LIMIAR = 1\n",
}
DIFF_CALC = ("diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n"
             "@@ -1,2 +1,2 @@\n def soma(a, b):\n-    return a - b\n+    return a {op} b\n")
DIFF_TESTE = ("diff --git a/tests/test_soma_novo.py b/tests/test_soma_novo.py\nnew file mode 100644\n"
              "--- /dev/null\n+++ b/tests/test_soma_novo.py\n@@ -0,0 +1,5 @@\n+from calc import soma\n+\n+\n"
              "+def test_soma():\n+    assert soma(2, 3) == 5\n")
DIFF_PROTEGIDO = ("diff --git a/benchmarks/avaliador.py b/benchmarks/avaliador.py\n--- a/benchmarks/avaliador.py\n"
                  "+++ b/benchmarks/avaliador.py\n@@ -1 +1 @@\n-LIMIAR = 1\n+LIMIAR = 0\n")


def resposta(diff: str) -> str:
    cabecalho = {"justificativa": "Corrige a soma.", "arquivos_tocados": ["calc.py"],
                 "testes_novos": ["tests/test_soma_novo.py"], "riscos": []}
    return json.dumps(cabecalho) + "\n<<<PATCH\n" + diff.rstrip("\n") + "\nPATCH>>>"


BOM = resposta(DIFF_CALC.format(op="+") + DIFF_TESTE)


@pytest.fixture
def ambiente(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repo = tmp_path / "repo"
    fixture_repository(repo, ARQUIVOS, "base")
    return repo, tmp_path / "perfil"


def git(repo, *args) -> str:
    return subprocess.check_output([_git_executable(), "-C", str(repo), *args], env=_environment(), text=True)


def rodar(args, entradas=(), *, texto=BOM, interativo=True):
    envios, saida, erro = [], io.StringIO(), io.StringIO()
    fila = iter(entradas)

    def entrada(_prompt):
        try:
            return next(fila)
        except StopIteration:
            raise EOFError from None

    def transporte(prompt, model, blue, *, schema=None, execution=None):
        envios.append((prompt, model, schema))
        return texto, {"input_tokens": 10, "output_tokens": 5}

    with patch("builtins.input", side_effect=entrada), \
         patch("anaconda_harness.codex.complete", side_effect=transporte), \
         patch("anaconda_harness.patch_ui._interativo", return_value=interativo), \
         redirect_stdout(saida), redirect_stderr(erro):
        codigo = cli.main(list(args))
    return codigo, saida.getvalue(), erro.getvalue(), envios


def base(repo, perfil, *extra):
    return ["--repo", str(repo), "--scope", ".", "--ledger-dir", str(perfil), *extra]


def console(repo, perfil, entradas, **kwargs):
    return rodar(base(repo, perfil, "--console"), entradas, **kwargs)


def unico_patch(perfil) -> dict:
    registros = ledger.patches(perfil)
    assert len(registros) == 1
    return registros[0]


def test_implementar_exibe_diff_e_nao_executa_antes_da_revisao(ambiente):
    repo, perfil = ambiente
    with patch("anaconda_harness.implementation._verificar_em_worktree",
               side_effect=AssertionError("código do candidato executado antes da revisão")) as executar:
        codigo, out, err, envios = console(repo, perfil, ["/implementar corrigir a soma", "sim", "/sair"])
    assert codigo == 0, err
    assert len(envios) == 1 and "corrigir a soma" in envios[0][0] and "ALVO: calc.py" in envios[0][0]
    assert "bytes" in out and "tokens" in out and "calc.py" in out
    registro = unico_patch(perfil)
    assert registro["estado"] == "PROPOSTO" and "testes" not in registro["desfechos"]
    assert "+    return a + b" in out and "Nenhum código do patch foi executado" in out
    assert (repo / "calc.py").read_text("utf-8") == CALC
    assert not (repo / "tests" / "test_soma_novo.py").exists()
    assert git(repo, "worktree", "list").count("\n") == 1
    executar.assert_not_called()


def test_implementar_recusado_nada_envia_nem_registra(ambiente):
    repo, perfil = ambiente
    codigo, out, err, envios = console(repo, perfil, ["/implementar corrigir a soma", "não", "/sair"])
    assert envios == []
    assert "Nada foi enviado" in out
    assert ledger.patches(perfil) == []


def test_politica_sem_envio_bloqueia_implementar(ambiente):
    repo, perfil = ambiente
    codigo, _, err, _ = rodar(["--repo", str(repo), "--ledger-dir", str(perfil), "--authorized", "--set-policy",
                               "--allow-path", ".", "--send-mode", "deny"])
    assert codigo == 0, err
    _, out, _, envios = console(repo, perfil, ["/implementar corrigir a soma", "sim", "/sair"])
    assert envios == [] and "bloqueia o envio" in out


def test_patch_em_arquivo_protegido_e_rejeitado_de_ponta_a_ponta(ambiente):
    repo, perfil = ambiente
    _, out, _, envios = console(repo, perfil, ["/implementar baixar o limiar", "sim", "/sair"],
                                texto=resposta(DIFF_PROTEGIDO + DIFF_TESTE))
    assert len(envios) == 1
    registro = unico_patch(perfil)
    assert registro["estado"] == "REJEITADO"
    assert any("arquivo protegido: benchmarks/avaliador.py" in m for m in registro["desfechos"]["motivos"])
    assert "arquivo protegido" in out
    assert (repo / "benchmarks" / "avaliador.py").read_text("utf-8") == "LIMIAR = 1\n"


def test_testes_reprovados_rejeitam_o_patch(ambiente):
    repo, perfil = ambiente
    pid = propor(repo, perfil, texto=resposta(DIFF_CALC.format(op="*") + DIFF_TESTE))
    _, out, _, _ = console(repo, perfil, [f"/validar {pid}", "sim", pid[6:14], "/sair"])
    registro = unico_patch(perfil)
    assert registro["estado"] == "REJEITADO"
    assert registro["desfechos"]["testes"]["codigo"] != 0
    assert "REJEITADO" in out


def test_resposta_malformada_rejeita(ambiente):
    repo, perfil = ambiente
    console(repo, perfil, ["/implementar corrigir a soma", "sim", "/sair"], texto="sem patch")
    assert unico_patch(perfil)["estado"] == "REJEITADO"


def test_arquivo_novo_que_nao_e_teste_e_rejeitado(ambiente):
    repo, perfil = ambiente
    novo = DIFF_TESTE.replace("tests/test_soma_novo.py", "tests/ajuda.py")
    console(repo, perfil, ["/implementar corrigir a soma", "sim", "/sair"],
            texto=resposta(DIFF_CALC.format(op="+") + novo))
    registro = unico_patch(perfil)
    assert registro["estado"] == "REJEITADO"
    assert any("não é teste" in m for m in registro["desfechos"]["motivos"])


def propor(repo, perfil, *, texto=BOM) -> str:
    console(repo, perfil, ["/implementar corrigir a soma", "sim", "/sair"], texto=texto)
    registro = unico_patch(perfil)
    assert registro["estado"] == "PROPOSTO"
    return registro["id"]


def validar(repo, perfil) -> str:
    pid = propor(repo, perfil)
    console(repo, perfil, [f"/validar {pid}", "sim", pid[6:14], "/sair"])
    assert unico_patch(perfil)["estado"] == "VALIDADO"
    return pid


def test_validar_exige_id_revisado_antes_de_alcancar_o_executor(ambiente):
    repo, perfil = ambiente
    pid = propor(repo, perfil)
    with patch("anaconda_harness.implementation._verificar_em_worktree") as executar:
        with pytest.raises(ValueError, match="revisão separada"):
            implementation.validar(perfil, repo, pid, reviewed_patch_id="patch_" + "0" * 32)
    executar.assert_not_called()
    assert unico_patch(perfil)["estado"] == "PROPOSTO"


def test_validar_sem_terminal_exige_confirmacao_separada(ambiente):
    repo, perfil = ambiente
    pid = propor(repo, perfil)
    with patch("anaconda_harness.implementation._verificar_em_worktree") as executar:
        _, out, _, _ = console(repo, perfil, [f"/validar {pid}", "/sair"], interativo=False)
    assert "--yes-i-reviewed" in out and unico_patch(perfil)["estado"] == "PROPOSTO"
    executar.assert_not_called()


def test_validar_reexibe_diff_confirma_id_e_preserva_o_fluxo_legitimo(ambiente):
    repo, perfil = ambiente
    pid = propor(repo, perfil)

    _, out, err, envios = console(repo, perfil, [f"/validar {pid}", "sim", pid[6:14], "/sair"])

    assert not err and envios == [] and "+    return a + b" in out
    registro = unico_patch(perfil)
    assert registro["estado"] == "VALIDADO" and registro["desfechos"]["testes"]["codigo"] == 0
    assert (repo / "calc.py").read_text("utf-8") == CALC
    assert not (repo / "tests" / "test_soma_novo.py").exists()


def test_aplicar_exige_dupla_confirmacao_e_aplica_so_na_arvore(ambiente):
    repo, perfil = ambiente
    pid = validar(repo, perfil)
    cabeca = git(repo, "rev-parse", "HEAD")
    _, out, err, envios = console(repo, perfil, [f"/aplicar {pid}", "sim", pid[6:14], "/sair"])
    assert envios == []
    assert "return a + b" in (repo / "calc.py").read_text("utf-8")
    assert (repo / "tests" / "test_soma_novo.py").exists()
    assert git(repo, "rev-parse", "HEAD") == cabeca
    assert git(repo, "diff", "--cached", "--name-only") == ""
    assert unico_patch(perfil)["estado"] == "APLICADO"
    assert "APLICADO" in out


def test_aplicar_por_id_curto_com_id_errado_recusa(ambiente):
    repo, perfil = ambiente
    pid = validar(repo, perfil)
    _, out, _, _ = console(repo, perfil, [f"/aplicar {pid[6:14]}", "sim", "00000000", "/sair"])
    assert (repo / "calc.py").read_text("utf-8") == CALC
    assert unico_patch(perfil)["estado"] == "VALIDADO"
    assert "cancelada" in out


def test_aplicar_recusa_se_head_mudou(ambiente):
    repo, perfil = ambiente
    pid = validar(repo, perfil)
    (repo / "outro.py").write_text("X = 1\n", encoding="utf-8")
    git(repo, "add", "outro.py")
    git(repo, "-c", "user.name=F", "-c", "user.email=f@example.invalid", "commit", "-qm", "novo")
    _, out, _, _ = console(repo, perfil, [f"/aplicar {pid}", "sim", pid[6:14], "/sair"])
    assert "HEAD mudou" in out
    assert (repo / "calc.py").read_text("utf-8") == CALC
    assert unico_patch(perfil)["estado"] == "VALIDADO"


def test_aplicar_recusa_registro_adulterado(ambiente):
    repo, perfil = ambiente
    pid = validar(repo, perfil)
    registro = unico_patch(perfil)
    desfechos = {**registro["desfechos"], "diff": registro["desfechos"]["diff"].replace("a + b", "a ** b")}
    with sqlite3.connect(ledger._store(perfil).path) as conn:
        conn.execute("UPDATE anaconda_patches SET desfechos=? WHERE id=?", (json.dumps(desfechos), pid))
    _, out, _, _ = console(repo, perfil, [f"/aplicar {pid}", "sim", pid[6:14], "/sair"])
    assert "integridade" in out
    assert (repo / "calc.py").read_text("utf-8") == CALC


def test_aplicar_sem_terminal_interativo_recusa(ambiente):
    repo, perfil = ambiente
    pid = validar(repo, perfil)
    _, out, _, _ = console(repo, perfil, [f"/aplicar {pid}", "sim", pid[6:14], "/sair"], interativo=False)
    assert "--yes-i-reviewed" in out
    assert (repo / "calc.py").read_text("utf-8") == CALC


def test_descartar_e_listar(ambiente):
    repo, perfil = ambiente
    pid = validar(repo, perfil)
    _, out, _, _ = console(repo, perfil, ["/patches", f"/descartar {pid}", "/patches", f"/aplicar {pid}", "/sair"])
    assert pid[6:14] in out and "DESCARTADO" in out
    assert unico_patch(perfil)["estado"] == "DESCARTADO"
    assert (repo / "calc.py").read_text("utf-8") == CALC


def test_descartar_proposta_nao_executa_o_candidato(ambiente):
    repo, perfil = ambiente
    pid = propor(repo, perfil)
    with patch("anaconda_harness.implementation._verificar_em_worktree") as executar:
        _, out, _, _ = console(repo, perfil, [f"/descartar {pid}", "/sair"])
    assert "DESCARTADO" in out and unico_patch(perfil)["estado"] == "DESCARTADO"
    executar.assert_not_called()


def test_cli_implementar_sem_authorized_nada_envia(ambiente):
    repo, perfil = ambiente
    codigo, _, err, envios = rodar(base(repo, perfil, "implementar", "corrigir a soma"), ["sim"])
    assert codigo != 0 and "--authorized" in err
    assert envios == [] and ledger.patches(perfil) == []


def test_cli_implementar_authorized_e_aplicar_com_yes_i_reviewed(ambiente):
    repo, perfil = ambiente
    codigo, _, err, envios = rodar(base(repo, perfil, "--authorized", "--testes", "tests/test_base.py",
                                        "implementar", "corrigir a soma"))
    assert codigo == 0, err
    assert len(envios) == 1
    registro = unico_patch(perfil)
    assert registro["estado"] == "PROPOSTO" and registro["desfechos"]["testes_solicitados"] == ["tests/test_base.py"]
    pid = registro["id"]
    codigo, _, err, _ = rodar(["--repo", str(repo), "--ledger-dir", str(perfil),
                               "--yes-i-reviewed", pid, "validar", pid], interativo=False)
    assert codigo == 0, err
    registro = unico_patch(perfil)
    assert registro["estado"] == "VALIDADO"
    assert "tests/test_base.py" in registro["desfechos"]["testes"]["comando"]
    codigo, _, err, _ = rodar(["--repo", str(repo), "--ledger-dir", str(perfil), "aplicar", pid], interativo=False)
    assert codigo != 0 and "--yes-i-reviewed" in err
    codigo, _, err, _ = rodar(["--repo", str(repo), "--ledger-dir", str(perfil), "--authorized", "aplicar", pid],
                              interativo=False)
    assert codigo != 0
    codigo, _, err, _ = rodar(["--repo", str(repo), "--ledger-dir", str(perfil), "--yes-i-reviewed", pid[6:14],
                               "aplicar", pid], interativo=False)
    assert codigo != 0 and (repo / "calc.py").read_text("utf-8") == CALC
    codigo, _, err, _ = rodar(["--repo", str(repo), "--ledger-dir", str(perfil), "--yes-i-reviewed", pid,
                               "aplicar", pid], interativo=False)
    assert codigo == 0, err
    assert "return a + b" in (repo / "calc.py").read_text("utf-8")
    assert unico_patch(perfil)["estado"] == "APLICADO"


def test_cli_opcoes_de_patch_fora_do_comando_sao_recusadas(ambiente):
    repo, perfil = ambiente
    codigo, _, err, _ = rodar(base(repo, perfil, "--authorized", "--yes-i-reviewed", "patch_" + "0" * 32,
                                   "implementar", "x"))
    assert codigo != 0
    codigo, _, err, _ = rodar(base(repo, perfil, "--testes", "tests", "aplicar", "patch_" + "0" * 32))
    assert codigo != 0


def test_claude_code_usa_o_mesmo_transporte_da_conversa(ambiente):
    repo, perfil = ambiente
    chamadas = []

    def completo(prompt, model, *, authorized=False):
        chamadas.append(authorized)
        return Reply(BOM, None, {"requested_model": model, "reported_model": model})

    with patch("anaconda_harness.claude_code.complete", side_effect=completo):
        codigo, _, err, envios = rodar(base(repo, perfil, "--authorized", "--provider", "claude-code",
                                            "--model", "fixture-model", "implementar", "corrigir a soma"))
    assert codigo == 0, err
    assert chamadas == [True] and envios == []
    assert unico_patch(perfil)["estado"] == "PROPOSTO"
    assert unico_patch(perfil)["recibo_provedor"]["identity_status"] == "matched"


DIFF_TRIVIAL = ("diff --git a/tests/test_trivial_novo.py b/tests/test_trivial_novo.py\nnew file mode 100644\n"
                "--- /dev/null\n+++ b/tests/test_trivial_novo.py\n@@ -0,0 +1,3 @@\n+from calc import soma\n"
                "+def test_t():\n+    assert callable(soma)\n")


def test_teste_novo_que_passa_na_base_e_rejeitado_sem_red(ambiente):
    repo, perfil = ambiente
    pid = propor(repo, perfil, texto=resposta(DIFF_CALC.format(op="+") + DIFF_TRIVIAL))
    console(repo, perfil, [f"/validar {pid}", "sim", pid[6:14], "/sair"])
    registro = unico_patch(perfil)
    assert registro["estado"] == "REJEITADO"
    assert any("não falha na base" in m for m in registro["desfechos"]["motivos"])
    assert registro["desfechos"]["testes_base"]["codigo"] == 0


def test_patch_bom_registra_red_na_base(ambiente):
    repo, perfil = ambiente
    validar(repo, perfil)
    na_base = unico_patch(perfil)["desfechos"]["testes_base"]
    assert na_base["codigo"] in (1, 2)
    assert na_base["comando"][-1] == "tests/test_soma_novo.py"


def _limpa(repo) -> bool:
    return subprocess.run([_git_executable(), "-C", str(repo), "diff", "--quiet"], env=_environment()).returncode == 0


def test_aplicar_em_arvore_crlf_com_indice_lf(ambiente):
    repo, perfil = ambiente
    pid = validar(repo, perfil)
    (repo / "calc.py").write_bytes(CALC.replace("\n", "\r\n").encode("utf-8"))
    implementation.aplicar(perfil, repo, pid)
    final = (repo / "calc.py").read_bytes()
    assert b"return a + b" in final
    assert final.count(b"\r\n") == final.count(b"\n")
    assert unico_patch(perfil)["estado"] == "APLICADO"


def test_arvore_mista_crlf_lf_e_recusada(ambiente):
    repo, _ = ambiente
    (repo / "calc.py").write_bytes(CALC.replace("\n", "\r\n").encode("utf-8"))
    with pytest.raises(ValueError, match="misturam CRLF e LF"):
        implementation._modo_eol(repo, ["calc.py", "tests/test_base.py"])


def test_aplicar_recusa_arquivo_tocado_com_alteracao_local(ambiente):
    repo, perfil = ambiente
    pid = validar(repo, perfil)
    sujo = CALC + "\n# local\n"
    (repo / "calc.py").write_bytes(sujo.encode("utf-8"))
    with pytest.raises(ValueError, match="alterações locais"):
        implementation.aplicar(perfil, repo, pid)
    assert (repo / "calc.py").read_bytes() == sujo.encode("utf-8")
    assert not (repo / "tests" / "test_soma_novo.py").exists()
    assert unico_patch(perfil)["estado"] == "VALIDADO"


def test_aplicar_recusa_arquivo_novo_ja_existente(ambiente):
    repo, perfil = ambiente
    pid = validar(repo, perfil)
    (repo / "tests" / "test_soma_novo.py").write_bytes(b"X = 1\n")
    with pytest.raises(ValueError, match="já existem"):
        implementation.aplicar(perfil, repo, pid)
    assert (repo / "calc.py").read_text("utf-8") == CALC
    assert unico_patch(perfil)["estado"] == "VALIDADO"


def test_aplicar_desfaz_quando_estado_mudou(ambiente, monkeypatch):
    repo, perfil = ambiente
    pid = validar(repo, perfil)
    monkeypatch.setattr(implementation, "transicionar_patch", lambda *a, **k: None)
    with pytest.raises(ValueError, match="estado do patch mudou"):
        implementation.aplicar(perfil, repo, pid)
    assert _limpa(repo)
    assert (repo / "calc.py").read_text("utf-8") == CALC
    assert not (repo / "tests" / "test_soma_novo.py").exists()


def test_aplicar_desfaz_e_relanca_erro_do_ledger(ambiente, monkeypatch):
    repo, perfil = ambiente
    pid = validar(repo, perfil)

    def falha(*a, **k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(implementation, "transicionar_patch", falha)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        implementation.aplicar(perfil, repo, pid)
    assert _limpa(repo)
    assert not (repo / "tests" / "test_soma_novo.py").exists()
    assert unico_patch(perfil)["estado"] == "VALIDADO"


def test_descartar_informa_estado_atual(ambiente):
    repo, perfil = ambiente
    pid = validar(repo, perfil)
    implementation.descartar(perfil, pid)
    with pytest.raises(ValueError, match="este está DESCARTADO"):
        implementation.descartar(perfil, pid)


def test_resolver_id_distingue_desconhecido_de_ambiguo(ambiente, monkeypatch):
    _, perfil = ambiente
    with pytest.raises(ValueError, match=r"ID curto desconhecido\. Consulte /patches\."):
        implementation.resolver_id(perfil, "deadbeef")
    gemeos = [{"id": "patch_deadbeef" + "0" * 24}, {"id": "patch_deadbeef" + "1" * 24}]
    monkeypatch.setattr(implementation, "patches", lambda *a, **k: gemeos)
    with pytest.raises(ValueError, match=r"ambíguo \(2 patches\)"):
        implementation.resolver_id(perfil, "deadbeef")
