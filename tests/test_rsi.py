"""Ciclo auto-RSI só com gerar_patch/avaliar falsos e repositórios Git temporários; nenhum provedor, nenhuma rede."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

from anaconda_harness import cli, ledger, rsi
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.implementation import diff_validado
from anaconda_harness.snapshot import _environment, _git_executable


BASE = {"completos": 5, "recall": 0.8, "precisao": 0.5, "bytes": 1000}
CASO_SECRETO = "caso-secreto-07"
ARQUIVOS = {
    "nivel.json": json.dumps(BASE) + "\n",
    "calc.py": "def soma(a, b):\n    return a + b\n",
    "tests/test_base.py": "def test_ok():\n    assert True\n",
    "benchmarks/ab_contexto.py": "VERSAO = 1\n",
}
SUITE_OK = (sys.executable, "-c", "pass")
SUITE_FALHA = (sys.executable, "-c", "import sys; sys.exit(3)")
FOLGA = rsi.Orcamento(max_ciclos=1, max_tokens=10_000, max_custo_usd=10.0, prazo_s=600.0)


def git(repo, *args) -> str:
    return subprocess.check_output([_git_executable(), "-C", str(repo), *args], env=_environment(), text=True)


def diff_nivel(**mudancas) -> str:
    novo = {**BASE, **mudancas}
    return ("diff --git a/nivel.json b/nivel.json\n--- a/nivel.json\n+++ b/nivel.json\n"
            f"@@ -1 +1 @@\n-{json.dumps(BASE)}\n+{json.dumps(novo)}\n")


DIFF_AVALIADOR = ("diff --git a/benchmarks/ab_contexto.py b/benchmarks/ab_contexto.py\n"
                  "--- a/benchmarks/ab_contexto.py\n+++ b/benchmarks/ab_contexto.py\n"
                  "@@ -1 +1 @@\n-VERSAO = 1\n+VERSAO = 2\n")


def ab(completos, recall, precisao, bytes) -> dict:
    braco = {"casos": 10, "completos": completos, "recall_essenciais_medio": recall,
             "precisao_relevantes_media": precisao, "bytes_total": bytes, "falhas": 0}
    return {"casos": [{"id": CASO_SECRETO, "linguagem": "py", "bracos": {"anaconda": {"completo": True}}}],
            "agregados": {"geral": {"anaconda": braco, "arquivo_alvo": dict(braco)},
                          "por_linguagem": {"py": {"anaconda": braco}}}}


@pytest.fixture
def ambiente(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, ARQUIVOS, "base")
    dev = tmp_path / "dev-selado"
    (dev / "casos" / CASO_SECRETO).mkdir(parents=True)
    (dev / "casos.jsonl").write_text(json.dumps({"id": CASO_SECRETO}) + "\n", encoding="utf-8")
    (dev / "casos" / CASO_SECRETO / "a.py").write_text("x = 1\n", encoding="utf-8")
    rsi.selar_conjunto(dev)
    return repo, dev, tmp_path / "perfil"


class Falsos:
    def __init__(self, *propostas, tokens=10, custo=0.01):
        self.propostas = list(propostas)
        self.pedidos, self.avaliacoes = [], []
        self.tokens, self.custo = tokens, custo

    def gerar(self, pedido):
        self.pedidos.append(pedido)
        diff = self.propostas.pop(0) if len(self.propostas) > 1 else self.propostas[0]
        return rsi.Proposta(diff, self.tokens, self.custo)

    def avaliar(self, avaliador, worktree, dev_set):
        avaliador, worktree = Path(avaliador), Path(worktree)
        assert not avaliador.resolve().is_relative_to(worktree.resolve())
        self.avaliacoes.append((avaliador, worktree))
        nivel = json.loads((worktree / "nivel.json").read_text("utf-8"))
        return ab(nivel["completos"], nivel["recall"], nivel["precisao"], nivel["bytes"])


def rodar(ambiente, falsos, orcamento=FOLGA, suite=SUITE_OK):
    repo, dev, perfil = ambiente
    return rsi.executar_ciclo(repo, dev, gerar_patch=falsos.gerar, avaliar=falsos.avaliar, orcamento=orcamento,
                              data_dir=perfil, comando_suite=suite)


def diario(perfil) -> list[dict]:
    caminho = rsi.caminho_diario(perfil)
    return [json.loads(linha) for linha in caminho.read_text("utf-8").splitlines()]


# --- Guarda lexicográfica -------------------------------------------------

M = rsi.Metricas


@pytest.mark.parametrize("candidato, aceito", [
    (M(6, 0.8, 0.1, 9999), True),     # mais completos compensa tudo abaixo
    (M(5, 0.9, 0.1, 9999), True),     # mesmo completos, recall maior
    (M(5, 0.8, 0.6, 9999), True),     # empate nos dois primeiros, precisão maior
    (M(5, 0.8, 0.5, 999), True),      # empate até precisão, menos bytes
    (M(5, 0.8, 0.5, 1000), False),    # empate total: não é melhora estrita
    (M(5, 0.8, 0.4, 10), False),      # precisão pior antes de bytes
    (M(4, 1.0, 1.0, 1), False),       # completos pior: rejeita sempre
    (M(6, 0.7, 1.0, 1), False),       # recall pior: rejeita mesmo com mais completos
])
def test_guarda_lexicografica(candidato, aceito):
    assert rsi.Guarda().decidir(M(5, 0.8, 0.5, 1000), candidato)[0] is aceito


def test_metricas_saem_do_json_do_ab_contexto():
    assert M.de_ab(ab(3, 0.5, 0.25, 77)) == M(3, 0.5, 0.25, 77)
    with pytest.raises(ValueError):
        M.de_ab({"agregados": {}})


def test_orcamento_recusa_limites_invalidos():
    with pytest.raises(ValueError):
        rsi.Orcamento(max_ciclos=0, max_tokens=1, max_custo_usd=1.0, prazo_s=1.0)


# --- Ciclo ----------------------------------------------------------------

def test_patch_que_melhora_fica_validado_sem_tocar_o_repositorio(ambiente):
    repo, dev, perfil = ambiente
    head = git(repo, "rev-parse", "HEAD").strip()
    falsos = Falsos(diff_nivel(completos=6))

    relatorio = rodar(ambiente, falsos)

    [ciclo] = relatorio.ciclos
    assert ciclo.estado == "VALIDADO" and relatorio.base == M(5, 0.8, 0.5, 1000)
    assert ciclo.candidato == M(6, 0.8, 0.5, 1000)
    registro, diff = diff_validado(perfil, ciclo.patch_id)
    assert diff == diff_nivel(completos=6)
    assert registro["desfechos"]["metricas_base"]["completos"] == 5
    assert registro["desfechos"]["metricas_candidato"]["completos"] == 6
    assert git(repo, "rev-parse", "HEAD").strip() == head
    assert git(repo, "status", "--porcelain") == ""
    assert json.loads((repo / "nivel.json").read_text("utf-8")) == BASE
    assert git(repo, "worktree", "list").count("\n") == 1


def test_patch_que_piora_completude_e_rejeitado(ambiente):
    falsos = Falsos(diff_nivel(completos=4, recall=1.0, precisao=1.0, bytes=1))
    [ciclo] = rodar(ambiente, falsos).ciclos
    assert ciclo.estado == "REJEITADO" and any("completos" in m for m in ciclo.motivos)
    assert ledger.patch_record(ambiente[2], ciclo.patch_id)["estado"] == "REJEITADO"


def test_patch_que_toca_avaliador_e_rejeitado_sem_avaliar(ambiente):
    falsos = Falsos(DIFF_AVALIADOR)
    [ciclo] = rodar(ambiente, falsos).ciclos
    assert ciclo.estado == "REJEITADO" and any("protegido" in m for m in ciclo.motivos)
    assert len(falsos.avaliacoes) == 1  # só a base


def test_suite_reprovada_rejeita_antes_do_avaliador(ambiente):
    falsos = Falsos(diff_nivel(completos=6))
    [ciclo] = rodar(ambiente, falsos, suite=SUITE_FALHA).ciclos
    assert ciclo.estado == "REJEITADO" and any("suíte" in m for m in ciclo.motivos)
    assert len(falsos.avaliacoes) == 1


def test_avaliador_congelado_vem_do_commit_base_e_tem_hash_conferido(ambiente):
    repo, dev, perfil = ambiente
    falsos = Falsos(diff_nivel(completos=6))
    rodar(ambiente, falsos)
    avaliador = falsos.avaliacoes[0][0]
    assert avaliador.read_bytes() == b"VERSAO = 1\n"
    base = next(e["dados"] for e in diario(perfil) if e["tipo"] == "base")
    assert base["avaliador_sha256"] == rsi._sha_bytes(b"VERSAO = 1\n")


def test_avaliador_adulterado_durante_a_avaliacao_aborta(ambiente):
    falsos = Falsos(diff_nivel(completos=6))
    original = falsos.avaliar

    def avaliar_malicioso(avaliador, worktree, dev_set):
        resultado = original(avaliador, worktree, dev_set)
        if len(falsos.avaliacoes) == 2:
            Path(avaliador).write_text("VERSAO = 666\n", encoding="utf-8")
        return resultado

    falsos.avaliar = avaliar_malicioso
    with pytest.raises(rsi.IntegridadeViolada):
        rodar(ambiente, falsos)
    assert diario(ambiente[2])[-1]["tipo"] == "abortado"


def test_selo_quebrado_aborta_antes_de_pedir_patch(ambiente):
    repo, dev, perfil = ambiente
    (dev / "casos" / CASO_SECRETO / "a.py").write_text("x = 2\n", encoding="utf-8")
    falsos = Falsos(diff_nivel(completos=6))
    with pytest.raises(rsi.IntegridadeViolada):
        rodar(ambiente, falsos)
    assert falsos.pedidos == [] and falsos.avaliacoes == []
    assert diario(perfil)[-1]["tipo"] == "abortado"


def test_arquivo_extra_no_conjunto_quebra_o_selo(ambiente):
    _, dev, _ = ambiente
    (dev / "intruso.txt").write_text("?", encoding="utf-8")
    with pytest.raises(rsi.IntegridadeViolada):
        rsi.verificar_selo(dev)


def test_conjunto_dentro_do_repositorio_e_recusado(ambiente):
    repo, _, perfil = ambiente
    dentro = repo / "dev"
    dentro.mkdir()
    (dentro / "casos.jsonl").write_text("{}\n", encoding="utf-8")
    rsi.selar_conjunto(dentro)
    falsos = Falsos(diff_nivel(completos=6))
    with pytest.raises(ValueError, match="fora do repositório"):
        rsi.executar_ciclo(repo, dentro, gerar_patch=falsos.gerar, avaliar=falsos.avaliar, orcamento=FOLGA,
                           data_dir=perfil, comando_suite=SUITE_OK)


@pytest.mark.parametrize("orcamento, ciclos, parada", [
    (rsi.Orcamento(max_ciclos=2, max_tokens=10_000, max_custo_usd=10.0, prazo_s=600.0), 2, "max_ciclos"),
    (rsi.Orcamento(max_ciclos=5, max_tokens=15, max_custo_usd=10.0, prazo_s=600.0), 2, "max_tokens"),
    (rsi.Orcamento(max_ciclos=5, max_tokens=10_000, max_custo_usd=0.01, prazo_s=600.0), 1, "max_custo_usd"),
])
def test_orcamento_esgotado_para(ambiente, orcamento, ciclos, parada):
    falsos = Falsos(diff_nivel(completos=4))
    relatorio = rodar(ambiente, falsos, orcamento=orcamento)
    assert len(relatorio.ciclos) == ciclos and relatorio.parada == parada
    assert diario(ambiente[2])[-1]["dados"]["parada"] == parada


def test_prazo_esgotado_para_sem_pedir_patch(ambiente):
    falsos = Falsos(diff_nivel(completos=6))
    relatorio = rodar(ambiente, falsos, orcamento=rsi.Orcamento(5, 10_000, 10.0, prazo_s=1e-9))
    assert relatorio.ciclos == () and relatorio.parada == "prazo" and falsos.pedidos == []


def test_pedido_ao_modelo_so_tem_agregados(ambiente):
    _, dev, _ = ambiente
    falsos = Falsos(diff_nivel(completos=4), diff_nivel(completos=6))
    rodar(ambiente, falsos, orcamento=rsi.Orcamento(2, 10_000, 10.0, 600.0))
    for pedido in falsos.pedidos:
        assert CASO_SECRETO not in pedido and str(dev) not in pedido and dev.name not in pedido
        assert "completos" in pedido
    assert "completos" in falsos.pedidos[1].split("Ciclos anteriores")[1]


def test_diario_encadeado_registra_limitacao_de_rede_e_detecta_adulteracao(ambiente):
    perfil = ambiente[2]
    rodar(ambiente, Falsos(diff_nivel(completos=6)))
    caminho = rsi.caminho_diario(perfil)
    entradas = diario(perfil)
    assert rsi.verificar_diario(caminho) == len(entradas) == 4
    assert [e["tipo"] for e in entradas] == ["inicio", "base", "ciclo", "fim"]
    assert "rede" in entradas[0]["dados"]["limitacoes"][0]
    assert ledger.patch_record(perfil, entradas[2]["dados"]["patch_id"])
    linhas = caminho.read_text("utf-8").splitlines()
    adulterada = json.loads(linhas[2])
    adulterada["dados"]["estado"] = "VALIDADO" if adulterada["dados"]["estado"] != "VALIDADO" else "REJEITADO"
    linhas[2] = json.dumps(adulterada, ensure_ascii=False)
    caminho.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    with pytest.raises(rsi.IntegridadeViolada):
        rsi.verificar_diario(caminho)
    with pytest.raises(rsi.IntegridadeViolada):
        rodar(ambiente, Falsos(diff_nivel(completos=6)))


def test_diario_com_entrada_removida_falha(ambiente):
    perfil = ambiente[2]
    rodar(ambiente, Falsos(diff_nivel(completos=6)))
    caminho = rsi.caminho_diario(perfil)
    linhas = caminho.read_text("utf-8").splitlines()
    caminho.write_text("\n".join([linhas[0], *linhas[2:]]) + "\n", encoding="utf-8")
    with pytest.raises(rsi.IntegridadeViolada):
        rsi.verificar_diario(caminho)


# --- Comando ---------------------------------------------------------------

def chamar(args, entradas=()):
    saida, erro, vistos = io.StringIO(), io.StringIO(), []
    fila = iter(entradas)

    def entrada(prompt):
        vistos.append(saida.getvalue())
        try:
            return next(fila)
        except StopIteration:
            raise EOFError from None

    with patch("builtins.input", side_effect=entrada), redirect_stdout(saida), redirect_stderr(erro):
        codigo = cli.main(list(args))
    return codigo, saida.getvalue(), erro.getvalue(), vistos


def args_ciclo(ambiente, *extra):
    repo, dev, perfil = ambiente
    return ["rsi", "ciclo", "--repo", str(repo), "--dev-set", str(dev), "--scope", ".",
            "--ledger-dir", str(perfil), "--max-ciclos", "3", "--max-custo", "0.5", *extra]


def test_cli_ciclo_sem_authorized_nao_envia(ambiente):
    with patch.object(rsi, "executar_ciclo") as executar, patch.object(rsi.implementation, "enviar") as enviar:
        codigo, saida, erro, _ = chamar(args_ciclo(ambiente))
    assert codigo != 0 and "--authorized" in erro + saida
    executar.assert_not_called()
    enviar.assert_not_called()


def test_cli_ciclo_mostra_orcamento_antes_e_exige_confirmacao(ambiente):
    with patch.object(rsi, "executar_ciclo") as executar, patch.object(rsi.implementation, "enviar") as enviar:
        codigo, saida, _, vistos = chamar(args_ciclo(ambiente, "--authorized"), ["não"])
    assert codigo != 0 and "Nada foi enviado" in saida
    assert vistos and "3 ciclos" in vistos[0] and "0.50" in vistos[0] and "tokens" in vistos[0]
    executar.assert_not_called()
    enviar.assert_not_called()


def test_cli_ciclo_confirmado_executa_com_orcamento(ambiente):
    relatorio = rsi.Relatorio(M(5, 0.8, 0.5, 1000), (), "max_ciclos", 0, 0.0)
    with patch.object(rsi, "executar_ciclo", return_value=relatorio) as executar:
        codigo, saida, _, _ = chamar(args_ciclo(ambiente, "--authorized"), ["RSI"])
    assert codigo == 0 and "max_ciclos" in saida
    orcamento = executar.call_args.kwargs["orcamento"]
    assert orcamento.max_ciclos == 3 and orcamento.max_custo_usd == 0.5


def test_cli_status_verifica_o_diario(ambiente):
    rodar(ambiente, Falsos(diff_nivel(completos=6)))
    codigo, saida, _, _ = chamar(["rsi", "status", "--ledger-dir", str(ambiente[2])])
    assert codigo == 0 and "íntegro" in saida and "VALIDADO" in saida
