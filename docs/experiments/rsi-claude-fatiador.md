# Fatiador regressivo: ciclos RSI da branch `rsi/claude`

Registro dos ciclos de melhoria do fatiador (`StatementGraph` em `anaconda_harness/slicing.py`) feitos em paralelo à sessão do Codex. A base é `3508bb25f63da4dfcdec281178c6886d569ee369`. Nada aqui foi integrado à `main`.

## Divisão de trabalho e isolamento

- Worktree e branch próprios (`rsi/claude`), ambiente virtual, diretórios temporários e recibos separados. A branch do Codex nunca foi alterada; as revisões dela foram lidas pelo armazenamento de objetos compartilhado.
- Em `slicing.py`, esta branch só altera o que vem de `_SCOPES` em diante (o fatiador por linha). O que vem antes (`contract_source`, `_unbound_class_reads`, parâmetros de tipo) é a área em que o Codex está trabalhando. Cada commit daqui foi conferido para não ter hunks antes dessa linha.
- A integração foi simulada a cada ciclo com `git merge-tree --write-tree`, sem tocar em nenhuma branch: sem conflitos contra `fdacdaa`, `d36c234` e `751dca0`. Na árvore integrada com `d36c234`, a matriz de fatias repete caso a caso o resultado desta branch.

## Como cada candidato foi avaliado

O candidato não escolhe os critérios da própria aprovação. As camadas abaixo foram fixadas antes da implementação de cada ciclo.

1. **Matriz congelada** (`benchmarks/casos_fatias.jsonl`, 51 casos em 7 grupos, commit `90c431d`). Os rótulos foram escritos antes da primeira correção e não mudaram desde então. `python -m benchmarks.medir_fatias` conta, por grupo, casos exatos, linhas que sobram e linhas que faltam.
2. **Casos inéditos** mantidos fora do repositório, escritos pelo orquestrador antes de delegar cada ciclo e nunca mostrados ao implementador. Cada ciclo inclui controles negativos.
3. **RED → GREEN**: os testes novos têm de falhar no commit anterior pelo motivo esperado e passar no candidato; os controles negativos têm de passar nos dois.
4. **Diferencial em código real**: 3.307 critérios em `anaconda_harness/`, `tests/` e na biblioteca padrão. Cada diferença entre dois commits precisa ser explicada pela capacidade do ciclo; o que não for explicado é investigado à mão.
5. **Fuzzer com oráculo dinâmico** (a partir do ciclo 4): programas gerados são executados com rastreamento por opcode e a dependência de dados observada tem de estar contida na fatia estática. O oráculo só subestima (caminhos não executados e dependências de controle ficam de fora), então toda divergência é uma omissão real.
6. **Suíte do projeto** com o coletor e o comparador do protocolo RSI (`docs/experimentos.md`): suíte congelada completa no ciclo 1 e na entrega final; subconjunto de cinco módulos que exercitam o fatiador nos ciclos intermediários.

## Resultado por ciclo

Matriz congelada, casos exatos por grupo:

| Revisão | Total | escopo_expressao | introdutores | closures | match | excecoes | saltos | laco_alvo | Linhas que faltam | Linhas que sobram |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `3508bb2` (referência) | 15/51 | 6/12 | 2/11 | 3/10 | 0/6 | 2/5 | 1/5 | 1/2 | 45 | 9 |
| `6839e41` (ciclo 1) | 21/51 | 12/12 | 2/11 | 3/10 | 0/6 | 2/5 | 1/5 | 1/2 | 44 | 3 |
| `e0d4f5f` (ciclo 2) | 30/51 | 12/12 | 11/11 | 3/10 | 0/6 | 2/5 | 1/5 | 1/2 | 32 | 3 |
| `1fe2675` (ciclo 3) | 37/51 | 12/12 | 11/11 | 10/10 | 0/6 | 2/5 | 1/5 | 1/2 | 24 | 2 |
| `adb72da` (ciclo 4) | 43/51 | 12/12 | 11/11 | 10/10 | 6/6 | 2/5 | 1/5 | 1/2 | 12 | 1 |
| `4f824cb` (ciclo 5) | 46/51 | 12/12 | 11/11 | 10/10 | 6/6 | 5/5 | 1/5 | 1/2 | 7 | 1 |
| `fa7900e` (ciclo 6) | 50/51 | 12/12 | 11/11 | 10/10 | 6/6 | 5/5 | 5/5 | 1/2 | 0 | 1 |
| `a0dd676` (ciclo 7) | 51/51 | 12/12 | 11/11 | 10/10 | 6/6 | 5/5 | 5/5 | 2/2 | 0 | 0 |

Em nenhum ciclo um caso antes exato deixou de ser exato, e nenhum caso ganhou linha indevida ou perdeu linha esperada.

| Ciclo | Commit | Testes novos (RED na base → GREEN) | Inéditos | Diferencial em código real | Suíte |
| --- | --- | --- | --- | --- | --- |
| 1 | `6839e41` | 10 falham → 10 passam | 12/12 | 3.110 iguais, 191 explicadas, 6 conferidas à mão | completa: 1.777 identificadores iguais, 1.773 aprovados e 4 pulados nos dois lados, `comparable` |
| 2 | `e0d4f5f` | 17 falham, 5 controles passam → 22 passam | 18/18 (antes 4/18) | 2.651 iguais, 656 explicadas, 0 inesperadas | subconjunto: 264/264, `comparable` |
| 3 | `1fe2675` | 17 falham, 9 controles passam → 26 passam | 17/17 (antes 5/17) | 3.226 iguais, 81 explicadas, 0 inesperadas | subconjunto: 264/264, `comparable` |
| 4 | `adb72da` | 25 falham, 2 controles passam → 27 passam | 11/11 (antes 2/11) | 3.302 iguais, 5 explicadas, 0 inesperadas | subconjunto: 264/264, `comparable` |
| 5 | `4f824cb` | 16 falham, 11 controles passam → 27 passam | 22/22 | 3.303 iguais, 4 explicadas, 0 inesperadas | subconjunto: 264/264, `comparable` |
| 6 | `fa7900e` | 18 falham, 10 controles passam → 28 passam | 16/16 (antes 6/16) | 2.567 iguais, 740 explicadas, 0 inesperadas | subconjunto: 264/264, `comparable` |
| 7 | `a0dd676` | 17 falham, 17 controles passam → 34 passam | 17/17 | 2.971 iguais, 335 explicadas, 1 conferida à mão | subconjunto: 264/264, `comparable` |

Os casos inéditos de todos os ciclos (113) passam em `a0dd676`. Um rótulo inédito do ciclo 7 foi corrigido antes de o candidato existir: `controle_walrus_incondicional` esperava `[1, 3, 5]`, mas a regra de saltos do ciclo 6, fixada antes, exige também a linha 4 (`return` na instrução irmã anterior). O modelo de referência do orquestrador acusou o conflito; o rótulo passou a `[1, 3, 4, 5]`. Por ser uma alteração de critério de avaliação, fica listada para revisão humana separada.

No ciclo 6, quatro expectativas antigas de `tests/test_slice_exception_flow.py` mudaram e foram conferidas uma a uma contra a regra de saltos. No ciclo 7, duas asserções antigas mudaram pelo mesmo motivo da regra nova: o alvo de um `for` deixa de aparecer como nome não resolvido e um walrus dentro de compreensão passa a deixar a definição anterior alcançar a leitura. Casos inéditos escritos antes do candidato concordam com as duas mudanças.

A diferença do ciclo 7 conferida à mão (`_pydatetime.py`, linha 1963) tem as mesmas linhas nos dois lados; só `days_in_month` passou a constar entre os nomes não resolvidos (ver Limitações conhecidas).

Custo no código real. Ciclos 5 e 7 quase não mudam o tamanho: linhas selecionadas 26.167 → 26.189 no ciclo 5 e 38.262 → 38.051 no 7, bytes de contexto −0,5% no 7. O ciclo 6 cresce: 26.189 → 38.262 linhas (+46%), bytes de contexto p50 539 → 590 e p99 3.229 → 5.098 (+33% no total), e critérios acima do orçamento padrão de 32.000 bytes passam de 1 para 4, os três novos em `pickletools.py`. Hipótese refutada: o crescimento não vem dos operandos lidos pelos saltos; uma variante que não os rastreia fica em 37.617 linhas (−645). Ele vem das próprias guardas e é inerente à regra.

As seis diferenças do ciclo 1 conferidas à mão têm as mesmas linhas nos dois lados; só deixou de aparecer, entre os nomes não resolvidos, a variável de uma compreensão escrita dentro de um decorador.

### Causas-raiz

1. **Escopos de expressão** (defeito confirmado). Variáveis de compreensão e parâmetros de lambda eram tratados como nomes da instrução que os contém. A fatia trazia definições homônimas de fora e listava a variável interna como não resolvida; alvos de compreensão encerravam o percurso de definições externas.
2. **Linhas introdutoras e decoradores** (defeito confirmado). O trecho selecionado omitia a linha `else:`/`finally:` do bloco e as linhas de decorador da definição, e recusava uma linha de decorador como critério. O custo medido no código real foi de 24.681 para 26.023 linhas selecionadas nos 3.307 critérios (+5,4%), só com essas linhas.
3. **Escopos envolventes** (defeito confirmado). Um nome livre de função aninhada era procurado direto no módulo. Agora o percurso sobe pelas funções envolventes, respeita `global` e `nonlocal`, ignora corpos de classe e não troca um nome local sem definição alcançável por um homônimo do módulo. Nomes não resolvidos no código real: 3.214 → 3.129.
4. **`match`/`case`** (defeito confirmado). Os corpos dos `case` ficavam pendurados direto no `match`: capturas não eram definições, padrões e guardas não eram lidos e uma linha de `case` não servia de critério. Cada cláusula virou um nó; a aresta de falha entre cláusulas é fraca (a captura pode ou não ter sido vinculada) e cada cláusula depende por controle da imediatamente anterior.
5. **Fluxo de exceções** (defeito confirmado, omissão). Definições do corpo do `try` não alcançavam `except` nem `finally`, e `break`/`continue` que atravessam um `finally` não retomavam no laço. Agora cada instrução do corpo que pode levantar liga-se aos tratadores com aresta fraca, e o `finally` recebe as saídas normais, excepcionais e por salto.
6. **Guardas com salto** (defeito confirmado, omissão). Uma instrução não dependia de `return`, `raise`, `break` ou `continue` em instruções irmãs anteriores, embora eles decidam se ela executa. Regra fixada antes da implementação: a instrução depende por controle dos saltos das irmãs anteriores da mesma sequência; o `else` de laço depende dos `break` e dos `return`/`raise` do corpo; o `else` de `try` depende dos saltos do corpo.
7. **Alvo de `for` e walrus condicional** (defeito confirmado). O alvo do `for` nunca encerrava o percurso, então definições anteriores do mesmo nome entravam na fatia do corpo por uma aresta falsa; agora é definição certa no corpo e fraca na saída (o laço pode rodar zero vezes). Um walrus em operando não inicial de `and`/`or`, em ramo de expressão condicional, em comparação encadeada ou em compreensão passou a ser definição possível, que não encerra o percurso.

### Fuzzer com oráculo dinâmico

1.500 programas por rodada. As duas primeiras linhas usam a mesma semente; a terceira usa outra semente e uma gramática que não gera `try`.

| Rodada | Critérios | Programas com omissão | Pares (critério, linha omitida) |
| --- | ---: | ---: | ---: |
| `1fe2675`, gramática padrão | 28.470 | 370 | 1.803 |
| `adb72da`, gramática padrão | 29.688 | 82 | 340 |
| `adb72da`, sem `try` | 23.981 | 0 | 0 |

Do ciclo 3 para o 4, 1.468 pares foram resolvidos e nenhum par novo apareceu em critério que já era aceito. As omissões restantes somem quando a gramática não gera `try`; as assinaturas mais frequentes são definição no corpo do `try` lida em `except` ou `finally`, objeto do ciclo 5.

Dos ciclos 5 a 7, com as sementes 1 e 3 (gramática padrão) e a semente 2 com `with`, `del` e operadores de curto-circuito:

| Revisão | Semente 1 | Semente 3 | Semente 2 com extras |
| --- | ---: | ---: | ---: |
| `adb72da` | 82 | 83 | 189 |
| `4f824cb` | 0 | 0 | 140 |
| `fa7900e` | 0 | 0 | 128 (333 pares) |
| `a0dd676` | 0 | 0 | 16 (25 pares) |

Programas com omissão. Nos ciclos 5 e 6 nenhum par novo apareceu em critério antes aceito. No ciclo 7, as sementes 1 e 3 ficam sem regressão e com fatias menores (−3.813 e −3.569 linhas); na semente 2, 309 pares foram resolvidos e 1 apareceu. Esse par depende de um `with` que engole a exceção levantada no corpo, construção que nenhuma revisão modela; o ciclo 6 só o acertava pela aresta falsa do alvo do `for`. Trocando o `with` por um `if`, o ciclo 7 seleciona a linha.

### Busca (`retrieval.py`), ciclo 8

**Decorador fora do trecho da função** (defeito confirmado, omissão; `d7cecfb`). O trecho de cada função começava na linha do `def`, então um termo encontrado só em uma linha de decorador não semeava nenhuma função. O trecho passa a começar no primeiro decorador. RED → GREEN: 8 testes falham em `a0dd676`, 10 controles passam nos dois (comentário acima dos decoradores, decoradores de classe e de método, linha do `def`, corpo). Inéditos 10/10 (antes 5/10). Chamadas escritas no decorador continuam fora das relações, porque executam na definição e não na chamada da função (comportamento intencional, já garantido por `_function_calls`).

### Avaliação publicada dos 123 casos, reexecutada

Com os arquivos congelados de `3508bb2` (`benchmarks/medir_escopos.py` e `casos_escopos.jsonl`), os 72 controles anteriores dão 60/72 exatos na base desta branch e na `d7cecfb` (17 nomes indevidos, nenhuma omissão), e 71/72 na `main` do Codex (`1609a7f`). O único divergente na `main` é `antigo_057_arquivo_inteiro`, cujo rótulo `[]` estava errado (a compreensão lê `taxa` do módulo) e foi corrigido em `6fe300c`. A tabela publicada (37/72 em `0834efbe`) está superada; as divergências foram resolvidas pelo Codex em `contract_source`, e esta branch não altera essa matriz.

### Candidato rejeitado

**Podar a fatia em vez de recusá-la acima do orçamento.** Acima de 32.000 bytes a conversa recusa com mensagem que indica `/orcamento` (falha fechada). Isso atinge 4 de 3.283 critérios do código real, todos fatias de cerca de 80 KB em `pickletools.py`. Podar exigiria marcar o motivo de cada linha no fatiador e entregaria uma fatia incompleta sem aviso; o benefício não justifica.

## Hipóteses abertas e classes novas

Confirmadas pelo fuzzer com construções extras, fora dos grupos da matriz:

- **Walrus condicional tratado como definição certa** (defeito confirmado, omissão; corrigido no ciclo 7). Em `v = (x := f()) if c else 0`, `a and (x := f())` e em compreensões, o vínculo pode não acontecer, mas o percurso parava na instrução. Frequência em 38.710 arquivos locais (biblioteca padrão e pacotes instalados): 915 de 2.827 usos de walrus são condicionais; em 120 o nome tem outro vínculo na mesma função, que é quando a omissão pode ocorrer.
- **`with` que suprime exceções** (defeito confirmado, omissão; aberto). Depois de `with suppress(...)`, `pytest.raises(...)` e similares, o código seguinte pode ver o estado anterior a uma instrução do corpo. Frequência: 162 ocorrências com vínculo no corpo, vínculo anterior e leitura posterior, em 36.684 instruções `with`. É a maior fonte das 25 omissões restantes do fuzzer com extras. Tratar todo `with` como supressor inflaria as fatias, e o fatiador não sabe qual gerenciador suprime.

Ainda não medida, em `retrieval.py`: um nome de módulo revinculado por `global` dentro de função ainda conta como vínculo único. Chamadas em decoradores e valores padrão ficam fora das relações por decisão (executam na definição); o acerto em linha de decorador foi corrigido no ciclo 8.

## Limitações conhecidas

- Decorador continuado com `\` na linha do `@` e padrão de `case` entre parênteses começando em outra linha: a linha da palavra-chave pode ficar fora do trecho.
- `nonlocal` escrito por função irmã e escritas feitas por outras funções não são acompanhados (o fatiador é intraprocedural).
- Um nome local que alcança a entrada da função sem definição aparece em `unresolved_names`; isso inclui caminhos em que ele de fato estaria sem vínculo.
- Walrus em operando não inicial de `and` no teste de um `if` é definição possível também dentro do ramo verdadeiro, onde ele certamente executou. As linhas da fatia não mudam, mas o nome pode aparecer em `unresolved_names` (1 critério em 3.307 no código real).
- `with` que suprime exceções não é modelado (ver Hipóteses abertas).
- `_irrefutable` do fatiador repete em poucas linhas a regra de `complexity._irrefutable`; unificar pede um import no topo de `slicing.py`, fora da área desta branch.

## Revisão independente das alterações do Codex

Somente leitura. Os achados abaixo são propostas para revisão; nenhuma linha da branch do Codex foi editada.

- **Tabelas publicadas**: reproduzidas em `be28d36`, `d0ca53b`, `3508bb2`, `c3db412` e `96d3fcd`. Em `fdacdaa` o medidor dá 127/127 exatos com os rótulos de `6fe300c`, que não foram alterados.
- **Corpo de classe** (`_unbound_class_reads`): um fuzzer de corpos de classe com oráculo dinâmico (4.000 programas, nomes do módulo servidos por um `__builtins__` que registra cada leitura) mostra, dentro da gramática que a análise declara tratar, 462 programas com omissão na referência, 424 em `6fe300c` e 0 em `fdacdaa` e `751dca0`. Nenhuma revisão introduziu omissão que a anterior não tinha.
- **Parâmetros de tipo** (`b8e0e2b`): 20 sondas PEP 695/696, 0 omissões antes e depois; sondas com nomes a mais caíram de 18 para 3.
- **Achado 1 — defeito confirmado, avaliador**: `benchmarks/pytest_outcomes.py` chama `config.cwd_relative_nodeid` com `str`; com pytest 9.2.0 isso levanta `AttributeError` quando há item com falha, e `pyproject.toml` aceita `pytest<10`. Nove testes de `tests/test_benchmark_suite_comparison.py` falham nessa versão. Proposta: fixar o teto do pytest ou converter o identificador antes da chamada.
- **Achado 2 — defeito confirmado, omissão em `contract_source`, anterior a esta rodada**: quando o corpo da classe sai da gramática tratada, o fallback `(_header_loads(node.body) - bound) | augmented_globals` perde leituras do módulo. Com construções fora da gramática, 723 programas com omissão em `fdacdaa` e 720 em `751dca0` (3 resolvidos, nenhum novo), todos por dois mecanismos: homônimo local da função envolvente subtraído, embora o corpo de classe não enxergue os locais da função; e alvo de atribuição aumentada no corpo da classe, que também é leitura. Exemplo mínimo: `def calcular():` / `class Livro:` / `taxa += 2` → a leitura de `taxa` no módulo não é relatada. Proposta: no fallback, contar alvos de `AugAssign` do corpo da classe como leitura e não subtrair nomes da função para leituras feitas em corpo de classe.
- **Achado 3 — defeito confirmado, processo**: o comando documentado em `docs/experimentos.md` para gravar recibos dá `complete False` quando um diretório ancestral tem configuração do pytest; só a forma `--opção=valor` com `--rootdir=.` produz `complete True`. A falha é fechada (o recibo não é aceito), mas o comando publicado não reproduz o resultado nesse ambiente.
- **Subtestes** (`d36c234`): revisão por leitura, sem defeito encontrado. Limite que permanece: quando o item pai já falhava por um subteste, uma falha nova no próprio corpo do pai continua indistinguível.
- **Contexto compacto** (`1cec286`): os pares `[linha, texto]` preservam todo o conteúdo e o foco passou para depois dos arquivos, o que estabiliza o prefixo do prompt. Sem defeito.
- **Grupo de exceções** (`c6ace14`): `try`/`except*` com um único tratador resolve os nomes; com vários tratadores, volta ao caminho conservador. Sem defeito.
- **Relatório adicional de falha** (`1609a7f`): um relatório de falha a mais passa a contar como regressão. Limite: se o tipo da falha muda e o relatório anterior some, o resultado é `inconclusive`, não `regression`; a falha é fechada.
- **Branch não integrada até `e8b2d9e`** (161 commits sobre `1609a7f`): em `slicing.py` só muda o que vem antes de `_SCOPES`. Matriz de escopos com os rótulos congelados: 71/72, igual à `main`. Fuzzer de corpo de classe (4.000 programas): os mesmos 720 programas com omissão fora da gramática do Achado 2, nenhum novo. Na árvore integrada com `d7cecfb`, a matriz de fatias dá 51/51 e 538 testes de fatia, busca e contexto léxico passam.
- **Achado 4 — defeito de processo confirmado, avaliador**: `benchmarks/holdout_python.json` entrou em `4aaa1b0` (2026-12-09 00:44), depois dos commits que implementam o que ele avalia (`74cd9fe` a `ecbac32`, ancestrais de `4aaa1b0`), e `holdout_python.md` diz que os rótulos trazem os spans e nomes de dois ensaios públicos anteriores. Funciona como régua de regressão congelada, não como conjunto inédito. As contagens "6 de 6" e "oito de oito" citadas em `66e7f36`, `3c0b853` e `e41cfad` não batem com o manifesto commitado (10 funções, 16 observações) e não puderam ser verificadas. Proposta: renomear para régua de regressão e, para um conjunto inédito, sortear casos novos depois de congelar a implementação, fora do alcance de quem implementa, ou publicar o hash do manifesto antes da execução.
- **Achado 5 — limitação, avaliador**: `verificar_holdout_python.py` lê o manifesto ao lado do próprio script (linha 14) e só imprime o SHA-256 dele; nada confere o hash esperado. `compare_pytest.py` deixa `--require-phase-evidence` e `--require-distinct-revisions` desligados por padrão, e a distinção compara os textos dos SHA, não as árvores. Proposta: `--expect-manifest-sha256`/`--expect-script-sha256` com saída 2 em divergência e modo estrito por padrão.
- A integração com a `main` do Codex (`1609a7f`) e com as branches `rsi/24h-*`, `fix/rsi-python-auxiliar-orcamento-20261209` e `exp/rsi-fast-version-4df6ed2` foi simulada com `git merge-tree` depois do ciclo 7: sem conflitos.

## Reproduzir

```shell
python -m benchmarks.medir_fatias
python -m pytest -q tests/test_slice_expression_scopes.py tests/test_slice_block_introducers.py tests/test_slice_enclosing_scopes.py tests/test_slice_match_cases.py tests/test_slice_exception_flow.py tests/test_slice_jump_guards.py tests/test_slice_possible_definitions.py
```

Para comparar duas revisões, exporte cada commit para um diretório próprio e use nos dois os mesmos `benchmarks/medir_fatias.py` e `benchmarks/casos_fatias.jsonl` do commit `90c431d`.

## Checkpoints

| Momento | Última revisão validada | Situação |
| --- | --- | --- |
| 2026-12-08 20:40 | `adb72da` | Ciclos 1 a 4 aceitos. Ciclo 5 (fluxo de exceções) em implementação. Recursos: uma execução completa da suíte por lado (≈ 14 min cada) e quatro execuções do subconjunto (≈ 2 min cada); menos de 1 GB de RAM livre, um processo pesado por vez. Continua porque restam três grupos da matriz com causa raiz conhecida e duas classes novas confirmadas. |
| 2026-12-09 07:55 | `a0dd676` | Ciclos 5, 6 e 7 aceitos; matriz 51/51. O checkpoint das 04:53 não foi registrado: a validação do ciclo 7 foi interrompida por falta de memória do sistema e só foi retomada a pedido do usuário. Rejeitado: hipótese de que o crescimento do ciclo 6 vem dos operandos dos saltos. Recursos: menos de 1 GB de RAM livre; fuzzer (3 sementes, ≈ 1 min cada), diferencial (≈ 50 s) e subconjunto da suíte (≈ 2 min) rodados em primeiro plano, um por vez. Continua porque a matriz está esgotada e o foco passa para `retrieval.py` e para a avaliação publicada dos 123 casos, que ainda não foram reexecutados nesta branch. |
| 2026-12-09 09:00 | `433e698` | Ciclo 8 aceito; 123 casos reexecutados; avaliador do Codex revisado (Achados 4 e 5); poda acima do orçamento rejeitada. Suíte congelada completa no candidato final contra `3508bb2`: 1.773 aprovados, 4 pulados e 63 subtestes nos dois lados, sem teste removido, acrescentado ou com desfecho alterado, `comparable`. Encerrado antes do teto de 48 h: não restam hipóteses fundamentadas nesta área; as abertas (`with` supressor, nome revinculado por `global`) não têm benefício demonstrado que pague a complexidade. |
