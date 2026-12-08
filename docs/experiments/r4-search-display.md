# R4 — relações omitidas e origens visíveis na busca

A busca confirmava chamadas, mas a TUI mostrava somente a definição.
O JSON contava o excesso por destino antes do corte final dos resultados.
Quando esse corte retirava o destino, suas relações desapareciam sem
entrar nas omissões. O candidato conta depois dos dois cortes:
`relações retornadas + omitidas = relações confirmadas`.

Nomes de campos, ranking, pesos, ordenação, escopo e limites permanecem.
`/buscar` mostra até duas origens por destino em `origem:linha -> destino:linha`,
e informa confirmadas, exibidas, omitidas e chamadas sem resolução.
As omissões da tela incluem os cortes do JSON e o limite visual.
A CLI JSON continua limitada a 16 relações por resultado e 20 resultados.

## Comparação local

`benchmarks/r4_search_display.py` usa três fixtures Git sintéticas.
A consulta e as fontes são iguais nos três lados. A variante completa
remove somente o corte visual de duas origens da cópia do candidato;
continua sujeita aos limites JSON.

| Chamadores | Base: linhas/origens | Todas as origens retornadas | Candidato limitado |
| ---: | ---: | ---: | ---: |
| 1 | 3/0 | 5/1 | 5/1 |
| 4 | 6/0 | 11/4 | 9/2 |
| 24 | 21/0 | 22/0 | 22/0 |

São linhas lógicas de texto, sem estimar quebra no terminal.
A cobertura ocupa uma linha adicional mesmo sem resultados.
Com quatro chamadores, a tela limitada mostra duas origens e declara
duas omitidas, usando duas linhas a menos que a variante completa.
Não se mediu tempo humano ou preferência de usuários.

Com 24 chamadores, base e candidato retornam zero relações: o destino
permanece fora dos 20 resultados pelo ranking. A base informa oito
omissões; o candidato informa as 24 corretas. Nenhum reranking foi
promovido. A ordem completa foi idêntica entre os três lados e nenhum
caminho fora do escopo apareceu. Dados em `r4-search-display.json`.

## RED, GREEN e confirmação independente

- RED `45a1c5b1a34109aa13eb60074b57d4bc0a65ef86`: sete falhas
  esperadas e cinco controles passando; 9,72 s.
- GREEN `5ce379bf8587fdab3f124dc4a90d69a0ed032936`: 163 testes
  e nove subtests passaram em 118,04 s, sem deseleções.
- Os 12 testes novos conferem 1/4/24 chamadores, sete combinações dos
  limites, ordem exata, dois destinos, busca vazia e escopo.
  Os testes de busca anteriores e terminal/TUI também passaram.
- Produção: `retrieval.py` e `terminal.py`, +11/-4 linhas.
- `git diff --check` retornou 0. Um pytest, zero provedores reais e
  sandboxes removidos nas rodadas RED, GREEN e nas três sondas.

O orquestrador confirmou 1/2/0 origens visíveis para 1/4/24 chamadores,
com chamadas sem resolução indicadas, e zero relações retornadas com
24 omitidas no JSON da última fixture. Sua sonda complementar confirmou
no mesmo fluxo os ganhos de ajuda, alias de bytes, confirmação por caso
e chamada importada.

## Reprodução e limites

Na `.venv` existente, copie pacote, testes, benchmarks, `harness.py` e
`pyproject.toml` para um sandbox temporário:

```text
python -B -m pytest -q --tb=short --show-capture=no -p no:cacheprovider --basetemp <sandbox>/pytest-tmp tests/test_search_relation_display.py tests/test_anaconda_retrieval.py tests/test_anaconda_terminal.py tests/test_anaconda_terminal_views.py tests/test_anaconda_console_ui.py
python -B -m benchmarks.r4_search_display
```

A sonda possui seu próprio TemporaryDirectory e remove suas fixtures
mesmo em falha. Para a base, substitua na cópia `retrieval.py` e
`terminal.py` pelos blobs de `202b990`; para a variante completa, remova
somente `[:2]` de `hit["relations"][:2]` no renderer da cópia.

Desative plugins automáticos e bytecode; restrinja TEMP/TMP/TMPDIR e
PYTHONPATH ao sandbox, use um pytest e remova-o mesmo em falha.
O Git usa ambiente por allowlist, configuração global NUL, sem
configuração de sistema, hooks, assinatura, protocolos ou lazy fetch.

A contagem cobre relações confirmadas no lote limitado, não todas as
chamadas possíveis. As chamadas sem resolução continuam desconhecidas
e nenhum código pesquisado é executado.
