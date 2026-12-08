# R3 — escopo de compreensões dentro de funções

Um iterador de compreensão contaminava a lista de variáveis locais da
função inteira. Por isso, uma chamada importada antes ou depois de uma
compreensão podia deixar de ser relacionada à sua definição.

O candidato separa os bindings da função dos iteradores da compreensão.
O passeio das chamadas acompanha o escopo de cada compreensão: todos os
seus alvos sombreiam nomes no corpo, filtros e iteráveis posteriores,
enquanto o primeiro iterável usa o escopo externo. O mesmo tratamento
se aplica a listas, conjuntos, dicionários e expressões geradoras.

A análise continua estática e limitada. Nenhuma fonte é executada.
Atribuições comuns, anotações locais sem valor, laços comuns e walrus
continuam sombreando a função. Funções, classes e lambdas aninhadas
permanecem opacas ao passeio da função externa.

## Resultados

| Conjunto sintético | Antes: verdadeiras/falsas/omitidas | R3 |
| --- | ---: | ---: |
| 64 controles locais, duas grafias de importação | 6/0/30 | 36/0/0 |
| 18 casos independentes do orquestrador | 3/0/7 | 10/0/0 |
| Outros oito casos independentes | 1/0/3 | 4/0/0 |

Os 64 controles locais são 32 formas de código com função importada ou
alias de módulo. Há 36 relações esperadas e 28 controles negativos.
As 30 falhas do RED eram exclusivamente relações omitidas, sem relações
falsas. Os controles incluem o primeiro iterável, filtros, nomes de
geradores posteriores, alvos desempacotados e estrelados, compreensões
aninhadas e lambdas opacas. Cada resultado confere commit, linha, excerto,
identificador do blob Git e chamadas examinadas e sem resolução.

O orquestrador repetiu o primeiro conjunto e acrescentou os oito casos
de filtros, dois geradores e escopos aninhados. Todas as 26 verificações
independentes de citação foram literais.

## RED e GREEN

- RED `f3b840e612ca717345eb25367b90cc33f32b3c7b`: 30 falhas
  esperadas e 34 controles passando; 54,37 s.
- GREEN `6e5a7d99e0cd7cefb55f089b2b139f6c6f21eeca`: os 123
  testes de busca passaram em 96,94 s, sem deseleções.
- Os 59 testes anteriores preservam R1/R2, limites de AST e relações,
  escopo autorizado, privacidade e fontes não executadas.
- Produção: somente `retrieval.py`, +36/-11 linhas.
- `git diff --check` retornou 0 e todos os sandboxes foram removidos.

## Reprodução e limites

Na `.venv` existente, copie pacote, testes, `harness.py` e
`pyproject.toml` para um sandbox temporário e execute:

```text
python -B -m pytest -q --tb=short --show-capture=no -p no:cacheprovider --basetemp <sandbox>/pytest-tmp tests/test_anaconda_retrieval.py
```

Desative plugins automáticos e bytecode; restrinja TEMP/TMP/TMPDIR e
PYTHONPATH ao sandbox e remova-o mesmo em falha. Para repetir somente o
RED, use `-k test_comprehension_targets_only_shadow_calls_in_their_own_scope`
e substitua a cópia de `retrieval.py` pelo blob anterior a R3.
Use um pytest e Git com ambiente por allowlist, configuração global NUL,
sem configuração de sistema, hooks, assinatura, protocolos ou lazy fetch.

Não se mediram repositórios externos, usuários ou desempenho de provedor.
Os resultados descrevem somente as relações estáticas dessas fixtures.
