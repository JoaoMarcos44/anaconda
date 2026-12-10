"""Console commands for fault-class lenses: list, select, investigate and label. Local only."""
from __future__ import annotations

from . import classes, investigations, lenses
from .display import safe_text as _safe
from .inspection import require_finding_directory
from .ledger import classificar_achado
from .snapshot import repository_root

_CONTRATO = ("Somente leitura estática do escopo autorizado. A confirmação em execução fica com uma pessoa, "
             "fora do ANACONDA, em ambiente autorizado; o modelo não executa nem envia nada.")


def _ativas(session) -> str:
    return ", ".join(session.lentes) or "nenhuma"


def _listar(session) -> None:
    for item in lenses.carregar():
        cwes = ", ".join(f"CWE-{c}" for c in item.cwes)
        print(f"  {item.id} · {_safe(item.titulo)} · {cwes}")
        print(f"      {_safe(item.resumo)}")
    print(f"Lentes ativas: {_ativas(session)}")


def _cobertura() -> None:
    print("Cobertura do catálogo (entradas estáticas e de configuração com lente/total)")
    for linha in classes.cobertura():
        lente = linha["lente"] or "sem lente"
        print(f"  {linha['familia']:<22} {linha['com_lente']}/{linha['total']}  {lente}")


def _auto(session) -> None:
    options = [o for o in session.review_options() if not o.startswith("--lente=")]
    result = session.run_cli([f"--repo={session.repo}", f"--scope={session.scope}", "--authorized",
                              *options, "--plan", "--lentes-auto"])
    if result is None:
        return
    selecao = result["lens_selection"]
    for item in selecao["lentes"]:
        print(f"  {item['lente']}")
        for sinal in item["sinais"][:20]:
            print(f"    {_safe(sinal)}")
        if len(item["sinais"]) > 20:
            print(f"    … mais {len(item['sinais']) - 20} sinais")
    if selecao["indice"]:
        print("Nenhum sinal específico; a revisão usará o índice compacto das lentes.")
    if selecao["omitidas"]:
        print("Arquivos sem linguagem suportada: " + ", ".join(_safe(p) for p in selecao["omitidas"]))
    session.lentes = tuple(item["lente"] for item in selecao["lentes"])
    print(f"Lentes ativas: {_ativas(session)}")


def handle_lenses(session, arg: str | None) -> None:
    modo = (arg or "").casefold()
    if modo in {"", "lista"}:
        _listar(session)
    elif modo in {"cobertura", "--cobertura"}:
        _cobertura()
    elif modo == "auto":
        _auto(session)
    elif modo == "off":
        session.lentes = ()
        print(f"Lentes ativas: {_ativas(session)}")
    else:
        raise ValueError("Use /lentes, /lentes auto, /lentes off ou /lentes --cobertura.")


def _registro(entrada: dict) -> None:
    titulo = entrada.get("titulo_pt") or entrada["nome"]
    print(f"{_safe(entrada['id'])} · {_safe(titulo)}")
    print(f"  Fonte: {entrada['fonte']} · bucket: {entrada['bucket']} · família: {entrada['familia'] or 'sem família'}")


def _criar_hipotese(session, entrada: dict, *, authorized: bool) -> None:
    from .investigation_ui import _set_case
    if not authorized and input("Autoriza registrar este caso local? Digite sim: ").strip().casefold() != "sim":
        raise ValueError("Criação do caso cancelada.")
    hipotese = (f"Classe {entrada['id']} ({entrada['nome']}), bucket {entrada['bucket']}: hipótese para "
                "verificação humana; a revisão estática não a confirma.")
    state = investigations.create(session.data_dir, session.repo, session.scope, authorized=True,
                                  hypothesis=hipotese, contract=_CONTRATO)
    _set_case(session, state)
    print(f"Caso criado: {state['id']} · {_safe(hipotese)}")


def handle_investigate(session, arg: str, *, authorized: bool = False) -> None:
    partes = arg.split()
    if partes == ["off"]:
        session.lentes = ()
        print(f"Lentes ativas: {_ativas(session)}")
        return
    if not partes or len(partes) > 2 or (len(partes) == 2 and partes[1].casefold() != "criar"):
        raise ValueError("Use /investigar CWE-n|CAPEC-n|VRT|FAMÍLIA [criar] ou /investigar off.")
    resolucao = classes.resolver(partes[0])
    if resolucao.entrada is not None:
        _registro(resolucao.entrada)
    if resolucao.lente is not None:
        if len(partes) == 2:
            raise ValueError("Esta classe tem lente; use /investigar CLASSE sem criar para ativá-la.")
        session.lentes = tuple(dict.fromkeys([*session.lentes, resolucao.lente.id]))
        print(lenses.foco([resolucao.lente]))
        print(f"Lentes ativas: {_ativas(session)}. /plano e /auditar usam este foco após a confirmação.")
        return
    print(f"{_safe(resolucao.alvo)}: sem lente nesta versão.")
    if resolucao.humana:
        print("Esta classe depende de execução ou de contexto externo: vira hipótese para verificação humana. "
              "Use /investigar " + resolucao.alvo + " criar para registrar um caso local.")
        if len(partes) == 2:
            _criar_hipotese(session, resolucao.entrada, authorized=authorized)
    elif len(partes) == 2:
        raise ValueError("Somente classes dinâmicas ou não aplicáveis viram caso de hipótese.")
    else:
        linha = next((l for l in classes.cobertura() if l["familia"] == resolucao.familia), None)
        if linha is not None:
            print(f"Cobertura da família: {linha['familia']} {linha['com_lente']}/{linha['total']} com lente.")
        print("Só referência (nenhuma lente foi ativada; as lentes ativas não mudam):")
        print(lenses.texto_indice())


def handle_classify(session, arg: str) -> None:
    partes = arg.split()
    if len(partes) != 2:
        raise ValueError("Use /classificar FINDING_ID CLASSE.")
    finding_id, classe = partes
    esquema, ident = classes.normalizar(classe)
    require_finding_directory(session.data_dir, repository_root(session.repo), finding_id, directory=session.repo)
    registro = classificar_achado(session.data_dir, finding_id, esquema, ident, "humano")
    print(f"{_safe(registro['finding_id'])} · {registro['class_id']} ({registro['origin']})")
