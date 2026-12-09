# Diagnóstico arquitetural para suporte a outras linguagens

Este documento avalia o que mudaria no ANACONDA para analisar Java, TypeScript, JavaScript, C e C++. É somente um diagnóstico. Nenhuma migração foi implementada, e a recomendação é não iniciar uma agora.

As citações `arquivo:linha` referem-se ao commit `3508bb2`. Os caminhos são relativos a `anaconda_harness/`, salvo indicação. A leitura foi estática. Uma amostra de 70 citações foi conferida contra os arquivos, e as contagens de módulos importadores foram refeitas pela árvore sintática.

## Conclusão

Das oito camadas avaliadas, duas já são neutras quanto à linguagem (captura e validação de evidências) e duas têm o algoritmo neutro (grafo de dependências e seleção por orçamento). O acoplamento a Python está concentrado em três pontos:

1. `parse_source` (`slicing.py:15`), importado por cinco módulos.
2. A resolução de módulos e importações (`architecture.py:19-118`).
3. O código que percorre `ast` diretamente: fatiamento, regras, complexidade e busca.

A menor mudança útil é uma costura estreita na extração de importações, sem dependência nova, seguida de um piloto em uma única linguagem. O piloto só se justifica depois de medir a demanda.

## Camadas no código atual

| Camada | Onde está hoje | Fusões observadas | Acoplamento a Python |
| --- | --- | --- | --- |
| Captura de fontes | `snapshot.inventory`, `read_inventory`, `capture` (`snapshot.py:427-462`) | Filtro de extensão e de segredos dentro da captura (`snapshot.py:292,300`) | Baixo. A lista de extensões já inclui `.java`, `.js`, `.ts`, `.tsx`, `.c`, `.cpp`, `.h` e `.hpp` (`snapshot.py:22-28`) |
| Análise sintática | `parse_source` (`slicing.py:15`) e `AstCache` (`triage.py:24`) | O parser mora no módulo de fatiamento e é importado dali por `architecture`, `retrieval`, `triage`, `hypothesis` e `conversation` | Alto |
| Resolução semântica | `_module_bindings`, `_function_names`, `_nested_body_loads` (`slicing.py:29-204`); `_function_locals`, `_module_bindings` (`retrieval.py:80-187`) | Duas implementações independentes de escopo. A resolução de módulos fica em `architecture.py:19-71` e é reutilizada por nomes privados (`retrieval.py:11`, `hypothesis.py:12`) | Alto: `symtable` (`slicing.py:161`), `builtins` (`slicing.py:46,226`), `keyword` (`architecture.py:24`) |
| Grafo de dependências | Extração em `architecture._imports` e `analyze_imports` (`architecture.py:74-168`); algoritmos em `dependencies.py` | A extração de arestas está fundida com a resolução de nomes Python | Médio. `dependencies.py` é neutro; a extração não |
| Fatiamento | `StatementGraph` (`slicing.py:246`), `contract_source` (`slicing.py:207`), `committed_slice` (`slicing.py:398`) | `committed_slice` também aplica política, captura e privacidade | Alto |
| Regras estáticas | `RULES` com despacho por tipo de nó `ast` (`static_rules.py:17,59-72`), `inspect_tree` (`static_rules.py:88`) e `complexity.py` | `inspect_snapshot` reúne análise, regras, importações, plano e complexidade (`triage.py:61-152`) | Alto |
| Seleção de contexto | `planning.plan` (`planning.py:32`), `selection_context` (`hypothesis.py:107-350`), `_targeted_context` e `_build_context` (`conversation.py:180-254`) | A expansão por importações só existe para Python (`hypothesis.py:220,236`); a função-alvo é localizada por `ast` (`conversation.py:198-206`) | Médio |
| Validação de evidências | `verify` (`cli.py:64-84`), `compare_quote` (`reporting.py:435`), `claims.py`, `ochiai` e `minimize` (`validation.py`) | Depende de `physical_lines`, que mora no módulo de fatiamento (`slicing.py:23`) e é importado por oito módulos | Baixo |

## Acoplamentos a Python

**Essenciais.** Mudam a regra ou a semântica, e não se resolvem trocando um filtro.

- Tipos de nó `ast`: as regras ANA101 a ANA104 só fazem sentido em Python (`static_rules.py:27-71`); a complexidade usa a convenção `python-ast-v1` (`complexity.py:7-8,66`); a busca e o grafo de instruções enumeram nós Python (`retrieval.py:28-30`, `slicing.py:240-243`).
- Escopo: `symtable`, `vars(builtins)`, `global` e `nonlocal` (`retrieval.py:95`).
- Módulos: a convenção `__init__`, as importações relativas por `level` (`architecture.py:58-71`) e o alias `src` (`architecture.py:51`).
- Colunas: conversão de deslocamentos UTF-8 do `ast` e tratamento de BOM (`static_rules.py:99-102`).
- Contrato: "função Python de módulo com definição única" (`slicing.py:215`).

**Incidentais.** São filtros e rótulos.

- Cerca de doze testes `.endswith(".py")`: `architecture.py:16`, `retrieval.py:197,369-370`, `hypothesis.py:220,236`, `conversation.py:192,198`, `slicing.py:400`, `triage.py:66`, `cli.py:214` e `session_state.py:23`.
- `ENGINE = "anaconda-ast/1"` (`triage.py:21`) e o método `static_ast`, exigido pelo SARIF (`sarif.py:8`) e pelos relatórios (`reporting.py:145,433`).
- Textos de ajuda que citam Python (`commands.py:21,35`; `architecture.py:191`).

**Limites calibrados em Python.** 2048 instruções e 150 mil passos no fatiador (`slicing.py:250,354`) e 20 mil nós de AST na busca (`retrieval.py:22`). O corpus de avaliação só contém Python (`experiment_data.py:18-21`, `audit_evaluation.py:47`).

## O que já é neutro

- Captura Git, ambiente isolado e limites de bytes e de arquivos (`snapshot.py:30-35`).
- Política de escopo e detecção de segredos. A expressão de atribuição aceita `:` e `=` (`privacy.py:29-35`).
- Grafo, componentes fortemente conexos, topologia e cobertura com orçamento (`dependencies.py`).
- Ordem do inventário e plano por diretórios e bytes (`planning.py`).
- Citação literal por linha (`cli.py:76-84`, `reporting.py:435`).
- Claims, recibos, Ochiai, minimização, ledger e selo.
- O formato do achado (`rule_id`, `path`, `line`, `column`, `quote`) e o SARIF (`sarif.py:13-17`), exceto pelo rótulo do método.

## Costuras mínimas

1. **`language_of(path)`**. Um predicado único no lugar dos testes de extensão. No primeiro passo é só refatoração, com saídas idênticas.
2. **Extrator de importações por linguagem**. É a única interface nova. Recebe caminho, texto e caminhos conhecidos, e devolve arestas, não resolvidas, ambíguas e estado, no formato que `analyze_imports` já produz (`architecture.py:158-168`). Com isso o planejamento e a expansão de contexto passam a valer para a nova linguagem sem tocar em `dependencies.py`.
3. **Campo `language`** na cobertura e nos relatórios. Arquivo sem suporte entra como não analisado, nunca omitido em silêncio.

Fora do escopo desta etapa: representação intermediária unificada, `StatementGraph`, resolução de escopo, despacho de regras, complexidade, grafo de chamadas da busca, `contract_source` e a troca de `parse_source` por um parser genérico. Essas partes continuam exclusivas de Python e respondem "linguagem não suportada".

## Linguagens

| Linguagem | Suposições que deixam de valer | Custo relativo | Principal risco |
| --- | --- | --- | --- |
| JavaScript e TypeScript | Escopo de bloco, hoisting e zona morta temporal invalidam as regras de vínculo. ESM e CommonJS convivem, `require` é dinâmico, os especificadores omitem a extensão e usam `index.*`, e existem `package.json#exports` e os caminhos do `tsconfig`. O ECMAScript conta U+2028 e U+2029 como fim de linha, e `physical_lines` só conta CR e LF. `.cjs`, `.mts` e `.cts` não estão na lista de extensões | Médio para importações, alto para escopo | Importações relativas resolvidas e aliases de build sem resolução, o que sugere uma cobertura que não existe |
| Java | Métodos só existem dentro de classes, o que contradiz o contrato de `contract_source`. A sobrecarga quebra a resolução só pelo nome (`retrieval.py:322-333`). O mesmo pacote dispensa importação. Há importações com curinga. Raízes como `src/main/java` diferem do alias `src` | Médio | Arestas implícitas do mesmo pacote omitidas |
| C | O pré-processador, as macros e `#if` alteram a sintaxe. `#include` depende dos caminhos do build. A unidade de tradução não é o arquivo | Alto | O resultado varia com uma configuração de build que não foi capturada |
| C++ | Tudo o que vale para C, mais templates, sobrecarga, busca dependente de argumento e namespaces. `.cxx`, `.hh`, `.hxx` e `.inl` estão fora da lista de extensões. `.h` é ambíguo entre C, C++ e Objective-C | Muito alto | Sem pré-processamento a análise é aproximada por natureza |

A biblioteca padrão do Python não analisa nenhuma dessas linguagens. O projeto declara apenas `prompt-toolkit` e `hermes-review-ledger` (`pyproject.toml:11-14`), e a documentação cita Tree-sitter só como referência (`docs/tecnicas.md:150`). Um parser nativo acrescentaria binários por gramática e por plataforma à matriz de Linux, Windows e macOS (`docs/arquitetura-anaconda.md:24`). Chamar `tsc`, `javac` ou `clang` como processo externo esbarra nas mesmas fronteiras de executáveis já aplicadas ao Git (`snapshot.py:113`).

## Riscos de migrar agora

- Regressão no núcleo Python. `slicing` é importado por onze módulos do pacote e `architecture` por cinco.
- Mudança de campos versionados dos relatórios (`ENGINE`, `python-ast-v1`, `static_ast`).
- Nova superfície de dependências nativas.
- Benefício ainda não medido.
- O roteiro do projeto pede manter os fundamentos Python "antes de ampliar a linguagem" (`docs/tecnicas.md:144`).

## Critérios para começar

1. **Demanda medida.** Os contadores `non_python` (`architecture.py:165`) e `searchable_other` (`retrieval.py:370`) já existem. Agregados por linguagem nas auditorias autorizadas, devem mostrar uma parcela relevante. O limiar cabe ao responsável pelo projeto.
2. **Corpus rotulado** da linguagem piloto, com as arestas de importação anotadas à mão. O corpus atual só tem Python.
3. **Portões do piloto.** Suíte atual sem falha nova. Saídas JSON idênticas nas fixtures Python. Precisão das arestas emitidas de pelo menos 0,95, com as não resolvidas sempre declaradas. Nenhuma dependência nova. Tempo e memória dentro da margem do ensaio existente (`docs/tecnicas.md:140`). Os limiares são sugestões.

## Etapas pequenas e reversíveis

1. Medir a demanda com os contadores existentes, sem alterar código.
2. Introduzir `language_of` e tornar públicos `_module`, `_aliases`, `_relative_base` e `_imports`, que hoje são privados e já são importados por `retrieval` e `hypothesis`. As saídas permanecem idênticas.
3. Mover `physical_lines` para um módulo neutro, com o mesmo comportamento.
4. Criar o extrator de importações da linguagem piloto com um analisador léxico da biblioteca padrão, atrás de uma opção explícita.
5. Avaliar pelos portões e desfazer se reprovar.
6. Adiar regras, fatiamento, escopo, complexidade, busca por chamadas, parser nativo, C e C++.

A ordem sugerida é TypeScript e JavaScript ou Java primeiro, conforme a medição do item 1, e C e C++ por último.

## Não verificado

- `reader.py`, `policy.py`, `workflow.py`, o ledger, o selo e `schema.json` foram lidos por busca, não por inteiro. A neutralidade dessas partes é inferência.
- Não se sabe se `schema.json` restringe os valores de `method`.
- A disponibilidade e o custo de wheels de Tree-sitter para Python 3.14 nos três sistemas não foram verificados.
- O comportamento de `privacy.py` diante de `#define CHAVE "..."` foi deduzido da expressão regular, que exige `:` ou `=`. Provavelmente não detecta, mas não houve teste.
- Não foram medidos tamanhos típicos de arquivos Java, C++ ou de bundles JavaScript frente ao limite de 48 KiB por arquivo (`snapshot.py:30`).
