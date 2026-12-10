"""Question focus: the cited target body is sliced around the statements the question points at."""
import json

import pytest

from anaconda_harness import conversation, question_focus
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.conversation import GitScope


def _rows(source):
    return {n: text for n, text in enumerate(source.split("\n"), 1) if text.strip()}


def _focus(path, source, name, question, extra=None):
    payloads = {path: (source, _rows(source)), **(extra or {})}
    terms = question_focus.focus_terms(question, (name, path))
    return question_focus.question_focus(path, name, terms, payloads)


def _line(source, fragment):
    return next(n for n, text in enumerate(source.split("\n"), 1) if fragment in text)


PYTHON = """\
def relatorio(itens, taxa):
    nomes = [i.nome for i in itens]
    titulo = ", ".join(nomes)
    cabecalho = titulo.upper()
    registrar(cabecalho)
    soma = 0
    for item in itens:
        soma += item.preco
    desconto = calcular(
        soma,
        taxa,
    )
    liquido = soma - desconto
    auditoria = len(nomes)
    registrar(auditoria)
    return liquido
"""


def test_terms_match_identifiers_case_and_stem_insensitively():
    terms = question_focus.focus_terms("Por que os Descontos em `relatorio` saem errados?", ("relatorio",))
    assert "relatorio" not in terms and "por" not in terms
    assert question_focus._mentions_focus("desconto", terms)
    assert question_focus._mentions_focus("valorDoDesconto", terms)
    assert question_focus._mentions_focus("DESCONTO_MAXIMO", terms)
    assert not question_focus._mentions_focus("liquido", terms)


def test_python_body_keeps_focus_statements_their_definitions_and_controls():
    focus = _focus("src/r.py", PYTHON, "relatorio", "Por que o desconto em relatorio() sai errado?")
    kept = set(focus.rows["src/r.py"])
    for fragment in ("def relatorio", "soma = 0", "for item in itens", "soma += item.preco",
                     "desconto = calcular(", "        soma,", "        taxa,", "liquido = soma", "return liquido"):
        assert _line(PYTHON, fragment) in kept, fragment
    for fragment in ("nomes = [", "titulo =", "cabecalho =", "registrar(cabecalho)", "auditoria =",
                     "registrar(auditoria)"):
        assert _line(PYTHON, fragment) not in kept, fragment
    assert focus.omitted == (2, 3, 4, 5, 14, 15)


def test_no_matching_term_keeps_previous_behavior():
    assert _focus("src/r.py", PYTHON, "relatorio", "Explique relatorio().") is None
    assert _focus("src/r.py", PYTHON, "relatorio", "O que acontece com o clima?") is None


def test_tiny_slice_keeps_the_whole_body():
    source = "def f(a):\n" + "".join(f"    v{i} = g{i}(a)\n" for i in range(12)) + "    alvo_raro = 1\n    return 0\n"
    focus = _focus("src/f.py", source, "f", "Por que alvo_raro existe?")
    assert focus is not None and focus.omitted == ()
    assert set(focus.rows["src/f.py"]) == set(_rows(source))


JAVA = """\
package p;

public class Caixa {
    private int saldo;
    private String nome;

    public int fechar(int[] valores) {
        String rotulo = nome.trim();
        StringBuilder sb = new StringBuilder();
        sb.append(rotulo);
        int total = 0;
        for (int v : valores) {
            if (v > 0) {
                total += v;
            }
        }
        saldo = saldo + total;
        System.out.println(sb.toString());
        return saldo;
    }
}
"""


def test_java_slice_keeps_block_headers_and_used_fields():
    focus = _focus("src/Caixa.java", JAVA, "Caixa.fechar", "Por que o total ignora valores negativos?")
    kept = set(focus.rows["src/Caixa.java"])
    for fragment in ("public class Caixa", "private int saldo", "public int fechar", "int total = 0",
                     "for (int v", "if (v > 0)", "total += v", "saldo = saldo + total", "return saldo"):
        assert _line(JAVA, fragment) in kept, fragment
    for fragment in ("private String nome", "String rotulo", "StringBuilder sb", "sb.append", "System.out"):
        assert _line(JAVA, fragment) not in kept, fragment


TS = """\
import { taxa } from "./taxa";
import { formatar } from "./fmt";

export function totalPedido(itens: Item[], cupom: string): number {
  const rotulo = formatar(itens.length);
  console.log(rotulo);
  let subtotal = 0;
  for (const item of itens) {
    subtotal += item.preco;
  }
  const desconto = cupom === "X" ? subtotal * 0.1 : 0;
  const extra = taxa(
    subtotal,
  );
  return subtotal - desconto + extra;
}
"""


def test_typescript_slice_drops_unrelated_statements_and_their_imports():
    focus = _focus("src/p.ts", TS, "totalPedido", "Por que o cupom não reduz o pedido?")
    kept = set(focus.rows["src/p.ts"])
    for fragment in ('import { taxa }', "export function totalPedido", "let subtotal", "for (const item",
                     "subtotal += item.preco", "const desconto", "const extra = taxa(", "    subtotal,", "return subtotal"):
        assert _line(TS, fragment) in kept, fragment
    for fragment in ('import { formatar }', "const rotulo", "console.log"):
        assert _line(TS, fragment) not in kept, fragment


RUST = """\
pub fn media_valida(leituras: &[i64], limite: i64) -> i64 {
    let rotulo = format!("{}", leituras.len());
    println!("{}", rotulo);
    let mut soma = 0;
    let mut contagem = 0;
    for leitura in leituras {
        match leitura {
            v if *v > limite => {
                soma += v;
                contagem += 1;
            }
            _ => {}
        }
    }
    let registro = rotulo.clone();
    soma / contagem
}
"""


def test_rust_tail_expression_and_match_arms_are_kept():
    focus = _focus("src/m.rs", RUST, "media_valida", "Por que o limite descarta valores válidos?")
    kept = set(focus.rows["src/m.rs"])
    for fragment in ("pub fn media_valida", "let mut soma", "let mut contagem", "for leitura in",
                     "match leitura", "v if *v > limite", "soma += v", "contagem += 1", "soma / contagem"):
        assert _line(RUST, fragment) in kept, fragment
    for fragment in ("let rotulo", "println!", "let registro"):
        assert _line(RUST, fragment) not in kept, fragment


GO = """\
package estoque

import (
	"fmt"
	"sync"
)

type Deposito struct {
	mu     sync.Mutex
	nome   string
	saldos map[string]int
}

func (d *Deposito) Retirar(sku string, qtd int) error {
	rotulo := fmt.Sprintf("%s-%s", d.nome, sku)
	_ = rotulo
	d.mu.Lock()
	defer d.mu.Unlock()
	atual, ok := d.saldos[sku]
	if !ok {
		return fmt.Errorf("sem sku")
	}
	d.saldos[sku] = atual - qtd
	return nil
}

func (d *Deposito) Nome() string {
	return d.nome
}
"""


def test_go_method_and_dependency_members_follow_kept_lines():
    focus = _focus("estoque/d.go", GO, "Deposito.Retirar", "Por que o saldo fica negativo?")
    kept = set(focus.rows["estoque/d.go"])
    for fragment in ("type Deposito struct", "saldos map", "func (d *Deposito) Retirar", "atual, ok :=",
                     "if !ok", 'return fmt.Errorf', "d.saldos[sku] = atual - qtd", "return nil", '"fmt"'):
        assert _line(GO, fragment) in kept, fragment
    for fragment in ("rotulo :=", "_ = rotulo", "func (d *Deposito) Nome", "nome   string"):
        assert _line(GO, fragment) not in kept, fragment


def test_dependency_files_keep_only_members_used_by_kept_lines():
    source = ("from .regras import aplicar, rotular\n\n"
              "def preco(item):\n    nome = rotular(item)\n    registrar(nome)\n    base = item.valor\n"
              "    final = aplicar(base)\n    return final\n")
    regras = "def aplicar(valor):\n    return valor * 2\n\ndef rotular(item):\n    return str(item)\n"
    unused = "def registrar(texto):\n    return texto\n"
    focus = _focus("loja/p.py", source, "preco", "Por que o valor final dobra?",
                   {"loja/regras.py": (regras, _rows(regras)), "loja/log.py": (unused, _rows(unused))})
    assert set(focus.rows["loja/regras.py"]) == {1, 2}
    assert "loja/log.py" not in focus.rows
    assert _line(source, "nome = rotular") not in focus.rows["loja/p.py"]


def test_unbalanced_braces_are_not_sliced():
    source = "function f(a) {\n  const total = a;\n  if (a) {\n    return total;\n}\n"
    assert _focus("src/f.ts", source, "f", "Por que o total?") is None


def _scope(tmp_path, files, scope):
    repo = tmp_path / "repo"
    fixture_repository(repo, files, "foco")
    return GitScope(repo, scope, tmp_path / "profile").revision()


def test_context_reflects_focus_and_tells_the_model(tmp_path, monkeypatch):
    revision = _scope(tmp_path, {"src/r.py": PYTHON + "".join(f"def outro_{i}():\n    return {i}\n" for i in range(30))},
                      "src")
    question = "Por que o desconto em relatorio() de `src/r.py` sai errado?"
    target = conversation._question_target(question)
    monkeypatch.setattr(conversation, "FOCO_PERGUNTA", True)  # padrão é False (C5 rejeitado no A/B)
    focused = conversation._build_context(revision, 16_000, target, question=question)
    lines = dict(focused.lines_by_path)["src/r.py"]
    assert _line(PYTHON, "titulo =") not in lines and _line(PYTHON, "desconto = calcular(") in lines
    assert focused.lines == lines
    assert "linhas omitidas 2–5, 14–15" in focused.text
    payload = json.loads(focused.text.splitlines()[-1])
    shown = [n for first, value in payload["lines"]
             for n in (range(first, first + len(value)) if isinstance(value, list) else [first])]
    assert tuple(shown) == lines
    monkeypatch.setattr(conversation, "FOCO_PERGUNTA", False)
    plain = conversation._build_context(revision, 16_000, target, question=question)
    assert _line(PYTHON, "titulo =") in dict(plain.lines_by_path)["src/r.py"]
    assert "linhas omitidas" not in plain.text
