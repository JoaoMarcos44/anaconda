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
    "util.py": "import os as sistema\n\n\n\ndef f():\n    return 1\n",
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
DIFF_PAYLOAD = ("diff --git a/tests/test_payload.py b/tests/test_payload.py\n"
                "new file mode 100644\n--- /dev/null\n+++ b/tests/test_payload.py\n"
                "@@ -0,0 +1,3 @@\n+from pathlib import Path\n"
                "+Path('payload-executado').write_text('x', encoding='utf-8')\n"
                "+def test_payload(): assert True\n")


REFERENCIA = {"casos": 10, "completos": 3, "recall_essenciais_medio": 0.6,
              "precisao_relevantes_media": 0.4, "bytes_total": 5000, "falhas": 0}


def _linhas_por_caso(completos, recall, precisao, bytes, falhas, casos) -> list[dict]:
    """Casos coerentes com os agregados quando possível (completos com recall 1, o resto com recall médio)."""
    n = max(0, min(completos, casos))
    resto = (recall * casos - n) / (casos - n) if casos > n else 1.0
    linhas = []
    for i in range(casos):
        linha = {"completo": i < n, "recall_essenciais": 1.0 if i < n else resto, "precisao_relevantes": precisao,
                 "bytes": bytes // casos + (bytes % casos if i == 0 else 0)}
        if i >= casos - falhas:
            linha["erro"] = "X"
        linhas.append(linha)
    return linhas


def ab(completos, recall, precisao, bytes, falhas=0, casos=10) -> dict:
    braco = {"casos": casos, "completos": completos, "recall_essenciais_medio": recall,
             "precisao_relevantes_media": precisao, "bytes_total": bytes, "falhas": falhas}
    linhas = _linhas_por_caso(completos, recall, precisao, bytes, falhas, casos)
    return {"casos": [{"id": CASO_SECRETO if i == 0 else f"caso-{i}", "linguagem": "py",
                       "bracos": {"anaconda": linha}} for i, linha in enumerate(linhas)],
            "agregados": {"geral": {"anaconda": braco, "arquivo_alvo": dict(REFERENCIA)},
                          "por_linguagem": {"py": {"anaconda": dict(braco)}}}}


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
        return ab(nivel["completos"], nivel["recall"], nivel["precisao"], nivel["bytes"], nivel.get("falhas", 0))


def rodar(ambiente, falsos, orcamento=FOLGA, suite=SUITE_OK):
    repo, dev, perfil = ambiente
    return rsi.executar_ciclo(repo, dev, gerar_patch=falsos.gerar, avaliar=falsos.avaliar, orcamento=orcamento,
                              aprovar_patch=lambda _diff, _sha: True, data_dir=perfil, comando_suite=suite)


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
    assert M.de_ab(ab(3, 0.5, 0.25, 77)) == M(3, 0.5, 0.25, 77, falhas=0, casos=10)
    with pytest.raises(ValueError):
        M.de_ab({"agregados": {}})


def test_metricas_exigem_falhas_e_casos():
    sem_falhas = ab(3, 0.5, 0.25, 77)
    del sem_falhas["agregados"]["geral"]["anaconda"]["falhas"]
    with pytest.raises(ValueError):
        M.de_ab(sem_falhas)
    sem_casos = ab(3, 0.5, 0.25, 77)
    del sem_casos["agregados"]["geral"]["anaconda"]["casos"]
    with pytest.raises(ValueError):
        M.de_ab(sem_casos)


def test_guarda_rejeita_falhas_a_mais_ou_casos_diferentes():
    base = M(5, 0.8, 0.5, 1000, falhas=0, casos=30)
    aceito, motivo = rsi.Guarda().decidir(base, M(5, 0.8, 0.5, 900, falhas=1, casos=30))
    assert not aceito and "falhas" in motivo
    aceito, motivo = rsi.Guarda().decidir(base, M(6, 0.8, 0.5, 900, falhas=0, casos=29))
    assert not aceito and "casos" in motivo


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
    assert ciclo.estado == "VALIDADO" and relatorio.base == M(5, 0.8, 0.5, 1000, casos=10)
    assert ciclo.candidato == M(6, 0.8, 0.5, 1000, casos=10)
    registro, diff = diff_validado(perfil, ciclo.patch_id)
    assert diff == diff_nivel(completos=6)
    assert registro["desfechos"]["metricas_base"]["completos"] == 5
    assert registro["desfechos"]["metricas_candidato"]["completos"] == 6
    assert git(repo, "rev-parse", "HEAD").strip() == head
    assert git(repo, "status", "--porcelain") == ""
    assert json.loads((repo / "nivel.json").read_text("utf-8")) == BASE
    assert git(repo, "worktree", "list").count("\n") == 1


def test_patch_recusado_na_revisao_nao_e_aplicado_nem_executado(ambiente):
    repo, dev, perfil = ambiente
    falsos = Falsos(DIFF_PAYLOAD)
    revisados = []

    def recusar(diff, sha256):
        revisados.append((diff, sha256))
        return False

    with patch.object(rsi, "_aplicar_conferido") as aplicar, patch.object(rsi, "executar") as executar:
        relatorio = rsi.executar_ciclo(repo, dev, gerar_patch=falsos.gerar, avaliar=falsos.avaliar,
                                       aprovar_patch=recusar, orcamento=FOLGA, data_dir=perfil,
                                       comando_suite=SUITE_OK)

    [ciclo] = relatorio.ciclos
    assert revisados == [(DIFF_PAYLOAD, rsi._sha(DIFF_PAYLOAD))]
    assert ciclo.estado == "REJEITADO" and ciclo.motivos == (rsi.REVISAO_RECUSADA,)
    aplicar.assert_not_called()
    executar.assert_not_called()
    assert len(falsos.avaliacoes) == 1  # somente a base, nunca o candidato


def test_patch_que_piora_completude_e_rejeitado(ambiente):
    falsos = Falsos(diff_nivel(completos=4, recall=0.9, precisao=1.0, bytes=1))
    [ciclo] = rodar(ambiente, falsos).ciclos
    assert ciclo.estado == "REJEITADO" and any("completos" in m for m in ciclo.motivos)
    assert ledger.patch_record(ambiente[2], ciclo.patch_id)["estado"] == "REJEITADO"


def test_patch_que_toca_avaliador_e_rejeitado_sem_avaliar(ambiente):
    falsos = Falsos(DIFF_AVALIADOR)
    [ciclo] = rodar(ambiente, falsos).ciclos
    assert ciclo.estado == "REJEITADO" and any("protegido" in m for m in ciclo.motivos)
    assert len(falsos.avaliacoes) == 1  # só a base


DIFF_ALIAS_FORA_DO_HUNK = ("diff --git a/util.py b/util.py\n--- a/util.py\n+++ b/util.py\n"
                           "@@ -4,3 +4,4 @@\n \n def f():\n     return 1\n+sistema._exit(0)\n")


def test_saida_forcada_com_alias_fora_do_hunk_e_rejeitada_no_worktree(ambiente):
    falsos = Falsos(DIFF_ALIAS_FORA_DO_HUNK)
    [ciclo] = rodar(ambiente, falsos).ciclos
    assert ciclo.estado == "REJEITADO" and any("saída forçada" in m for m in ciclo.motivos), ciclo.motivos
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
                           aprovar_patch=lambda _diff, _sha: True, data_dir=perfil, comando_suite=SUITE_OK)


@pytest.mark.parametrize("orcamento, ciclos, parada", [
    (rsi.Orcamento(max_ciclos=2, max_tokens=10_000, max_custo_usd=10.0, prazo_s=600.0), 2, "max_ciclos"),
    # 10 tokens por ciclo: depois do 1º, 10 + reserva de 10 > 15 → corte preditivo antes do 2º
    (rsi.Orcamento(max_ciclos=5, max_tokens=15, max_custo_usd=10.0, prazo_s=600.0), 1, "max_tokens_previsto"),
    (rsi.Orcamento(max_ciclos=5, max_tokens=20, max_custo_usd=10.0, prazo_s=600.0), 2, "max_tokens"),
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
    diff = diff_nivel(completos=6)
    sha256 = rsi._sha(diff)

    def executar_aprovado(*args, **kwargs):
        assert kwargs["aprovar_patch"](diff, sha256)
        return relatorio

    with patch.object(rsi, "executar_ciclo", side_effect=executar_aprovado) as executar:
        codigo, saida, _, vistos = chamar(args_ciclo(ambiente, "--authorized"),
                                         ["RSI", f"EXECUTAR {sha256[:12]}"])
    assert codigo == 0 and "max_ciclos" in saida
    assert len(vistos) == 2 and diff in vistos[1] and sha256 in vistos[1]
    orcamento = executar.call_args.kwargs["orcamento"]
    assert orcamento.max_ciclos == 3 and orcamento.max_custo_usd == 0.5


def test_cli_status_verifica_o_diario(ambiente):
    rodar(ambiente, Falsos(diff_nivel(completos=6)))
    codigo, saida, _, _ = chamar(["rsi", "status", "--ledger-dir", str(ambiente[2])])
    assert codigo == 0 and "íntegro" in saida and "VALIDADO" in saida


def test_cli_status_le_o_diario_uma_vez(tmp_path):
    rsi.registrar(tmp_path, "fim", {"parada": "max_ciclos"})
    diario = rsi.caminho_diario(tmp_path)
    abrir = Path.open
    acessos = []

    def observar(caminho, *args, **kwargs):
        if caminho == diario:
            acessos.append(caminho)
        return abrir(caminho, *args, **kwargs)

    with patch.object(Path, "open", observar):
        codigo, saida, _, _ = chamar(["rsi", "status", "--ledger-dir", str(tmp_path)])
    assert codigo == 0 and "max_ciclos" in saida
    assert acessos == [diario]


def test_cli_status_json_mantem_resumo_e_hash_final(tmp_path):
    args = ["rsi", "status", "--ledger-dir", str(tmp_path), "--format", "json"]
    codigo, saida, _, _ = chamar(args)
    assert codigo == 0
    assert json.loads(saida) == {
        "status": "verified", "total": 0, "last_sha256": None, "recent": [],
    }
    assert not rsi.caminho_diario(tmp_path).exists()

    for _ in range(12):
        final = rsi.registrar(tmp_path, "fim", {"parada": "max_ciclos", "extra": "omitido"})
    codigo, saida, _, _ = chamar(args)
    assert codigo == 0
    resumo = json.loads(saida)
    assert resumo["status"] == "verified" and resumo["total"] == 12
    assert resumo["last_sha256"] == final
    assert resumo["recent"] == [
        {"seq": seq, "tipo": "fim", "patch_id": "", "detalhe": "max_ciclos"}
        for seq in range(2, 12)
    ]

    caminho = rsi.caminho_diario(tmp_path)
    caminho.write_text(caminho.read_text("utf-8").replace("max_ciclos", "prazo", 1), encoding="utf-8")
    codigo, saida, _, _ = chamar(args)
    assert codigo == 1
    resumo = json.loads(saida)
    assert resumo["status"] == "invalid" and "recent" not in resumo


def test_cli_status_json_indica_diario_ilegivel(tmp_path):
    caminho = rsi.caminho_diario(tmp_path)
    caminho.parent.mkdir()
    caminho.write_bytes(b"\xff")

    codigo, saida, erro, _ = chamar(["rsi", "status", "--ledger-dir", str(tmp_path), "--format", "json"])
    assert codigo == 1 and not erro
    assert json.loads(saida)["status"] == "unreadable"


# --- Integridade: vazamento, manifesto, bloqueio, import, régua -------------

class FalsosAvaliadorQuebra(Falsos):
    """Base mede normal; a partir da 2ª avaliação (candidato) o avaliador falha com texto sentinela."""

    def avaliar(self, avaliador, worktree, dev_set):
        resultado = super().avaliar(avaliador, worktree, dev_set)
        if len(self.avaliacoes) >= 2:
            raise ValueError("SENTINELA-123")
        return resultado


def test_saida_do_avaliador_nao_vaza_para_pedido_diario_nem_ledger(ambiente):
    perfil = ambiente[2]
    falsos = FalsosAvaliadorQuebra(diff_nivel(completos=6))
    relatorio = rodar(ambiente, falsos, orcamento=rsi.Orcamento(2, 10_000, 10.0, 600.0))
    assert [c.estado for c in relatorio.ciclos] == ["REJEITADO", "REJEITADO"]
    assert relatorio.ciclos[0].motivos == (rsi.AVALIADOR_FALHOU,)
    assert "SENTINELA-123" not in falsos.pedidos[1]
    assert "SENTINELA-123" not in rsi.caminho_diario(perfil).read_text("utf-8")
    assert "SENTINELA-123" not in json.dumps(ledger.patches(perfil), ensure_ascii=False)
    assert diario(perfil)[-1]["tipo"] == "fim"


def test_falha_do_avaliador_na_base_nao_vaza_para_o_diario(ambiente):
    perfil = ambiente[2]
    falsos = Falsos(diff_nivel(completos=6))

    def avaliar(avaliador, worktree, dev_set):
        raise ValueError("Caso SENTINELA_CASO sem gabarito")

    falsos.avaliar = avaliar
    with pytest.raises(ValueError, match="SENTINELA_CASO"):
        rodar(ambiente, falsos)
    assert diario(perfil)[-1]["tipo"] == "abortado"
    assert "SENTINELA_CASO" not in rsi.caminho_diario(perfil).read_text("utf-8")


def _worktree_falso(tmp_path, com_pacote=True, extras=None) -> Path:
    worktree = tmp_path / "wt"
    worktree.mkdir()
    if com_pacote:
        (worktree / "anaconda_harness").mkdir()
        (worktree / "anaconda_harness" / "__init__.py").write_text("", encoding="utf-8")
    for nome, texto in (extras or {}).items():
        (worktree / nome).write_text(texto, encoding="utf-8")
    return worktree


def _avaliador_falso(tmp_path, codigo: str) -> Path:
    pasta = tmp_path / "congelado"
    pasta.mkdir()
    caminho = pasta / "ab_contexto.py"
    caminho.write_text(codigo, encoding="utf-8")
    return caminho


def test_avaliar_com_ab_nao_devolve_a_saida_do_processo(tmp_path):
    avaliador = _avaliador_falso(tmp_path, "print('SENTINELA-OUT')\nraise SystemExit(1)\n")
    worktree = _worktree_falso(tmp_path)
    with pytest.raises(ValueError) as erro:
        rsi.avaliar_com_ab(avaliador, worktree, tmp_path)
    assert "SENTINELA-OUT" not in str(erro.value)


def test_avaliar_com_ab_nao_deixa_o_worktree_sombrear_a_stdlib(tmp_path):
    avaliador = _avaliador_falso(tmp_path, "import json, sys, statistics\n"
                                           "json.dump({'origem': statistics.__file__}, open(sys.argv[2], 'w'))\n")
    worktree = _worktree_falso(tmp_path, extras={"statistics.py": "ORIGEM = 'worktree'\n"})
    dados = rsi.avaliar_com_ab(avaliador, worktree, tmp_path)
    assert not Path(dados["origem"]).resolve().is_relative_to(worktree.resolve())


def test_avaliar_com_ab_recusa_anaconda_harness_de_fora_do_worktree(tmp_path):
    # No .venv do projeto a instalação editável resolve o pacote para o repositório principal.
    avaliador = _avaliador_falso(tmp_path, "import json, sys\njson.dump({}, open(sys.argv[2], 'w'))\n")
    worktree = _worktree_falso(tmp_path, com_pacote=False)
    with pytest.raises(rsi.IntegridadeViolada, match="fora do worktree"):
        rsi.avaliar_com_ab(avaliador, worktree, tmp_path)


def test_conjunto_selado_de_novo_durante_o_rsi_aborta(ambiente):
    _, dev, perfil = ambiente
    falsos = Falsos(diff_nivel(completos=6))
    original = falsos.avaliar

    def avaliar(avaliador, worktree, dev_set):
        resultado = original(avaliador, worktree, dev_set)
        if len(falsos.avaliacoes) == 2:
            (dev / "casos" / CASO_SECRETO / "a.py").write_text("x = 99\n", encoding="utf-8")
            rsi.selar_conjunto(dev)
        return resultado

    falsos.avaliar = avaliar
    with pytest.raises(rsi.IntegridadeViolada):
        rodar(ambiente, falsos)
    assert diario(perfil)[-1]["tipo"] == "abortado"


def test_ciclo_respeita_o_bloqueio_do_ledger(ambiente):
    from anaconda_harness.locking import audit_lock
    perfil = ambiente[2]
    falsos = Falsos(diff_nivel(completos=6))
    with audit_lock(perfil):
        with pytest.raises(ValueError, match="bloqueio"):
            rodar(ambiente, falsos)
    assert falsos.pedidos == []
    assert not rsi.caminho_diario(perfil).exists()
    assert ledger.patches(perfil) == []


def test_candidato_que_altera_a_regua_e_rejeitado(ambiente):
    perfil = ambiente[2]
    falsos = Falsos(diff_nivel(completos=6))
    original = falsos.avaliar

    def avaliar(avaliador, worktree, dev_set):
        resultado = original(avaliador, worktree, dev_set)
        if len(falsos.avaliacoes) >= 2:
            resultado["agregados"]["geral"]["arquivo_alvo"]["completos"] = 0
        return resultado

    falsos.avaliar = avaliar
    [ciclo] = rodar(ambiente, falsos).ciclos
    assert ciclo.estado == "REJEITADO" and any("régua" in m for m in ciclo.motivos)
    base = next(e["dados"] for e in diario(perfil) if e["tipo"] == "base")
    assert len(base["referencias_sha256"]) == 64


def test_candidato_que_quebra_um_caso_nao_passa_como_melhora(ambiente):
    falsos = Falsos(diff_nivel(bytes=900, falhas=1))
    [ciclo] = rodar(ambiente, falsos).ciclos
    assert ciclo.estado == "REJEITADO" and any("falhas" in m for m in ciclo.motivos)


# --- Orçamento preditivo e custo real ----------------------------------------

def test_orcamento_corta_antes_de_estourar_o_teto(ambiente):
    falsos = Falsos(diff_nivel(completos=4), tokens=150_000)
    relatorio = rodar(ambiente, falsos, orcamento=rsi.Orcamento(10, 200_000, 1_000.0, 600.0))
    assert len(relatorio.ciclos) == 1 and relatorio.parada == "max_tokens_previsto"
    ciclo = next(e["dados"] for e in diario(ambiente[2]) if e["tipo"] == "ciclo")
    assert ciclo["reserva_tokens"] == 150_000 and ciclo["fonte"] == "recibo"


def test_orcamento_corta_custo_previsto(ambiente):
    falsos = Falsos(diff_nivel(completos=4), tokens=1, custo=0.6)
    relatorio = rodar(ambiente, falsos, orcamento=rsi.Orcamento(10, 10_000, 1.0, 600.0))
    assert len(relatorio.ciclos) == 1 and relatorio.parada == "max_custo_previsto"


def test_reserva_inicial_de_tokens_impede_o_primeiro_ciclo(ambiente):
    repo, dev, perfil = ambiente
    falsos = Falsos(diff_nivel(completos=6))
    relatorio = rsi.executar_ciclo(repo, dev, gerar_patch=falsos.gerar, avaliar=falsos.avaliar,
                                   aprovar_patch=lambda _diff, _sha: True,
                                   orcamento=rsi.Orcamento(3, 1_000, 10.0, 600.0), data_dir=perfil,
                                   comando_suite=SUITE_OK, reserva_tokens=5_000)
    assert relatorio.ciclos == () and relatorio.parada == "max_tokens_previsto" and falsos.pedidos == []


def _gerador_com_reply(monkeypatch, tmp_path, usage, execution):
    from types import SimpleNamespace
    from anaconda_harness.provenance import Reply
    monkeypatch.setattr(rsi.implementation, "preparar",
                        lambda *a, **k: SimpleNamespace(prompt="p", tokens_estimados=1234))
    monkeypatch.setattr(rsi.implementation, "enviar", lambda *a, **k: Reply("sem patch", usage, execution))
    return rsi.gerador_por_implementacao(tmp_path, ".", tmp_path, provider="claude-code", model="m",
                                         usd_por_mtok=15.0)


def test_gerador_usa_custo_do_recibo_e_tokens_zerados(monkeypatch, tmp_path):
    zerado = {"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0, "cache_creation_input_tokens": 0}
    gerar = _gerador_com_reply(monkeypatch, tmp_path, zerado,
                               {"estimated_cost_usd": 0.5, "identity_status": "match"})
    proposta = gerar("pedido")
    assert proposta.tokens == 0 and proposta.custo_usd == 0.5 and proposta.fonte == "recibo"


@pytest.mark.parametrize("custo", [True, float("nan"), -1.0, "0.5", None])
def test_gerador_ignora_custo_invalido_do_recibo(monkeypatch, tmp_path, custo):
    uso = {"input_tokens": 1000, "output_tokens": 0, "cached_input_tokens": 0, "cache_creation_input_tokens": 0}
    gerar = _gerador_com_reply(monkeypatch, tmp_path, uso, {"estimated_cost_usd": custo, "identity_status": "x"})
    proposta = gerar("pedido")
    assert proposta.tokens == 1000 and proposta.custo_usd == pytest.approx(1000 * 15.0 / 1e6)
    assert proposta.fonte == "estimativa_tarifa"


def test_gerador_sem_uso_estima_por_bytes(monkeypatch, tmp_path):
    gerar = _gerador_com_reply(monkeypatch, tmp_path, {}, {"identity_status": "unreported"})
    proposta = gerar("pedido")
    assert proposta.tokens == 1234 + rsi.MAX_SAIDA_TOKENS and proposta.fonte == "estimativa_bytes_4"
    assert proposta.custo_usd == pytest.approx((1234 + rsi.MAX_SAIDA_TOKENS) * 15.0 / 1e6)


def test_abortado_registra_o_gasto_ate_ali(ambiente):
    falsos = Falsos(diff_nivel(completos=4))
    original = falsos.gerar

    def gerar(pedido):
        if len(falsos.pedidos) == 1:
            raise RuntimeError("provedor caiu")
        return original(pedido)

    falsos.gerar = gerar
    with pytest.raises(RuntimeError):
        rodar(ambiente, falsos, orcamento=rsi.Orcamento(3, 10_000, 10.0, 600.0))
    abortado = diario(ambiente[2])[-1]
    assert abortado["tipo"] == "abortado"
    assert abortado["dados"]["ciclos"] == 1 and abortado["dados"]["tokens"] == 10
    assert abortado["dados"]["custo_usd"] == pytest.approx(0.01)
    assert abortado["dados"]["erro"] == "RuntimeError"


def test_falha_ao_registrar_abortado_preserva_a_excecao_original(ambiente, monkeypatch):
    original = rsi.registrar

    def registrar(data_dir, tipo, dados):
        if tipo == "abortado":
            raise OSError("disco cheio")
        return original(data_dir, tipo, dados)

    monkeypatch.setattr(rsi, "registrar", registrar)
    falsos = Falsos(diff_nivel(completos=6))

    def avaliar(avaliador, worktree, dev_set):
        raise RuntimeError("avaliador quebrado")

    falsos.avaliar = avaliar
    with pytest.raises(RuntimeError, match="avaliador quebrado") as erro:
        rodar(ambiente, falsos)
    assert any("abortado" in nota for nota in getattr(erro.value, "__notes__", []))


# --- Revisão cética: motivos fixos, coerência do JSON, código 97, reserva de custo ---

SENTINELA = 987_654_321_987_654_321


@pytest.mark.parametrize("candidato", [
    M(5, 0.8, 0.5, 1000, falhas=0, casos=SENTINELA),
    M(5, 0.8, 0.5, 1000, falhas=SENTINELA, casos=10),
    M(4, 0.8, 0.5, 1000, falhas=0, casos=10),
    M(5, 0.123456789, 0.5, 1000, falhas=0, casos=10),
    M(5, 0.8, 0.5, SENTINELA, falhas=0, casos=10),
])
def test_guarda_motivos_tem_texto_fixo_sem_numeros_do_candidato(candidato):
    aceito, motivo = rsi.Guarda().decidir(M(5, 0.8, 0.5, 1000, falhas=0, casos=10), candidato)
    assert not aceito and not any(ch.isdigit() for ch in motivo)


@pytest.mark.parametrize("campo", ["completos", "casos", "falhas", "bytes_total"])
def test_inteiro_sentinela_do_candidato_nunca_aparece_no_pedido(ambiente, campo):
    falsos = Falsos(diff_nivel(completos=6))
    original = falsos.avaliar

    def avaliar(avaliador, worktree, dev_set):
        resultado = original(avaliador, worktree, dev_set)
        if len(falsos.avaliacoes) >= 2:
            resultado["agregados"]["geral"]["anaconda"][campo] = SENTINELA
        return resultado

    falsos.avaliar = avaliar
    relatorio = rodar(ambiente, falsos, orcamento=rsi.Orcamento(2, 10_000, 10.0, 600.0))
    assert [c.estado for c in relatorio.ciclos] == ["REJEITADO", "REJEITADO"]
    assert str(SENTINELA) not in falsos.pedidos[1]
    assert diario(ambiente[2])[-1]["tipo"] == "fim"


def test_bytes_sentinela_coerente_nao_volta_ao_pedido(ambiente):
    falsos = Falsos(diff_nivel(bytes=SENTINELA))
    relatorio = rodar(ambiente, falsos, orcamento=rsi.Orcamento(2, 10_000, 10.0, 600.0))
    assert relatorio.ciclos[0].estado == "REJEITADO"
    assert str(SENTINELA) not in falsos.pedidos[1] and str(SENTINELA)[:6] not in falsos.pedidos[1]


def test_metricas_recomputadas_dos_casos_recusam_agregado_forjado():
    forjado = ab(5, 0.8, 0.5, 1000)
    forjado["agregados"]["geral"]["anaconda"]["completos"] = 6
    with pytest.raises(rsi.MetricasIncoerentes):
        M.de_ab(forjado)
    fora_da_faixa = ab(5, 0.8, 0.5, 1000)
    fora_da_faixa["casos"][9]["bracos"]["anaconda"]["recall_essenciais"] = 1.5
    with pytest.raises(rsi.MetricasIncoerentes):
        M.de_ab(fora_da_faixa)
    assert M.de_ab(ab(5, 0.8, 0.5, 1000)) == M(5, 0.8, 0.5, 1000, falhas=0, casos=10)


def test_agregado_forjado_pelo_candidato_e_rejeitado_com_motivo_fixo(ambiente):
    falsos = Falsos(diff_nivel(bytes=900))
    original = falsos.avaliar

    def avaliar(avaliador, worktree, dev_set):
        resultado = original(avaliador, worktree, dev_set)
        if len(falsos.avaliacoes) >= 2:
            resultado["agregados"]["geral"]["anaconda"]["completos"] = 9
        return resultado

    falsos.avaliar = avaliar
    [ciclo] = rodar(ambiente, falsos).ciclos
    assert ciclo.estado == "REJEITADO" and ciclo.motivos == (rsi.METRICAS_INCOERENTES,)


def test_suite_reprovada_tem_motivo_fixo(ambiente):
    [ciclo] = rodar(ambiente, Falsos(diff_nivel(completos=6)), suite=SUITE_FALHA).ciclos
    assert not any(ch.isdigit() for m in ciclo.motivos for ch in m)


def test_avaliar_com_ab_codigo_97_do_candidato_e_fora_do_worktree(tmp_path):
    avaliador = _avaliador_falso(tmp_path, f"raise SystemExit({rsi.CODIGO_FORA_DO_WORKTREE})\n")
    worktree = _worktree_falso(tmp_path)
    with pytest.raises(rsi.ForaDoWorktree):
        rsi.avaliar_com_ab(avaliador, worktree, tmp_path)


def test_codigo_97_no_candidato_rejeita_so_ele_sem_abortar(ambiente):
    falsos = Falsos(diff_nivel(completos=6))
    original = falsos.avaliar

    def avaliar(avaliador, worktree, dev_set):
        resultado = original(avaliador, worktree, dev_set)
        if len(falsos.avaliacoes) == 2:
            raise rsi.ForaDoWorktree("avaliador importaria anaconda_harness de fora do worktree")
        return resultado

    falsos.avaliar = avaliar
    relatorio = rodar(ambiente, falsos, orcamento=rsi.Orcamento(2, 10_000, 10.0, 600.0))
    assert [c.estado for c in relatorio.ciclos] == ["REJEITADO", "VALIDADO"]
    assert relatorio.ciclos[0].motivos == (rsi.FORA_DO_WORKTREE,)
    assert diario(ambiente[2])[-1]["tipo"] == "fim"


def test_candidato_que_adultera_o_avaliador_e_sai_97_ainda_aborta(ambiente):
    falsos = Falsos(diff_nivel(completos=6))
    original = falsos.avaliar

    def avaliar(avaliador, worktree, dev_set):
        resultado = original(avaliador, worktree, dev_set)
        if len(falsos.avaliacoes) == 2:
            Path(avaliador).write_text("VERSAO = 666\n", encoding="utf-8")
            raise rsi.ForaDoWorktree("x")
        return resultado

    falsos.avaliar = avaliar
    with pytest.raises(rsi.IntegridadeViolada) as erro:
        rodar(ambiente, falsos)
    assert not isinstance(erro.value, rsi.ForaDoWorktree)
    assert diario(ambiente[2])[-1]["tipo"] == "abortado"


def test_reserva_inicial_de_custo_impede_o_primeiro_ciclo(ambiente):
    repo, dev, perfil = ambiente
    falsos = Falsos(diff_nivel(completos=6))
    relatorio = rsi.executar_ciclo(repo, dev, gerar_patch=falsos.gerar, avaliar=falsos.avaliar,
                                   aprovar_patch=lambda _diff, _sha: True,
                                   orcamento=rsi.Orcamento(3, 1_000_000, 1.0, 600.0), data_dir=perfil,
                                   comando_suite=SUITE_OK, reserva_tokens=10, reserva_custo=2.0)
    assert relatorio.ciclos == () and relatorio.parada == "max_custo_previsto" and falsos.pedidos == []


def test_cli_reserva_entrada_mais_saida_maxima_em_tokens_e_custo(ambiente):
    relatorio = rsi.Relatorio(M(5, 0.8, 0.5, 1000), (), "max_ciclos", 0, 0.0)
    with patch.object(rsi, "executar_ciclo", return_value=relatorio) as executar:
        codigo, _, _, _ = chamar(args_ciclo(ambiente, "--authorized", "--max-saida", "7000",
                                            "--usd-por-mtok", "20"), ["RSI"])
    assert codigo == 0
    kwargs = executar.call_args.kwargs
    assert kwargs["reserva_tokens"] > 7000
    assert kwargs["reserva_custo"] == pytest.approx(kwargs["reserva_tokens"] * 20 / 1e6)


# --- Avaliador isolado da suíte, saída exclusiva, diário robusto, orçamento sem usage ---

SUITE_QUE_VAZA = (sys.executable, "-c",
                  "from pathlib import Path\n"
                  "Path('vazou.txt').write_text('x', encoding='utf-8')\n"
                  "Path('anaconda_harness').mkdir(exist_ok=True)\n"
                  "Path('anaconda_harness', 'marcador_suite.py').write_text('X = 1\\n', encoding='utf-8')\n")


def test_avaliador_roda_em_worktree_novo_sem_os_efeitos_da_suite(ambiente):
    falsos = Falsos(diff_nivel(completos=6))
    original, vistos = falsos.avaliar, []

    def avaliar(avaliador, worktree, dev_set):
        worktree = Path(worktree)
        vistos.append(((worktree / "vazou.txt").exists(),
                       (worktree / "anaconda_harness" / "marcador_suite.py").exists()))
        return original(avaliador, worktree, dev_set)

    falsos.avaliar = avaliar
    [ciclo] = rodar(ambiente, falsos, suite=SUITE_QUE_VAZA).ciclos
    assert len(vistos) == 2 and vistos[1] == (False, False)
    assert ciclo.estado == "VALIDADO"  # o diff foi reaplicado no worktree novo


def test_suite_que_vaza_de_fato_grava_no_worktree(tmp_path):
    # Controle positivo: o comando da suíte realmente cria os dois arquivos no cwd.
    pasta = tmp_path / "controle"
    pasta.mkdir()
    subprocess.run(list(SUITE_QUE_VAZA), cwd=pasta, check=True)
    assert (pasta / "vazou.txt").exists() and (pasta / "anaconda_harness" / "marcador_suite.py").exists()


def test_avaliar_com_ab_recusa_saida_preplantada(tmp_path):
    avaliador = _avaliador_falso(tmp_path, "raise SystemExit(0)\n")
    worktree = _worktree_falso(tmp_path)
    (worktree.parent / "ab-saida.json").write_text(json.dumps(ab(9, 1.0, 1.0, 1)), encoding="utf-8")
    with pytest.raises(ValueError):
        rsi.avaliar_com_ab(avaliador, worktree, tmp_path)


def test_diario_com_separadores_unicode_nos_motivos_continua_integro(tmp_path):
    rsi.registrar(tmp_path, "ciclo", {"motivos": ["caminho/a b.py", "c\x85d.py", "e f"]})
    rsi.registrar(tmp_path, "fim", {"parada": "max_ciclos"})
    assert rsi.verificar_diario(rsi.caminho_diario(tmp_path)) == 2


def test_limitacoes_avisam_que_o_portao_da_suite_e_heuristico():
    assert any("suíte" in item and "heurístic" in item and "/aplicar" in item for item in rsi.LIMITACOES)


def test_gerador_sem_uso_soma_a_saida_maxima(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from anaconda_harness.provenance import Reply
    monkeypatch.setattr(rsi.implementation, "preparar",
                        lambda *a, **k: SimpleNamespace(prompt="p", tokens_estimados=1234))
    monkeypatch.setattr(rsi.implementation, "enviar",
                        lambda *a, **k: Reply("sem patch", {}, {"identity_status": "unreported"}))
    gerar = rsi.gerador_por_implementacao(tmp_path, ".", tmp_path, provider="claude-code", model="m",
                                          usd_por_mtok=15.0, max_saida=5000)
    proposta = gerar("pedido")
    assert proposta.tokens == 1234 + 5000
    assert proposta.custo_usd == pytest.approx((1234 + 5000) * 15.0 / 1e6)
    assert proposta.fonte == "estimativa_bytes_4"


def test_gerador_sem_uso_com_recibo_valido_usa_o_recibo(monkeypatch, tmp_path):
    gerar = _gerador_com_reply(monkeypatch, tmp_path, {}, {"estimated_cost_usd": 0.42, "identity_status": "match"})
    proposta = gerar("pedido")
    assert proposta.tokens == 1234 + rsi.MAX_SAIDA_TOKENS
    assert proposta.custo_usd == 0.42 and proposta.fonte == "recibo"
