"""Console commands for fault-class lenses: list, select, investigate and label. Local only."""
from __future__ import annotations

from . import classes, console_ui, investigations, lenses, theme
from .display import Cancelado, safe_text as _safe
from .inspection import require_finding_directory
from .ledger import classificar_achado
from .snapshot import repository_root
from .theme import Field, Item, Line, Note, Spans, Title, emit

_PERGUNTA_CASO = "Registrar este caso local? Digite sim para registrar (Enter cancela): "
_CONTRATO = ("Somente leitura estática do escopo autorizado. A confirmação em execução fica com uma pessoa, "
             "fora do ANACONDA, em ambiente autorizado; o modelo não executa nem envia nada.")


def _ativas(session) -> str:
    return ", ".join(session.lentes) or "nenhuma"


def _rich() -> bool:
    return theme.mode().rich


def _listar_rico(session) -> None:
    """One card per lens: ID column, title on the same line, CWEs (muted) and summary below, a blank line between."""
    itens = lenses.carregar()
    coluna = max((theme.cells(item.id) for item in itens), default=0)
    recuo = 2 + coluna + 2
    empilhar = theme.mode().width - recuo < 30  # narrow: the ID alone, the rest below at 4
    blocks = [Title("Lentes", note=str(len(itens)))]
    for numero, item in enumerate(itens):
        if numero:
            blocks.append(Line(""))
        cwes = ", ".join(f"CWE-{c}" for c in item.cwes)
        marca = ("accent", theme.glyph("diamond", theme.mode()) + " ") if item.id in session.lentes else ("", "  ")
        if empilhar:
            recuo = 4
            blocks += [Spans((marca, ("accent", item.id))),
                       Spans((("", "    "), ("title", _safe(item.titulo))), hang=4)]
        else:
            blocks.append(Spans((marca, ("accent", item.id + " " * (coluna - theme.cells(item.id) + 2)),
                                 ("title", _safe(item.titulo))), hang=recuo))
        blocks += [Spans((("", " " * recuo), ("muted", cwes)), hang=recuo),
                   Spans((("", " " * recuo), ("", _safe(item.resumo))), hang=recuo)]
    emit(*blocks, Line(""), Field("Lentes ativas", _ativas(session)))


def _listar(session) -> None:
    if _rich():
        _listar_rico(session)
        return
    blocks = []
    for item in lenses.carregar():
        cwes = ", ".join(f"CWE-{c}" for c in item.cwes)
        blocks.append(Spans((("", "  "), ("accent", item.id), ("muted", " · "), ("title", _safe(item.titulo)),
                             ("muted", f" · {cwes}")), hang=6))
        blocks.append(Spans((("", "      "), ("", _safe(item.resumo))), hang=6))
    emit(*blocks, Field("Lentes ativas", _ativas(session)))


_BARRA = 10  # cells of the rich coverage bar


def _barra(com: int, total: int, m) -> tuple:
    """Rich only: the share with a lens as a short bar, its filled cells in the ``scales`` gradient."""
    cheias = round(_BARRA * com / total) if total else 0
    cores = theme.scales(_BARRA)
    return (*((cores[i], theme.glyph("meter.full", m)) for i in range(cheias)),
            ("muted", theme.glyph("meter.empty", m) * (_BARRA - cheias)))


def _cobertura_rica() -> None:
    linhas = classes.cobertura()
    coluna = max((theme.cells(linha["familia"]) for linha in linhas), default=0)
    m = theme.mode()
    ok = theme.glyph("ok", m)
    blocks = [Title("Cobertura do catálogo", note="com lente/total", lead=False)]
    for linha in linhas:
        if linha["lente"] == linha["familia"]:
            lente = (("ok", ok),)
        elif linha["lente"]:
            lente = (("ok", ok + " "), ("accent", linha["lente"]))
        else:
            lente = (("muted", "sem lente"),)
        blocks.append(Spans((("", "  " + linha["familia"] + " " * (coluna - theme.cells(linha["familia"]))),
                             ("ok" if linha["com_lente"] else "muted", f"{linha['com_lente']}/{linha['total']}".rjust(7)),
                             ("", " "), *_barra(linha["com_lente"], linha["total"], m), ("", "  "), *lente), hang=4))
    emit(*blocks)


def _cobertura() -> None:
    if _rich():
        _cobertura_rica()
        return
    blocks = [Title("Cobertura do catálogo (entradas estáticas e de configuração com lente/total)", lead=False)]
    for linha in classes.cobertura():
        lente = linha["lente"] or "sem lente"
        blocks.append(Spans((("", f"  {linha['familia']:<22} "),
                             ("ok" if linha["com_lente"] else "muted", f"{linha['com_lente']}/{linha['total']}".rjust(7)),
                             ("", "  "), ("accent" if linha["lente"] else "muted", lente)), hang=4))
    emit(*blocks)


def _auto(session) -> None:
    options = [o for o in session.review_options() if not o.startswith("--lente=")]
    result = session.run_cli([f"--repo={session.repo}", f"--scope={session.scope}", "--authorized",
                              *options, "--plan", "--lentes-auto"])
    if result is None:
        return
    selecao = result["lens_selection"]
    if _rich():
        _auto_rico(selecao)
    else:
        for item in selecao["lentes"]:
            print(f"  {item['lente']}")
            for sinal in item["sinais"][:20]:
                print(f"    {_safe(sinal)}")
            if len(item["sinais"]) > 20:
                print(f"    … mais {len(item['sinais']) - 20} sinais")
    if selecao["indice"]:
        emit(Note("Nenhum sinal específico; a revisão usará o índice compacto das lentes.", "info"))
    if selecao["omitidas"]:
        emit(Note("Arquivos sem linguagem suportada: " + ", ".join(_safe(p) for p in selecao["omitidas"]), "warn"))
    session.lentes = tuple(item["lente"] for item in selecao["lentes"])
    emit(Field("Lentes ativas", _ativas(session)))


def _auto_rico(selecao: dict) -> None:
    blocks = [Title("Lentes sugeridas pelo escopo", note=str(len(selecao["lentes"])))]
    for item in selecao["lentes"]:
        sinais = item["sinais"]
        blocks.append(Title(item["lente"], note=f"{len(sinais)} {'sinal' if len(sinais) == 1 else 'sinais'}", level=2))
        blocks += [Item(_safe(sinal)) for sinal in sinais[:20]]
        if len(sinais) > 20:
            blocks.append(Line(f"  … mais {len(sinais) - 20} sinais", "muted"))
    emit(*blocks)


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
        emit(Field("Lentes ativas", _ativas(session)))
    else:
        raise ValueError("Use /lentes, /lentes auto, /lentes off ou /lentes --cobertura.")


def _registro(entrada: dict) -> None:
    titulo = entrada.get("titulo_pt") or entrada["nome"]
    if _rich():
        emit(Title(_safe(entrada["id"]), note=_safe(titulo), lead=False),
             Field("Fonte", _safe(entrada["fonte"]), indent="  "), Field("Bucket", _safe(entrada["bucket"]), indent="  "),
             Field("Família", _safe(entrada["familia"] or "sem família"), indent="  "))
        return
    emit(Spans((("accent", _safe(entrada["id"])), ("muted", " · "), ("title", _safe(titulo)))),
         Line(f"  Fonte: {entrada['fonte']} · bucket: {entrada['bucket']} · "
              f"família: {entrada['familia'] or 'sem família'}", "muted"))


def _resumo(session, resolucao) -> None:
    """The lens in one human sentence; the text sent to the model stays behind ``detalhes``."""
    lente, entrada = resolucao.lente, resolucao.entrada
    alvo = _safe(entrada["id"] if entrada else resolucao.alvo)
    titulo = _safe((entrada.get("titulo_pt") or entrada["nome"]) if entrada else lente.titulo)
    emit(Spans((("accent", alvo), ("muted", " · "), ("title", titulo))),
         Line(f"Lente {lente.id}: {_safe(lente.resumo)}"),
         Note(f"Lente {lente.id} ativada. Ativas agora: {_ativas(session)}. /plano e /auditar vão usá-las.", "ok"),
         Line(f"Para ver o texto completo da lente, use /investigar {alvo} detalhes.", "muted"))


def _criar_hipotese(session, entrada: dict, *, authorized: bool) -> None:
    from .investigation_ui import _set_case
    if not authorized and console_ui.ask(_PERGUNTA_CASO).strip().casefold() != "sim":
        raise Cancelado("Cancelado. Nada foi registrado.")
    hipotese = (f"Classe {entrada['id']} ({entrada['nome']}), bucket {entrada['bucket']}: hipótese para "
                "verificação humana; a revisão estática não a confirma.")
    state = investigations.create(session.data_dir, session.repo, session.scope, authorized=True,
                                  hypothesis=hipotese, contract=_CONTRATO)
    _set_case(session, state)
    emit(Note(f"Caso criado: {state['id']} · {_safe(hipotese)}", "ok"))


def handle_investigate(session, arg: str, *, authorized: bool = False) -> None:
    partes = arg.split()
    if partes == ["off"]:
        session.lentes = ()
        emit(Field("Lentes ativas", _ativas(session)))
        return
    if not partes or len(partes) > 2 or (len(partes) == 2 and partes[1].casefold() not in {"criar", "detalhes"}):
        raise ValueError("Use /investigar CWE-n|CAPEC-n|VRT|FAMÍLIA [criar|detalhes] ou /investigar off.")
    detalhes = len(partes) == 2 and partes[1].casefold() == "detalhes"
    resolucao = classes.resolver(partes[0])
    if resolucao.lente is not None:
        if len(partes) == 2 and not detalhes:
            raise ValueError("Esta classe tem lente; use /investigar CLASSE sem criar para ativá-la.")
        if detalhes:  # reading the text never changes what /plano and /auditar send
            if resolucao.entrada is not None:
                _registro(resolucao.entrada)
            print(lenses.foco([resolucao.lente]))
            lente = resolucao.lente.id
            if lente in session.lentes:
                emit(Note(f"Lente {lente} já está ativa.", "info"))
            else:
                emit(Note(f"Lente {lente} não foi ativada. Para ativá-la: /investigar {_safe(partes[0])}.", "info"))
            return
        session.lentes = tuple(dict.fromkeys([*session.lentes, resolucao.lente.id]))
        _resumo(session, resolucao)
        return
    if detalhes:
        raise ValueError("Esta classe não tem lente nesta versão; use /investigar CLASSE sem detalhes.")
    if resolucao.entrada is not None:
        _registro(resolucao.entrada)
    emit(Note(f"{_safe(resolucao.alvo)}: sem lente nesta versão.", "warn"))
    if resolucao.humana:
        emit(Note("Esta classe depende de execução ou de contexto externo: vira hipótese para verificação humana. "
                  "Use /investigar " + _safe(resolucao.alvo) + " criar para registrar um caso local.", "info"))
        if len(partes) == 2:
            _criar_hipotese(session, resolucao.entrada, authorized=authorized)
    elif len(partes) == 2:
        raise ValueError("Somente classes dinâmicas ou não aplicáveis viram caso de hipótese.")
    else:
        linha = next((l for l in classes.cobertura() if l["familia"] == resolucao.familia), None)
        if linha is not None:
            emit(Field("Cobertura da família", f"{linha['familia']} {linha['com_lente']}/{linha['total']} com lente."))
        emit(Note("Só referência (nenhuma lente foi ativada; as lentes ativas não mudam):", "info"))
        print(lenses.texto_indice())


def handle_classify(session, arg: str) -> None:
    partes = arg.split()
    if len(partes) != 2:
        raise ValueError("Use /classificar ID_DO_ACHADO CLASSE.")
    finding_id, classe = partes
    esquema, ident = classes.normalizar(classe)
    require_finding_directory(session.data_dir, repository_root(session.repo), finding_id, directory=session.repo)
    registro = classificar_achado(session.data_dir, finding_id, esquema, ident, "humano")
    emit(Note(f"{_safe(registro['finding_id'])} · {registro['class_id']} ({registro['origin']})", "ok"))
