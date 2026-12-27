# Investigação estática no ANACONDA

## Fontes em várias linguagens

`/forense` e `/analisar` examinam o código-fonte UTF-8 do commit `HEAD` autorizado. A análise local descarta binários, links simbólicos, caminhos proibidos e arquivos sinalizados pelos filtros de privacidade. Ela não executa as fontes, os scripts de instalação ou o sistema de build do projeto. As alterações da árvore de trabalho ficam fora do relatório.

Use um diretório de confiança para guardar o perfil e os relatórios. No ambiente virtual do próprio ANACONDA, instale as gramáticas opcionais com `python -m pip install ".[forensics]"` na raiz do harness. Para manter uma instalação editável, use `python -m pip install -e ".[forensics]"`. O ambiente do analisador deve ficar fora do repositório investigado. O processo isolado usa apenas os analisadores locais e recebe texto por entrada padrão. A instalação das gramáticas é uma etapa separada da investigação.

```shell
anaconda --repo ./amostra --scope src --authorized --index
anaconda --repo ./amostra --scope src --authorized --forense --language Java,Rust --format json
anaconda --repo ./amostra --scope src --authorized --search defs:calcular@src/lib.rs --format compact
anaconda --repo ./amostra --scope src/lib.rs --authorized --slice 18
anaconda --report AUDIT_ID --format markdown
anaconda --verify-evidence AUDIT_ID
anaconda --repo ./amostra --scope src --authorized --compare AUDIT_ID
```

Substitua `AUDIT_ID` pelo identificador retornado na análise e use o mesmo perfil. A opção `--forensic` equivale a `--forense`. No console, use `/forense --linguagem=Rust,Java` ou `/forense --linguagem=Rust src`. O filtro vale para o comando atual. A CLI aceita `--language` ou `--linguagem` com `--index`, `--search` e `--analyze`. Uma extensão escolhe a linguagem inteira. Por exemplo, `.ts` seleciona também `.tsx`, `.mts` e `.cts`.

O filtro inclui extensões compartilhadas e mostra essa ambiguidade no relatório. Por exemplo, `--linguagem=C++` inclui cabeçalhos `.h`. A seleção de Objective-C inclui `.h` e `.m`. Marcas como `@interface` e `@implementation` orientam a escolha da gramática. A classificação pelo nome não identifica o dialeto com certeza.

### O que cada camada mostra

| Operação | Evidência e limites |
| --- | --- |
| `/indexar` | Conta os arquivos elegíveis por linguagem antes de ler o conteúdo. O catálogo reconhece 118 extensões e sete nomes especiais, incluindo `Makefile`, `Dockerfile` e `Jenkinsfile`. |
| `/forense` | Registra caminho, linguagem sugerida pelo nome, tamanho, linhas físicas, SHA-256 dos bytes originais e modo de leitura. O OID Git fica em `coverage.scanned_git_blobs`. |
| `/buscar defs:NOME` | Localiza declarações por sintaxe. Use `@CAMINHO` para focar um arquivo ou `*` para um prefixo. A [busca de texto](context-search.md) continua disponível quando não há estrutura confirmada. |
| `/buscar defs:Tipo::método` | Restringe a busca aos métodos cujo tipo foi identificado na fonte. `owner` e `owner_line` indicam o nome do tipo e a linha usada como referência. |
| `/buscar imports:MÓDULO` | Encontra [referências declaradas](context-search.md#importações-declaradas) sem carregar módulos. Experimente `imports:java.util.*` ou `imports:std::*`. |
| `/ler CAMINHO:LINHA` | Mostra o texto do commit a partir da linha indicada. A leitura respeita a política e a verificação de privacidade. |
| `/fatiar CAMINHO:LINHA` | Seleciona o arquivo e mostra o recorte da linha. A próxima pergunta pode incluir o recorte após confirmação. |
| `/integridade`, `/relatorio`, `/exportar` | Conferem o selo, mostram os resultados e exportam Markdown. Os hashes permitem conferir os bytes observados, sem classificar o comportamento do programa. |
| `/comparar [AUDIT_ID]` | Compara os hashes das fontes examinadas com o commit atual, mesmo quando a análise não gerou achados. Use o mesmo repositório e escopo do relatório original. |

O relatório separa as linguagens disponíveis em `forensics.eligible_languages` das efetivamente examinadas em `forensics.languages`. Confira `forensics.structure` e cada entrada de `forensics.files`. O modo `python_ast` usa o analisador do Python, `tree_sitter` usa a gramática local e `java_methods` indica intervalos do JDK quando a gramática Java está ausente. O modo `text` indica leitura textual. O campo `reason` distingue ausência de suporte (`text_only`), dependência indisponível (`parser_unavailable`) e estrutura não confirmada (`parse_error`).

Com todas as gramáticas instaladas, há reconhecimento estrutural para 120 dos 125 padrões de caminho. `.coffee`, `.cr`, `.lhs`, `.vala` e `.vbs` têm leitura e busca textual. Uma extensão pode ser ambígua. Por exemplo, `.m` pode representar Objective-C, MATLAB ou Octave. Sintaxe incompleta, dialetos e código gerado podem produzir lacunas.

| Grupo | Exemplos de estruturas pesquisáveis |
| --- | --- |
| Java, Rust, Go, C, C++, C#, Kotlin e Swift | Funções, métodos e declarações de tipos conforme a gramática. Inclui anotações `@interface` e construtores compactos de records Java, métodos de traits Rust, interfaces Kotlin e protocolos Swift. |
| JavaScript, TypeScript, JSX e TSX | Declarações nomeadas, funções atribuídas a variáveis, métodos privados como `#refresh`, funções com `as` ou `satisfies` e exportações CommonJS, como `module.exports = function calcular() {}`. |
| HTML, Vue, Svelte e Astro | IDs de elementos e declarações em blocos locais de script e estilo, com as linhas do arquivo original. Scripts com `src` e blocos de dados JSON ficam fora da extração de JavaScript. |
| SQL, GraphQL, CSS, SCSS, Prisma e Protocol Buffers | Tabelas, views, operações, seletores simples, modelos e mensagens. |
| PHP, Ruby, Dart, Scala, Lua, PowerShell, Bash, Zsh e outras | Subconjuntos de funções, métodos ou declarações próprias da linguagem. A busca distingue assinaturas de traits Scala e métodos abstratos, getters e setters Dart. |
| Python | Classes, funções, métodos e importações no inventário. As regras, a complexidade, o grafo de dependências e as buscas de chamadas usam arquivos `.py`. |

Cada registro guarda até 64 declarações em `spans` e até 64 referências de módulos em `imports`. As contagens `omitted_spans` e `omitted_imports` indicam o excedente. Nomes de declarações no relatório têm até 160 caracteres. As referências mostram operandos estáticos de importações em linguagens compatíveis, como `use` em Rust e `import` em Java. Nenhum destino é carregado. Uma referência indica que o nome está escrito na fonte. Ela não prova que o módulo foi instalado nem que a instrução foi executada.

Para investigar código suspeito, mantenha o fluxo local. A análise cobre fontes disponíveis no Git. Ela não descompila executáveis, não observa comportamento em tempo de execução e não determina se uma amostra é maliciosa. Um relatório sem achados das regras Python não atesta a segurança dos demais arquivos.

Em uma declaração com anotações Java ou atributos Rust, `line` pode indicar o começo do bloco. Quando o analisador localiza o nome em outra linha, `name_line` indica onde navegar. Funções declaradas juntas podem ser localizadas na mesma linha. O campo `isolated: false` indica que a declaração não pode ser recortada sozinha. Em classes Kotlin de uma linha, uma segunda análise pode inserir separadores opcionais na entrada da gramática. Os trechos exibidos e os hashes usam sempre o arquivo original.

### Percorrer repositórios grandes

Comece com `--lote=1` e aumente o número até o total informado. Use o mesmo commit, escopo, política e filtro de linguagem. A opção `--batch` é equivalente. Sem essa opção, continua valendo a seleção habitual da operação.

```shell
anaconda --repo ./amostra --scope src --authorized --index --linguagem=Java,Rust --lote=1
anaconda --repo ./amostra --scope src --authorized --forense --linguagem=Java,Rust --lote=1
anaconda --repo ./amostra --scope src --authorized --search defs:calcular --linguagem=Java,Rust --lote=1
```

No console, consulte o índice antes de ler os arquivos. Use os mesmos filtros nas três operações.

```text
/indexar --linguagem=Java,Rust --lote=1
/forense --linguagem=Java,Rust --lote=1
/buscar --linguagem=Java,Rust --lote=1 defs:calcular
```

O índice limita as sugestões de caminho do Tab aos arquivos listados. O escopo da sessão permanece o mesmo. Repita os comandos com `--lote=2` se houver outro lote. Cada análise gera seu próprio ID e selo. O índice traz `source_batch` e as demais operações trazem `coverage.source_batch`. O campo `count` é o total de lotes. Os campos `files` e `eligible_files` contam as fontes elegíveis no lote e na seleção inteira, antes dos filtros de conteúdo. A cobertura efetiva da análise está em `coverage.scanned`.

Os lotes alternam linguagens em ordem de caminho. Cada lote tem até 32 fontes e 32.000 bytes, com peso mínimo de um byte por arquivo. Uma fonte elegível maior ocupa um lote próprio. Para examiná-la, informe um orçamento suficiente, por exemplo `--review-bytes=49152` na CLI ou `/forense --lote=2 49152` no console. Os limites individuais e os do caso continuam valendo. Uma busca em um lote pode omitir referências e chamadas que atravessam lotes. Verifique o commit antes de juntar os resultados.

### Comparar duas revisões

Guarde o ID da análise. Após um novo commit, use `/comparar AUDIT_ID` no escopo original. A comparação considera somente os caminhos examinados na primeira análise que continuam disponíveis pelas regras atuais. O JSON traz os hashes anterior e atual em `source_comparison.files`. Os totais `changed` e `unchanged` indicam se os bytes mudaram. Uma mudança de CRLF para LF já altera o hash. Alterações ainda sem commit ficam de fora.

O total `unavailable` inclui arquivos que não puderam ser conferidos por motivos como privacidade, política, tamanho ou ausência no commit. Esse total não permite concluir que os arquivos foram apagados. Arquivos novos exigem uma nova análise. No console, faça a comparação antes de usar `/fatiar CAMINHO:LINHA`, que muda o escopo para o arquivo escolhido.

### Reproduzir a verificação de cobertura

O [corpus de fontes sintéticas](../benchmarks/fontes.jsonl) contém exemplos pequenos para os 125 padrões de caminho. Na raiz do harness com as dependências de teste e as gramáticas opcionais instaladas, execute `python -m pytest -q tests/test_forensic_corpus.py`. O teste cria um repositório local descartável, confere os símbolos e as linhas esperadas, os hashes e os selos, e repete a leitura simulando a ausência de analisadores opcionais. Confira se a variante `forensics` foi executada. O teste a ignora quando faltam gramáticas. Esses exemplos verificam a cobertura declarada em casos conhecidos. Não medem a precisão em todos os dialetos.

## Regras locais de Python

O motor local percorre a AST do Python e despacha cada tipo de nó às regras que o registraram. Cada regra tem ID estável, critério, severidade de triagem, observação e recomendação. É o padrão de organização do Bandit, com catálogo e formato de configuração próprios do ANACONDA. A análise funciona sem credencial de modelo e com a política de envio desativada. [Arquitetura de plugins do Bandit](https://bandit.readthedocs.io/en/latest/plugins/index.html)

```mermaid
flowchart LR
  A[Política e commit Git] --> B[Inventário e AST]
  B --> C[Imports, SCCs e cobertura]
  T[Resultados de testes importados] --> C
  C --> D[Regras locais]
  D --> E[Achados e evidências no Hermes]
  E --> H[Revisão humana e SARIF]
  B --> F[Fatia por linha]
  F --> G[Conversa após confirmação]
```

## Primeira investigação

```shell
anaconda --rules
anaconda --repo . --scope src --authorized --analyze --review-bytes 32000
anaconda --repo . --scope src --authorized --analyze --rule ANA101 --format sarif
anaconda --claims AUDIT_ID
anaconda --verify-evidence AUDIT_ID
```

No console, use `/repo CAMINHO`, `/escopo src`, `/regras` e `/analisar 32000`. A saída contém o ID da análise; a raiz Merkle fica no relatório (`/relatorio`). `/findings`, `/estado`, `/decidir`, `/relatorio` e `/exportar` usam as identidades e transições do Ledger. A cobertura local fica em `coverage.scanned`. A contagem de arquivos enviados ao provedor fica em `coverage.submitted`.

`/critico AUDIT_ID` mostra a contagem de arquivos e os bytes analisados localmente, além do estado da seleção, quando esses dados foram registrados. A contagem de arquivos enviados é separada. Campos ausentes aparecem como indisponíveis; a consulta usa o relatório salvo sem reler as fontes.

| Regra | Sinal observado | Pergunta de revisão |
| --- | --- | --- |
| ANA101 | Coleção mutável literal ou compreensão em valor padrão de função | O contrato permite compartilhar o objeto entre chamadas? |
| ANA102 | `except:` com um único `pass` | Que falhas o componente precisa tratar ou propagar? |
| ANA103 | Comparação de identidade com número literal, inclusive com sinal, texto ou bytes literais | A condição deveria comparar valores? |
| ANA104 | `assert` em arquivo fora das convenções de testes, exceto quando a condição é um literal verdadeiro ou o nome `__debug__` | A verificação precisa funcionar com Python otimizado? |

A captura geral lê no máximo 32 arquivos, 48 KiB por arquivo e 96 KiB no lote. O filtro de linguagem atua antes da leitura. A análise prioriza os alvos e resultados Ochiai do mesmo commit, depois alterna as linguagens. Consultas `defs:` dão prioridade ao arquivo solicitado antes de alternar as linguagens. Arquivos com sinais de segredo e arquivos `.py` com erro de sintaxe são omitidos da análise local. O relatório contabiliza omissões de captura, orçamento e achados além do limite de 128. Cada citação conserva até 480 caracteres da linha original. As colunas no relatório e no SARIF contam caracteres Unicode a partir de 1.

Para examinar um único arquivo maior, use `/analisar src/total.py` ou `anaconda --repo . --scope src/total.py --authorized --analyze`. A leitura local aceita até 768 KiB e ajusta o orçamento padrão apenas para esse caminho. Um valor de `--review-bytes` e o saldo de uma investigação continuam limitando a análise. A comparação usa o hash do conteúdo completo do arquivo no commit.

### Conferir o motivo do achado

As regras ignoram o ramo que uma condição literal descarta e os operandos que um `and` ou `or` deixa de avaliar após um literal decisivo. Também ignoram o corpo de um `for` sobre uma lista, tupla, sequência de bytes, string ou dicionário literal vazio. Em compreensões, um filtro literalmente falso interrompe a análise das cláusulas seguintes e do resultado. O iterável e os filtros anteriores ainda podem gerar achados. Quando a decisão depende de um parâmetro ou de uma chamada, os dois caminhos continuam em revisão. O planejador usa os mesmos ramos para contar os tipos de regra possíveis. A análise continua sem executar as fontes.

Depois de um `return`, `raise`, `break` ou `continue`, as próximas instruções do mesmo bloco ficam fora da análise. O valor de retorno e a expressão da exceção continuam em revisão. Um `yield` permite continuar. Os blocos de tratamento e `finally` são avaliados separadamente. O planejamento e a verificação compartilham o percurso da árvore para as regras habilitadas naquele pedido.

A análise também reconhece saídas diretas em todos os ramos de `if` e `elif`, ou de `match` com uma última alternativa incondicional. Uma saída direta no `finally` encerra o bloco que contém o `try`. Em um `for` sobre uma lista ou tupla literal com pelo menos um item garantido, isso vale se a primeira instrução for `return` ou `raise`. Quando o iterável pode estar vazio ou um caso pode continuar, a análise mantém as linhas seguintes.

As funções e classes declaradas diretamente no módulo continuam disponíveis para revisão mesmo depois de uma exceção que impediria importar o arquivo. A análise dessas definições também ignora instruções após uma saída no próprio corpo.

Um achado de várias linhas pode incluir até oito citações adicionais em `references`. Por exemplo, a ANA102 mostra o `except:` e cita o `pass` que justifica o alerta. Em uma comparação longa da ANA103, o recorte prioriza a operação de identidade. Na ANA104, confira as linhas da condição. O relatório, o Markdown e o grafo de evidências conservam as referências no mesmo commit. Em SARIF, procure as posições em `relatedLocations`.

Se uma linha for truncada ou uma citação adicional ficar de fora, `partial_evidence` vale `true`. Confira o trecho completo em `/ler CAMINHO:LINHA` no mesmo commit. As referências participam da identidade do achado. Uma mudança nas linhas citadas pode gerar um novo ID, inclusive ao comparar com uma auditoria antiga que só citava a primeira linha. O histórico da auditoria anterior fica preservado.

## Grafo e planejamento por cobertura

### Buscar no commit

For direct Python calls, use `anaconda search calls:checkout --repo . --scope src` to list the definitions that `checkout` calls. Use `/search callers:total` to see the lines that call `total`, including calls through resolved aliases. The same queries work with `--search` for JSON. Quote wildcard selectors in the shell, for example `anaconda search "calls:checkout_*" --repo . --scope src`.

Names are case-sensitive. An exact name selects all unambiguous module-level definitions with that name in the batch. Check the paths if more than one file defines it. For incoming calls, `unresolved_calls` counts uncertain calls across the batch and `unrelated_calls` counts calls resolved to other functions. The same source line and destination count once. A missing link cannot establish that a function never runs. The result still has a 20-line limit and reports omitted links.

Use `anaconda buscar "calcular_total" --repo . --scope src` no shell ou `/buscar calcular_total` no console. Para obter JSON com o OID e as linhas do commit, execute `anaconda --repo . --scope src --authorized --search calcular_total`.

A busca combina palavras na linha e no caminho com definições chamadas por uma função Python encontrada. Ela segue chamadas diretas no mesmo módulo e imports locais com uma resolução única. O resultado informa os sinais usados na pontuação e as linhas das chamadas. A busca devolve até 20 resultados no lote de até 32 arquivos. `coverage` distingue arquivos elegíveis, lidos e pesquisados, além das omissões por privacidade e limites da captura.

Com `import loja.preco`, a busca e a conversa reconhecem `loja.preco.total()`. O mesmo vale para `from loja.preco import total`. A seleção verifica o caminho completo do módulo, inclusive os pacotes intermediários. Um parâmetro que substitua `loja` ou uma atribuição a `loja.preco.total` impede que a chamada seja atribuída à definição original.

Um import direto dentro da função também pode resolver a chamada. Ele precisa aparecer antes dela, mesmo quando as duas instruções ocupam a mesma linha. Um import condicional ou uma atribuição concorrente deixa a relação incerta. O [ensaio local de chamadores](experimentos.md#chamadores-python-na-busca-e-na-prévia) permite medir a seleção sem enviar código.

Quando dois nomes importam o mesmo módulo, a busca e a prévia verificam alterações no atributo pelos dois nomes. Um import direto de uma função conserva o objeto que estava disponível no momento do import. A análise considera atribuições e remoções visíveis no módulo e na própria função. Não acompanha modificações dinâmicas nem deduz a ordem de execução de outras funções.

### Complexidade das funções

`anaconda analisar src` mostra a função de maior complexidade no lote selecionado. O relatório JSON da auditoria e a exportação Markdown apresentam até 128 funções ordenadas por complexidade, com nomes, caminhos e linhas. A análise parte de 1 por função e acrescenta uma unidade por decisão, incluindo condições, laços, tratadores de exceções, expressões condicionais, `assert`, operadores `and` e `or`, geradores e filtros de compreensões. Em `match`, conta cada caso que pode falhar. Métodos, funções aninhadas e assíncronas têm contagem própria. A contagem usa o corpo da definição e a convenção registrada em `cyclomatic_complexity.convention`.

### Seleção por orçamento

A unidade do orçamento de revisão é um byte UTF-8 de fonte, com custo mínimo 1 para arquivos vazios. O inventário e a análise preliminar de possíveis tipos de nó antecedem a aplicação do orçamento. O custo limita os arquivos incluídos na análise local. A seleção multilíngue atribui peso 3 à cobertura de cada linguagem. Quando o escopo tem mais arquivos do que o lote comporta, entram primeiro um arquivo de cada linguagem, depois os arquivos Python, os únicos que as regras conferem, e então os demais. Para ver o resto, use `--batch` ou `--language`. O orçamento de conversa continua sendo controlado por `/orcamento`.

Os objetivos são arquivos, pastas, tipos de regra potencialmente aplicáveis e interfaces locais identificadas pelos imports. Os pesos iniciais são 1 por arquivo, 2 por pasta, 3 por regra e 2 por interface. A maior suspeição Ochiai do arquivo acrescenta de 0 a 4 ao peso do arquivo. São escolhas configuradas nesta versão do motor. Uma regra potencialmente aplicável pode produzir zero achados.

Para até 12 objetivos, programação dinâmica por máscara calcula uma seleção de peso máximo dentro do orçamento. Acima disso, o motor escolhe ganho marginal por byte e compara o resultado com o melhor arquivo individual. O relatório identifica a estratégia usada, pesos cobertos e descobertos, custo e ordem de revisão. Tarjan agrupa componentes fortemente conexos. A ordenação topológica dos componentes coloca as dependências antes de seus consumidores. Ciclos permanecem agrupados. `/arquitetura` exibe o mapa, a ordem e os ciclos. O JSON da análise registra também BFS e DFS.

A sessão conserva até 32 ASTs em LRU, por OID Git. A chave da partição inclui raiz, perfil, escopo e política. Inventário, elegibilidade e privacidade são reavaliados em cada análise. A CLI avulsa começa com cache vazio. `/analisar` informa o orçamento usado, quantas ASTs foram preparadas e quantas foram reutilizadas. `/cache` mostra a ocupação do cache local e os tokens de cache informados pelo provedor e a duração local da última consulta, em milissegundos. `/limpar` esvazia o cache. A saída JSON inclui os contadores em `resource_usage`.

Para recortar um método Go, selecione o arquivo com `/escopo` ou cite-o na pergunta. Por exemplo, use `/perguntar Explique Reader.Read()`. O parser de Go incluído na instalação padrão localiza um tipo e um método declarados diretamente no mesmo arquivo. Inclui as linhas do tipo e do método e acrescenta imports relevantes quando cabem no orçamento. Se o arquivo tiver um vínculo capaz de sombrear o nome do receptor, a consulta é recusada antes da confirmação.

## Fatia que pode alimentar uma pergunta

```shell
anaconda --repo . --scope src/total.py --authorized --slice 17
anaconda --repo . --scope src/total.py --authorized --slice 17 --prompt "Como este valor é calculado?"
```

No console, selecione o arquivo em `/escopo`, use `/fatiar 17` e confira as linhas. A próxima pergunta apresenta o destino, o commit e os números de linha para confirmação. `/checkpoint` guarda o número da linha e `/retomar` recalcula a fatia no commit atual antes do próximo envio. `/fatiar off` volta à seleção de arquivos inteiros. A conversa inclui a fatia inteira ou informa que ela excedeu a reserva de contexto.

Para Rust e as demais fontes fora dos fluxos específicos de `.java` e `.py`, `/fatiar src/lib.rs:17` procura a menor declaração isolada que contém a linha. Se a estrutura estiver indisponível ou se a declaração compartilhar a linha com outro código, a sessão identifica uma janela de texto com até quatro linhas antes e quatro depois. Essa janela e o recorte sintático não calculam dependências. A seleção bem-sucedida altera o escopo para o arquivo.

Para Java, selecione por exemplo `/escopo src/Total.java` e use `/fatiar 17`, ou `--scope src/Total.java --authorized --slice 17` na CLI. Para esse recorte, o arquivo Java selecionado pode ter até 256 KiB; as capturas gerais continuam limitadas a 48 KiB por arquivo. O JDK 17 ou superior encontra o único método que contém a linha e inclui sua declaração completa, o package e os imports, sem incluir outras sobrecargas. O recorte conserva as linhas físicas do commit e não analisa dependências. Linhas fora de um método ou compartilhadas entre métodos são recusadas. Para evitar incluir conteúdo alheio, as extremidades do método, do package e dos imports devem conter apenas a declaração e espaços em branco.

Em Python, a consulta segue nomes lidos, definições que alcançam a instrução no fluxo modelado e cabeçalhos de controle. Conserva os números de linha do Git e lista nomes sem origem resolvida. A parte do grafo retornada contém instruções, contenção, fluxo, controle e dependência de dados. A precisão diminui com aliasing, mutação através de atributos, closures, chamadas interprocedurais, exceções e guardas de `match`. Uma fatia é um excerto para leitura. Uma linha física pode conter várias instruções. A quantidade de bytes de texto selecionado e o tamanho final do prompt são métricas diferentes.

## Testes observados e oráculo

O importador aceita resultados já obtidos pelo operador. O SHA completo do commit vincula a cobertura à captura. Cada teste precisa de um ID distinto e resultado `pass`, `fail` ou `skip`. A cobertura de cada teste aprovado ou reprovado é explícita. Linhas repetidas pelo mesmo teste contam uma vez.

```json
{"commit":"0123456789abcdef0123456789abcdef01234567","tests":[
  {"id":"limite-inferior","outcome":"fail","covered":[{"path":"src/total.py","line":17}]},
  {"id":"valor-interior","outcome":"pass","covered":[{"path":"src/total.py","line":9}]}
]}
```

Use `anaconda --ochiai cobertura.json` para consultar o ranking ou acrescente `--test-results cobertura.json` a `--analyze`. O escore é `ef / sqrt((ef + nf) * (ef + ep))`. Quando não há testes reprovados, o valor é `null`. O escore mede associação com falhas observadas. O resultado registra o SHA-256 do JSON canônico recebido. Ao associar cobertura e fonte no Ledger, a aresta `covers` só informa que a linha foi executada segundo o arquivo importado.

Para Delta Debugging, o oráculo é uma tabela de subconjuntos de condições com resultados registrados e assinatura da falha funcional. O operador pode incluir observações `unresolved`. O arquivo contém rótulos dos dados do teste.

```json
{"conditions":["limite","arredondar","cor"],"failure_id":"total-incorreto","observations":[
  {"conditions":["limite","arredondar","cor"],"outcome":"fail","failure_id":"total-incorreto"},
  {"conditions":["limite","arredondar"],"outcome":"fail","failure_id":"total-incorreto"},
  {"conditions":["limite"],"outcome":"pass"},
  {"conditions":["arredondar"],"outcome":"pass"}
]}
```

Na raiz do projeto, experimente o [exemplo acima](../benchmarks/minimizacao.json)
com `anaconda minimizar benchmarks/minimizacao.json` ou, no console,
`/minimizar benchmarks/minimizacao.json`. Para obter o JSON, use
`anaconda --minimize benchmarks/minimizacao.json`.

O comando escolhe o **menor conjunto observado** que reproduz o mesmo
`failure_id` do conjunto original.
O redutor considera todos os registros, mesmo que duas reproduções não
compartilhem nenhuma condição. Em caso de empate, prevalecem as condições
que aparecem primeiro na lista original. `minimum_observed_count` informa
quantos conjuntos distintos empataram no menor tamanho. O limite é de 256
condições e resultados contraditórios para o mesmo conjunto invalidam a entrada.

No exemplo, `reduced` contém `limite` e `arredondar`. O redutor consulta o
resultado de remover cada uma por vez e registra o número dessas consultas
em `oracle_queries`. Como ambas as remoções têm resultado conhecido e a falha
desaparece, `one_minimal` vale `true`. Essa conclusão vale para as remoções
individuais. Um subconjunto menor ainda pode estar ausente dos registros.

Quando falta evidência, `one_minimal` vale `false` e `unresolved_neighbors`
conta as remoções pendentes. Para planejar novos testes, veja até 32 itens em
`unresolved_neighbor_details`. Cada item indica qual condição remover em
`remove` e distingue um resultado ausente (`absent`) de um teste inconclusivo
(`unresolved`). `unresolved_neighbor_details_omitted` conta os demais itens.
O ANACONDA apenas consulta o arquivo local.

## Hipóteses, alternativas e integridade

Cada achado começa como hipótese. A citação guarda commit, caminho, linha e texto. A máquina de estados aceita decisões humanas justificadas. Para registrar explicações alternativas, controles negativos e observações de um revisor, importe um arquivo local associado à auditoria e ao commit exatos.

```json
{"audit_id":"AUDIT_ID","commit":"SHA_DO_COMMIT","records":[
  {"id":"alt-1","finding_id":"FINDING_ID","kind":"alternative","relation":"alternative_to",
   "source":"contrato v2, seção 4","text":"A condição é uma invariante de depuração."},
  {"id":"controle-1","finding_id":"FINDING_ID","kind":"negative_control","relation":"contradicts",
   "alternative":"alt-1","source":"resultado de CI 42, caso controle","text":"O requisito de produção também cobre este caminho."}
]}
```

```shell
anaconda --claims AUDIT_ID --evidence-file vinculos.json
anaconda --claims AUDIT_ID --expected-root RAIZ_DO_GRAFO
anaconda --verify-evidence AUDIT_ID --expected-root RAIZ_DO_RELATORIO
anaconda --report AUDIT_ID --format sarif
```

`/vinculos AUDIT_ID` seleciona uma auditoria do repositório. `/vincular ARQUIVO_JSON` inclui o lote de vínculos em uma transação. Repetir os mesmos IDs com os mesmos conteúdos é idempotente. Conflitos ou destinos inexistentes abortam todo o lote. Os tipos `test_observation`, `negative_control` e `reviewer_note` usam `supports`, `contradicts` ou `inconclusive`. A origem é uma referência declarada pelo operador. Nenhuma referência é aberta pelo importador. A decisão e a nota continuam sendo registradas por `/decidir`.

Todas as auditorias novas, inclusive as revisões com modelo, gravam uma raiz Merkle do cabeçalho e dos achados na transação do Hermes. A leitura recalcula o selo e verifica a raiz registrada. Para conferir uma cópia guardada fora do perfil, use `anaconda --verify-evidence AUDIT_ID --expected-root SHA256`. O grafo de evidências tem uma segunda raiz que muda com os vínculos ou decisões. Guarde a raiz esperada separadamente para comparar com uma referência independente. Quem pode alterar o banco e a única cópia da raiz pode reescrever ambos. Relatórios antigos continuam legíveis e exibem `legacy_unsealed`. O formato SARIF 2.1.0 está disponível para os resultados AST.

## Revisar uma hipótese com controles

| Foco | Entradas e percurso da revisão | Evidências para concluir |
| --- | --- | --- |
| `data-isolation` | Identidade autenticada, dono do registro e operação. Siga esses valores da decisão até o acesso. | Cite a decisão e o acesso. Registre o caso permitido e o controle com outra identidade. |
| `path-validation` | Raiz permitida, plataforma, representação do caminho, links e operação final. | Cite onde o caminho é resolvido e onde é usado. Identifique garantias do sistema de arquivos e os resultados registrados dos controles. |
| `redirect-credentials` | Política de redirecionamento, origem canônica e regra para campos restritos. | Cite a decisão por origem. Use marcadores sintéticos nos controles e identifique qualquer transferência efetivamente observada. |

Escolha `/skill NOME`, confira `/plano` e `/privacidade` e selecione uma auditoria com `/vinculos AUDIT_ID`. Cada registro de `/vincular` identifica o achado, a origem do registro, a justificativa e sua relação com a hipótese ou a alternativa. Use `independent_review` para um parecer de outro revisor e `post_fix_test` para uma observação sobre a revisão corrigida. Essa última exige o campo `tested_commit` com o SHA Git completo. O `commit` do lote continua apontando para a auditoria original.

Um vínculo pode conter um objeto `receipt`. Preencha-o com os resultados do procedimento que você realizou.

| Campos do recibo | Como preencher |
| --- | --- |
| `status` | Use `executed`, `not_run` ou `inconclusive`. Nos dois últimos, registre `reason`. Em `not_run`, omita `observed`. |
| `procedure`, `examined_commit`, `expected`, `observed` | Obrigatórios para `executed`. Registre o teste, a revisão completa e os dois resultados. |
| `preconditions`, `artifacts` | Informe as condições em uma lista de textos. Para cada artefato, inclua `reference` e `sha256`. Entregue os arquivos junto com o dossiê para permitir uma conferência independente. |
| `negative_control` | Registre o procedimento de controle com seu próprio estado, revisão e resultado. |
| `comparison` | Use `case_sha256` para identificar o mesmo procedimento. `before` e `after` registram estado, commit e resultado observado de cada execução. |

O importador valida campos e vínculos. O Markdown identifica os resultados e hashes de artefatos como declarações de quem os importou. Uma hipótese baseada em inspeção estática pode registrar apenas citações, condições e limitações.

`/critico` mostra as decisões humanas, evidências favoráveis ou contrárias, controles, explicações alternativas e pareceres com origem e justificativa. A lista `independent_reviews` fica vazia até que alguém registre um parecer sobre a hipótese. Os registros são declarações importadas. A origem do parecer e o commit de teste pós-correção são informados pelo revisor. O selo permite comparar o conteúdo com uma raiz guardada separadamente. O estado formal só muda por uma decisão do operador. Use `/checkpoint` e `/retomar` para continuar uma revisão e `/cobertura` para escolher o próximo escopo do commit.

## Custos e avaliação

A construção e travessia do grafo de imports dependem de vértices e arestas do lote. Tarjan e as travessias são lineares depois de ordenar os nomes. A fila da ordenação topológica acrescenta custo logarítmico por componente. A seleção exata usa até `2^12` estados e considera cada arquivo por estado. O caminho guloso recalcula ganhos no conjunto limitado de até 32 arquivos. O fatiamento aceita até 2.048 instruções e 150.000 visitas a predecessores. Ao atingir o limite, a operação falha antes de enviar a fatia.

Com o projeto instalado, execute `python -m benchmarks.medir_estatica` na raiz do checkout. O ensaio cria um commit sintético local com oito arquivos, inclui uma invariante intencional como controle negativo e um erro fora do catálogo. Registra versão, configuração, SHA do corpus, matriz de acertos e erros, correspondência das citações, validade do selo, bytes de prompt, tempo, alocações Python e pico de memória residente do processo. O pico residente é cumulativo. As medições de tempo incluem a persistência local. O número de tokens do provedor fica em `null` porque o ensaio é offline.

Consulte as medições do lançamento e a classificação de todas as candidatas. [Inventário de técnicas](tecnicas.md)

## Casos persistentes no console

Um caso registra a hipótese, o contrato esperado, os limites de recursos e o andamento de uma investigação local. A criação exige autorização explícita do diretório e do escopo. O registro não executa o código nem envia dados ao provedor. Inicie o console com `anaconda --console --repo . --scope src`; os exemplos abaixo usam arquivos JSON criados pelo operador. Use apenas dados que possam ser gravados no perfil local.

1. Salve a definição abaixo como `caso.json`, ajuste o conteúdo e use `/caso-criar caso.json`. Confirme a autorização apresentada no console. Para um comando avulso, informe `anaconda caso-criar caso.json --repo . --scope src --authorized`.
2. Consulte `/casos` e selecione um ID com `/caso ID`. `/caso` mostra o registro selecionado; `/caso off` o desvincula. Trocar o repositório ou o escopo também desvincula o caso. Ao selecioná-lo novamente, use o repositório autorizado e o mesmo escopo.
   Ao entrar no primeiro caso, você pode continuar consultando com `/relatorio` a auditoria que escolheu na sessão livre. A seleção sobrevive a `/checkpoint` e `/retomar`. Use `/caso-vincular AUDIT_ID` para incluir essa auditoria no caso. Ao trocar entre casos, `/relatorio` preserva a seleção se a auditoria estiver vinculada ou reconhecida como pendente no destino. Para consultar outra auditoria, informe `/relatorio AUDIT_ID`.
3. Registre progresso com `/caso-evento evento.json`. Um `request_id` identifica cada operação: repeti-lo com o mesmo conteúdo é idempotente; reutilizá-lo com conteúdo diferente é rejeitado. Os caminhos de `targets` e `configs` são literais, relativos à raiz Git e precisam existir no commit registrado. Alvos ficam dentro do escopo; configurações também podem estar fora dele, dentro do diretório autorizado e da política. Caminhos sensíveis continuam bloqueados.
4. Confira `/plano` e `/privacidade` antes de `/auditar`. Só o caso explicitamente selecionado é usado. Para um comando avulso de progresso, por exemplo, use `anaconda caso-evento evento.json --case-id ID --repo .`; o escopo registrado é adotado quando `--scope` não é informado.
5. Use um evento de pausa para registrar o motivo e a próxima ação. `/caso-retomar` retoma explicitamente o caso selecionado; `/caso-retomar ID` seleciona e retoma em um comando no console já aberto, com o mesmo repositório e escopo escolhidos. O resumo mostra a hipótese e a próxima ação, inclusive se o caso já estiver ativo; `/caso` continua mostrando os detalhes. Na CLI, `anaconda caso-retomar ID --repo .` e `anaconda caso-retomar --repo . --case-id ID` selecionam o escopo do caso quando `--scope` é omitido. Um escopo explícito deve corresponder ao caso. Se também informar um ID após `caso-retomar`, ele deve ser igual ao de `--case-id`. Caso o commit ou a política tenha mudado, confira a divergência em `/caso`, registre um evento de rebase autorizado e só então retome. O rebase preserva o histórico e as auditorias, mas limpa fontes, alvos e configurações da seleção anterior.
6. `/caso-vincular AUDIT_ID` associa uma auditoria selada compatível ou recupera um vínculo pendente. `/caso-exportar progresso.md` grava exclusivamente um novo arquivo Markdown, com o estado, recibos e todas as auditorias vinculadas, incluindo seus grafos e decisões. Sem auditoria, o arquivo mostra o progresso disponível. Fontes e resultados importados são declarações registradas; a exportação não os executa nem verifica novamente.

Exemplo de `caso.json`; os limites são inteiros não negativos ou `null` quando não definidos:

```json
{
  "hypothesis": "O cálculo pode ignorar um limite do contrato.",
  "contract": "O resultado permanece dentro dos limites documentados.",
  "budgets": {"source_bytes": 24000, "provider_calls": 2}
}
```

Exemplo de `evento.json` para registrar progresso e seleção explícita:

```json
{
  "request_id": "progresso-1",
  "event": {
    "type": "set",
    "fields": {
      "targets": ["src/calculo.py"],
      "configs": ["pyproject.toml"],
      "dependencies": ["Conferir o chamador do cálculo"],
      "next_action": "Comparar o limite com o contrato"
    }
  }
}
```

Exemplo de pausa; grave-o em outro arquivo e importe com `/caso-evento`:

```json
{
  "request_id": "pausa-1",
  "event": {"type": "pause", "stop_reason": "Contrato aguardando confirmação", "next_action": "Consultar o contrato"}
}
```

Após revisar conscientemente uma alteração de commit ou política, este evento autoriza a nova base:

```json
{"request_id": "rebase-1", "event": {"type": "rebase", "authorized": true}}
```

O checkpoint guarda o ID do caso selecionado. Na próxima sessão, abra o mesmo repositório e perfil e digite `/retomar`. Para um caso ativo ou pausado, o console mostra a hipótese e a próxima ação registrada. Para um caso concluído, mostra o motivo da conclusão. Se o commit ou a política mudou, consulte a divergência em `/caso` antes de continuar. A restauração preserva o estado do caso.

Se você mover o projeto junto com a pasta `.anaconda` e aceitar o histórico no novo local, use `/casos` ou `/retomar` na nova pasta. O caso conserva o diretório autorizado, os relatórios e o consumo acumulado, inclusive o das auditorias com vínculo pendente.

Para concluir a investigação, registre um evento `{"type":"complete","reason":"Motivo da conclusão"}` em `/caso-evento`. O dossiê permanece disponível para exportação.

Com um caso ativo, `/analisar` e `/forense` vinculam a análise local ao caso. Use `/forense src/lib.rs` para examinar um arquivo ou `anaconda --repo . --case-id ID --analyze --authorized` para analisar o escopo do caso. Os alvos elegíveis têm prioridade. `--rule` restringe a seleção a `.py`. O dossiê identifica os arquivos examinados e a revisão. O limite acumulado `analyzed_bytes` contabiliza a seleção de todas as linguagens. O planejamento pode ler e preparar ASTs de outros candidatos. `read_count`, `ast_parses` e `ast_cache_hits` registram a leitura e o trabalho do cache Python. A auditoria pelo provedor tem limites próprios de envio, tempo e tokens.

Se o processo parar depois de salvar um relatório e antes de vinculá-lo, o caso reconhece a auditoria pelo identificador gravado no relatório selado, pelo commit, pela política e pelo escopo. O consumo já aparece no saldo. `/caso-exportar` inclui o relatório e identifica o vínculo pendente. `/caso-retomar` conclui o vínculo sem repetir a auditoria.

Um caso comporta até 256 vínculos de auditoria, 256 vínculos de tentativa e 1.024 revisões do histórico. Uma análise local precisa de uma revisão para o relatório. Uma auditoria pelo provedor precisa de duas para registrar a tentativa e o relatório. O plano e a prévia indicam em `capacity_blockers` qual limite impede a operação. Os relatórios pendentes entram nessa conta. Durante uma auditoria, o console mantém as consultas e a exportação disponíveis e pede que alterações no caso aguardem a liberação do perfil.

O plano informa bytes UTF-8 por prompt. No caso, `budget_status` discrimina o total conhecido, o número de recibos com medição ausente e o saldo de cada limite. Uma tentativa iniciada e o relatório que ela produziu contam uma só vez. Chamadas e bytes de fonte conhecidos entram na verificação antes do próximo envio. Para tempo e tokens do modelo, a verificação usa o que as chamadas anteriores informaram. Uma chamada em andamento pode ultrapassar o saldo observado. Um recibo com medida desconhecida impede outro envio quando há limite para essa medida.

Para o Claude Code, o total inclui entrada, leitura de cache, criação de cache e saída informadas no recibo. No Codex, os tokens lidos do cache já integram o contador de entrada. Os componentes permanecem disponíveis para consulta em separado.

Se `usage_source` indicar `assistant_message`, os valores observados entram em `known`, mas o consumo final ainda é desconhecido. Nesse caso, `remaining` fica em `null` para os contadores de tokens. Um limite de tokens ativo impede outro envio, mesmo quando a mensagem parcial trouxe todos os contadores.
