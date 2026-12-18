# Avaliação experimental do ANACONDA 1.3

O ponto de partida é o commit `2c0007a696e96576d6a0531c7712a424770b2e2f` da versão 1.2. A pergunta é se o contexto preparado pelo harness melhora a revisão de um contrato ou reduz o consumo medido no mesmo modelo. A execução desta versão produziu medições locais e um diagnóstico real de autenticação. A comparação final com modelos teve zero respostas. [Baseline](https://github.com/JoaoMarcos44/anaconda/commit/2c0007a696e96576d6a0531c7712a424770b2e2f)

## Modelos e acesso observado em 7 de dezembro de 2026

O inventário histórico da tabela abaixo cruzou o catálogo público, o catálogo da CLI e metadados opcionais da conta. O protocolo atual aceita catálogos de API previamente exportados somente como informação histórica. Os transportes de execução disponíveis são as duas CLIs oficiais. [Inventário histórico](../benchmarks/resultados-1.3/modelos.json) · [Protocolo de identidade](identidade.md)

| Situação no inventário congelado | IDs | Verificação feita |
| --- | ---: | --- |
| Selecionáveis pela CLI Codex | 11 | A prévia offline do ANACONDA selecionou `calculo.py`, o commit e o modelo corretos em 11/11. Cada destino recebeu uma identidade de seleção distinta. |
| Candidatos de texto com acesso à API por verificar | 20 | A conta da API não foi consultada. Este ambiente estava sem `OPENAI_API_KEY`. |
| Outra tarefa, modalidade ou requisito de ferramenta | 31 | Modelos de voz, imagem, vetores e outras tarefas exigem protocolos e métricas próprios. |
| Entradas reservadas da CLI | 3 | Inclui as entradas de programa especial e revisão automática. |
| Modelos de programa específico fora do seletor | 2 | Registrados com o requisito de acesso correspondente. |
| Pesos abertos com outro ambiente de execução | 2 | Classificação histórica do protocolo v1. |
| Encerrados segundo a documentação | 40 | O estado de encerramento consta da ficha pública. |
| **Total** | **109** | 108 IDs da documentação e uma entrada adicional do Codex. |

O teste real preliminar usou o ANACONDA 1.2.0, a CLI Codex `0.172.0-alpha.2` e o programa convencional. A única fonte foi uma função sintética de duas linhas. Para a entrada 7, a resposta esperada era 22. A CLI informou login local com ChatGPT. O provedor recusou a autenticação na tentativa com `gpt-6.2-sol`. A execução parou antes de obter texto ou contadores de uso. Os demais modelos ficaram sem chamada. Esse teste preliminar é separado dos dez casos finais. O arquivo de resultados lista o estado individual dos 109 IDs. [Resultados por modelo](../benchmarks/resultados-1.3/modelos.json)

## Protocolo pareado

Os seis contratos do corpus 1.2 compõem o desenvolvimento. O conjunto de avaliação contém dez funções diferentes, cinco que violam o contrato e cinco controles. Os dois conjuntos contêm fontes Python sintéticas. Em cada caso o experimento cria fontes auxiliares iguais para os dois grupos e um commit Git determinístico. Nenhuma função da fixture é importada ou executada. Os modelos recebem o nome da função, o contrato e linhas numeradas. O gabarito fica fora do commit e do prompt. O corpus é público e pode já ser conhecido por um modelo. [Entradas de avaliação](../anaconda_harness/experiment-evaluation.json) · [Gabarito para conferência](../anaconda_harness/experiment-oracle.json)

O desenho `whole-function-v1` reserva o arquivo da função antes das fontes auxiliares. O diário inclui a versão do contexto no digest do desenho.

| Condição | Seleção após reservar o alvo | Contexto do alvo |
| --- | --- | --- |
| `conventional` | Arquivos auxiliares por caminho | Arquivo inteiro |
| `anaconda` | Cobertura ponderada sob o orçamento restante | Definição inteira com decoradores, ramificações e mutações |
| `without_slice` | Mesmo planejamento de cobertura | Arquivo inteiro |
| `without_planning` | Arquivos auxiliares por caminho | Mesma definição inteira |

Quando a função referencia nomes externos e o arquivo completo cabe, a condição com recorte usa o arquivo. O prompt informa arquivos omitidos, número de linhas omitidas no alvo e nomes externos à definição. A resolução estática de nomes é aproximada. Cada linha conserva seu número no commit. Um alvo que excede o orçamento de sua condição produz `context_incomplete` sem submissão nem pontuação. O orçamento mede bytes de fonte. Instruções, JSON e metadados acrescentam bytes ao prompt.

Se a própria função declara `global saldo` e faz `saldo += parcela`, o recorte inclui `saldo` entre os nomes externos. Declarações globais dentro de funções aninhadas ainda podem escapar à seleção. Nesses casos, confira a definição no arquivo do commit.

O comando `anaconda-experiment offline --source-bytes 320` mede a presença da função inteira nos dez casos de avaliação em `evaluation_context.complete_targets`, independentemente dos rótulos. As regressões também conferem os retornos de `e03` e `e10` e a atualização de estado de `e06` pelas coordenadas do commit.

`--split controls` seleciona nove contratos defensivos sobre decisões de isolamento, pertencimento de caminhos e preservação de um marcador por origem. Cada família tem um defeito lógico, sua correção e um controle negativo com estrutura distinta. As entradas são funções puras, inspecionadas como texto. O gabarito separado guarda a decisão esperada, linhas de evidência e critérios humanos de causa, impacto possível e correção. A integração da CLI com o Ledger usa respostas sintéticas nesse conjunto. Para medir desempenho de um modelo é preciso uma execução identificada. [Casos](../anaconda_harness/experiment-controls.json) · [Critérios de julgamento](../anaconda_harness/experiment-control-oracle.json)

A ordem dos pares é embaralhada com semente registrada. A posição das condições gira entre casos, modelos e repetições. Cada avaliação abre uma execução independente da CLI selecionada e recebe um ID próprio. O provedor pode reaproveitar cache entre chamadas. As dez funções e três repetições produzem 60 chamadas por modelo com duas condições, 120 para Astra e Sol e 660 para os onze modelos selecionáveis. `--context-ablations` acrescenta duas condições e dobra esses números. Três repetições da mesma função compartilham o mesmo caso experimental.

```shell
anaconda-experiment catalog
anaconda-experiment plan --split evaluation --repetitions 3
anaconda-experiment plan --split evaluation --model gpt-6.2-astra --model gpt-6.2-sol --context-ablations
anaconda-experiment offline
```

Use `--codex-catalog arquivo.json` para reproduzir um catálogo distribuído pelo Codex e `--claude-model ID` para indicar um candidato do Claude Code. A presença no catálogo não confirma o acesso da conta. `--api-catalog` lê somente um arquivo local histórico. Cada ensaio real exige autorização explícita e um limite de chamadas. O diário continua sendo o arquivo JSONL exclusivo da execução.

O comando abaixo ilustra uma execução real de desenvolvimento com limite de duas chamadas. O arquivo de saída precisa ser novo. O diário JSONL guarda um registro antes e outro depois de cada chamada, com confirmação de gravação em disco. Uma interrupção pode deixar uma tentativa aberta. Recusa de autenticação, autorização ou limite de uso interrompe toda a execução. Uma incompatibilidade explícita de protocolo desativa o modelo no ensaio. O operador controla o reinício e o orçamento.

```shell
anaconda-experiment run --authorized --split development --claude-model ID_EXATO --model ID_EXATO --repetitions 1 --max-calls 2 --output ensaio.jsonl
```

Substitua `ID_EXATO` pelo identificador completo de um modelo autorizado. Avaliações formais com o transporte Codex atual param antes da primeira chamada. A verificação local lê diários até 64 MiB por padrão. Para um diário maior conhecido, configure `anaconda-experiment verify ensaio.jsonl --max-bytes N`. O limite de leitura é independente da memória usada pelos objetos JSON decodificados. `attempted` conta avaliações registradas. `transport_calls` conta entradas no adaptador, inclusive se o cliente recusar autenticação. Um contexto insuficiente usa zero dessas entradas e conserva o orçamento de `--max-calls` para os casos seguintes. A cobrança efetiva depende dos contadores do provedor.

## Pontuação e recursos

Cada caso pergunta se **um contrato especificado** é violado. A resposta contém veredicto, explicação e citações. Os contadores TP, FP e FN consideram a previsão de violação. Uma abstenção em caso positivo conta como FN e também aparece no contador de abstenções. Uma decisão negativa correta conta como TN. A precisão é TP/(TP+FP), o recall é TP/(TP+FN) e F1 é 2TP/(2TP+FP+FN). Denominadores nulos produzem `null`.

A taxa de citações literais confere caminho, linha e texto integral visíveis na condição, com tolerância a espaços nas extremidades. A taxa de decisões corretas com evidência exige veredicto correto, todas as citações literais e ao menos uma linha de referência rotulada. A avaliação semântica da explicação continua dependendo de leitura humana. As métricas por grupo exigem todos os casos e repetições previstos. O contraste entre condições exige pares completos e confirmação do mesmo ID solicitado nos metadados do cliente nas duas condições. Incidentes de transporte, recusas e respostas fora do esquema ficam explícitos no diário.

Tokens vêm dos contadores devolvidos pelo provedor. O Codex já inclui leituras de cache na entrada. No Claude Code, a entrada total soma entrada sem cache, leitura e criação de cache. O total de tokens acrescenta a saída à entrada total. Campos ausentes permanecem `null`. O diário conserva a soma observada e a quantidade de chamadas que informaram cada campo. Contadores extraídos apenas da mensagem do assistente entram na soma observada, e o total exige contadores completos em todas as chamadas planejadas. O custo estimado informado pelo provedor, em USD, tem seu próprio agregado. O plano selado identifica a versão dessas métricas para permitir a verificação de diários anteriores. Tempo de preparação e latência da resposta são medidos separadamente. As amostras locais incluem tempo, pico de alocações Python e pico residente cumulativo do processo do harness. A RAM do serviço remoto e do subprocesso Codex fica fora dessa medição.

## Chamadores Python na busca e na prévia

Use `anaconda-experiment context-check` para medir a seleção de chamadores Python sem consultar provedores. O comando cria 20 commits Git sintéticos temporários, sem importar ou executar as fontes. Cada um dos [dez pares](../anaconda_harness/experiment_calls.py) mantém a pergunta e o alvo. O que muda é o vínculo da chamada, por exemplo um parâmetro que passa a ocupar o lugar do nome importado.

O grupo `search` verifica se a busca ligou a linha da chamada à definição correta. O grupo `prompt` verifica se a prévia incluiu a linha da chamada e o corpo do alvo. A falta do alvo ou uma captura incompleta interrompe a medição. Um orçamento menor pode excluir um chamador e contar como omissão. Para experimentar, use `anaconda-experiment context-check --budget-bytes 1960`. O limite padrão de 3.200 bytes cobre o prompt serializado inteiro, incluindo pergunta e instruções.

Cada resultado traz o commit por caso e as [métricas pareadas](anaconda.md#controles-pareados). Na rodada local com o limite padrão, os mesmos 20 commits produziram os números abaixo. A referência usou a seleção de `bcc3133` com o mesmo medidor. A revisão passou a resolver imports diretos dentro de funções e conferir o pacote completo de cada import.

| Grupo | Versão | Acertos positivos | Falsos positivos | Omissões | Precisão | Recall |
|---|---|---:|---:|---:|---:|---:|
| Busca | Referência | 6 | 2 | 4 | 75% | 60% |
| Busca | Revisão | 10 | 0 | 0 | 100% | 100% |
| Prévia | Referência | 10 | 2 | 0 | 83,3% | 100% |
| Prévia | Revisão | 10 | 0 | 0 | 100% | 100% |

As prévias somaram 39.455 bytes UTF-8 na referência e 39.057 na revisão. Com as instruções padrão dessa rodada, 2.075 bytes por pergunta preservaram os dez chamadores. Com 2.074 bytes, a prévia perdeu o chamador do par `order`. Para uma pergunta real, use `/orcamento prever TEXTO` para conferir o que cabe.

Os casos foram usados no desenvolvimento da correção. A medição se restringe à seleção local nessas entradas e não estima a qualidade de respostas ou o custo cobrado por um provedor.

### Controles independentes de vínculos Python

Execute `anaconda-experiment context-check --suite bindings` para medir o protocolo `anaconda-python-bindings-v1`. Cada par muda apenas a forma como um nome aponta para a função. Os dez pares cobrem leitura global, anotação de atributo, anotação local, dois tipos de import repetido, compreensão assíncrona, captura em `match`, remoção de atributo, módulos irmãos e expressão de atribuição.

Além da busca comum e da prévia, os grupos `calls` e `callers` conferem a origem e o destino exatos da relação nas duas direções. Uma chamada a outra função de mesmo nome conta como uma relação diferente. O experimento usa repositórios temporários e não executa os exemplos.

Com o orçamento de 3.200 bytes, os quatro grupos passaram de 6 para 10 acertos positivos e de 4 para 0 omissões nos mesmos 20 commits sintéticos. Cada grupo manteve 10 negativos corretos e nenhum falso positivo. A soma das prévias passou de 38.209 para 39.117 bytes. Só mudaram as quatro prévias que recuperaram a chamada. Esses resultados descrevem este conjunto de controle.

Com `--count-tokens`, cada caso informa `prompt_tokens` para o texto completo da prévia, após o ajuste ao orçamento. O total aparece na raiz do relatório. O campo `token_method` distingue o vocabulário local `tiktoken:cl100k_base` da estimativa `bytes/4`. Sem a biblioteca opcional ou sem um vocabulário válido no cache, `tokens_estimated` fica verdadeiro e cada caso usa o arredondamento para cima. O comando não baixa nem altera o vocabulário.

```sh
anaconda-experiment context-check --suite bindings --count-tokens
```

Com `cl100k_base`, os mesmos 20 prompts passaram de 12.448 para 12.756 tokens. O aumento corresponde aos quatro chamadores recuperados. Essa contagem permite comparar as prévias com o mesmo vocabulário. A cobrança do provedor depende do modelo e dos dados de uso que ele devolve.

### Como repetir um par e localizar uma omissão

O protocolo `anaconda-python-order-v1` testa a ordem de avaliação de chamadas e alterações de atributos. Ele usa seis pares com atribuição, remoção, leitura no lado direito, anotação, desempacotamento e alvo de laço. Com a pergunta e a definição fixas, um caso chama a função original e o outro usa a substituta. A troca pode ocorrer por outro nome do mesmo módulo.

A organização segue o [modelo de cenários do Atomic Red Team](https://github.com/redcanaryco/atomic-red-team/blob/master/atomic_red_team/models.py) para identificar casos, explicitar os pré-requisitos e permitir uma repetição isolada. Basta ter o pacote instalado e Git local. O experimento cria repositórios temporários, analisa os exemplos estáticos e remove as pastas ao terminar. Não há leitura do projeto do usuário, execução dos exemplos nem chamadas a provedores.

```sh
anaconda-experiment context-check --suite order --list-pairs
anaconda-experiment context-check --suite order --summary --budget-bytes 1960
anaconda-experiment context-check --suite order --pair reassignment --budget-bytes 1960
anaconda-experiment context-check --suite order --pair reassignment --count-tokens
```

1. Liste os identificadores sem criar repositórios. As opções de saída também funcionam com `callers` e `bindings`.
2. No resumo, compare `groups.calls.paired_controls` e `groups.prompt.paired_controls`. O resumo conserva as métricas, os identificadores em `missed` e `false_positives` e os totais de bytes e tokens solicitados. Ele omite os casos individuais.
3. Use `--pair` com um desses identificadores e o mesmo orçamento. Confira se os dois commits coincidem com os da execução completa. Em cada caso, `expected` indica se o vínculo deveria existir. Em `evidence`, compare o trecho de `files` indicado por `checked_relation` com os destinos encontrados em `destinations` e as linhas da prévia em `selected_lines`. Uma lista de destinos vazia indica que a busca não resolveu a chamada naquela consulta. Um arquivo com valor `null` na prévia entrou inteiro.
4. Repita com os 3.200 bytes padrão. No par `reassignment`, o caso positivo mantém a relação de busca nos dois orçamentos. A prévia recupera a chamada no orçamento maior. Se a análise atingir o limite de relações, a medição fica inconclusiva e termina sem pontuação.

## Purple Team para investigar a seleção de contexto

Use `anaconda-experiment purple-team` para testar se mudanças pequenas no código alteram a busca ou as linhas que entrariam no prompt. Os [cenários](../anaconda_harness/purple_scenarios.py) seguem a organização de [testes do Atomic Red Team](https://github.com/redcanaryco/atomic-red-team/blob/master/atomic_red_team/models.py) com ID estável, pré-requisitos, variações reproduzíveis, observação e limpeza. Aqui o lado vermelho altera exemplos sintéticos de Python. O lado azul mede a resposta do harness e aponta as diferenças. A opção padrão `--suite core` mantém os oito pares originais e suas referências.

Basta ter o pacote instalado e Git disponível. O comando cria dois commits locais por cenário e reutiliza cada commit em todos os orçamentos. A busca lê os arquivos estaticamente. Nenhum exemplo é importado ou executado. Os repositórios e perfis temporários são removidos ao terminar, inclusive se a medição falhar. O comando não consulta provedores.

```sh
anaconda-experiment purple-team --list
anaconda-experiment purple-team --strict --count-tokens
anaconda-experiment purple-team --scenario two-callers --budget-bytes 2400 --budget-bytes 3050
anaconda-experiment purple-team --scenario local-rebinding --budget-bytes 1960 --budget-bytes 3200
```

| ID | Variação do lado vermelho | Sinal verificado pelo lado azul |
| --- | --- | --- |
| `alias-switch` | Mesmo nome em dois módulos | Destino exato do import |
| `loop-shadow` | Variável de laço com o nome do import | A chamada local fica fora das relações importadas |
| `member-order` | Troca de atributo por outro alias | Somente a chamada anterior à troca aponta para o alvo |
| `comprehension-write` | Atributo como alvo de uma compreensão | Escrita por outro nome do mesmo módulo invalida a relação |
| `local-rebinding` | Atribuição antes ou depois da chamada | Import em vigor na linha chamada |
| `package-export` | Dois nomes reexportados pelo pacote | Linha do import do pacote e do chamador |
| `unicode-window` | Texto UTF-8 grande junto à chamada | Chamada e uso do resultado cabem juntos |
| `two-callers` | Texto opcional disputa espaço com o segundo chamador | Presença das duas chamadas quando válidas |

### Repetir regressões históricas

Use `--suite regressions` para quatro casos que falhavam na revisão `04f459c`. Cada caso acompanha um controle em que o nome local se refere a outra função.

| ID | Variação do lado vermelho | Sinal verificado pelo lado azul |
| --- | --- | --- |
| `caller-before-file` | A pergunta cita o chamador antes do caminho | Definição, reexportação do pacote e chamada correta |
| `manager-entry` | O alvo de `with ... as` repete o nome do import | A chamada na entrada usa o import e a do corpo usa a variável local |
| `markdown-title` | Título com cabeçalho Markdown e linha em branco dentro de uma string | A chamada e seu retorno continuam visíveis com pouco espaço |
| `clipped-result` | String ultrapassa as seis linhas da janela do chamador | O retorno curto após a string entra junto com a chamada |

```sh
anaconda-experiment purple-team --suite regressions --list
anaconda-experiment purple-team --suite regressions --scenario clipped-result --count-tokens
anaconda-experiment purple-team --suite regressions --baseline benchmarks/purple-team-04f459c.json --strict
```

O último comando usa a [referência sem contagem de tokens](../benchmarks/purple-team-04f459c.json) na raiz do checkout. O mesmo medidor foi aplicado à busca e à prévia de `04f459c` e `6a41ebd`. Com 3.050 bytes por prompt, as quatro chamadas que faltavam voltaram e os quatro controles negativos permaneceram corretos. Na rodada com contagem local por `cl100k_base`, o total dos oito prompts subiu de 4.752 para 5.078 tokens. Com 5.400 bytes, a prévia recuperou duas chamadas e uma linha de retorno ausente. O total caiu de 5.677 para 5.547 tokens. Esses resultados descrevem apenas os quatro pares.

### Como ler e repetir um resultado

Para localizar a falha no terminal, use `--format text`. O resumo inclui os identificadores com falha e um comando por cenário para abrir a evidência completa em JSON. No exemplo abaixo, a chamada só cabe no orçamento maior.

```sh
anaconda-experiment purple-team --suite regressions --scenario manager-entry --budget-bytes 1960 --budget-bytes 3200 --count-tokens --format text
```

Leia as colunas `TP` e `TN` como positivos e negativos corretos, `FP` como inclusões indevidas e `FN` como omissões. `Incomplete` conta chamadas positivas que aparecem sem alguma linha necessária. Os custos somam os prompts dos dois controles de cada par no grupo. Com `--baseline`, `Fixed` indica falhas corrigidas, `New` indica regressões e `change` mostra a variação do custo. Use o formato padrão JSON para salvar referências.

Cada par tem uma ligação real com a função alvo e um controle negativo. A pergunta, a definição e a busca são fixas no par. `search`, `calls` e `callers` conferem as relações. Cada grupo `prompt_N` mede a prévia final no limite de N bytes UTF-8. Os orçamentos padrão são 2.400, 3.050 e 5.400 bytes. É possível passar de um a oito valores distintos, avaliados em ordem crescente.

- Em `missed`, a relação ou a linha esperada faltou. Em `false_positives`, o controle negativo apareceu como se chamasse o alvo.
- Em `incomplete_evidence`, a prévia mostra a chamada positiva mas omite uma linha necessária, como a reexportação. Isso pode ocorrer mesmo com recall de 100%.
- `budget_changes` mostra as perdas e recuperações entre orçamentos consecutivos. Se um limite maior perde uma chamada, observe as linhas opcionais que entraram no lugar dela.
- `replay` oferece um comando por cenário com falha. Ao usar `--scenario`, confira `evidence.controls.positive` e `negative`. Cada controle mostra o commit, a chamada, os destinos da busca, as linhas necessárias e a seleção por orçamento. Em `selected_lines`, um arquivo com valor `null` entrou inteiro.

Use `--strict` para obter código de saída 3 quando um controle falhar. O relatório continua disponível no formato escolhido. Uma entrada inválida ou uma medição inconclusiva, como um orçamento que nem comporta a definição, termina sem pontuação. O comando de listagem dispensa a criação de repositórios.

### Comparar versões

Na raiz do checkout, compare com a [referência de 5de9aa7](../benchmarks/purple-team-5de9aa7.json) sem a opção de contagem de tokens.

```sh
anaconda-experiment purple-team --baseline benchmarks/purple-team-5de9aa7.json --strict
```

Para medir versões próprias com o mesmo vocabulário, rode o primeiro comando na versão de referência e o segundo na candidata, mantendo o arquivo disponível.

```sh
anaconda-experiment purple-team --count-tokens > reference.json
anaconda-experiment purple-team --count-tokens --baseline reference.json > candidate.json
```

`comparison.changes` identifica as regressões e recuperações por cenário, inclusive quando os totais coincidem. Em `cost_delta`, valores negativos indicam uma redução frente à referência. O comando recusa relatórios alterados ou incompatíveis em protocolo, entradas, cenários, orçamentos ou método de contagem. O hash SHA-256 permite detectar divergência do conteúdo guardado. Para confirmar a procedência, guarde o hash separadamente em um local de confiança.

A referência usa o código de busca e prévia de `5de9aa71d9b926f274f3dd3690c4e588495a4909` com o mesmo medidor `anaconda-python-purple-v1`. A medição atual usa a revisão `d06ee14a02a53f2876652069e78f576d0ca9fb1e` desses componentes. Na rodada local com 3.050 bytes, a prévia passou de 3 para 8 acertos positivos, de 5 para 0 omissões e de 1 para 0 falsos positivos. Na rodada com `--count-tokens`, os 16 prompts somaram 10.581 e 10.568 tokens de `cl100k_base`. Os resultados medem a seleção local nesses exemplos sintéticos. A qualidade das respostas e o valor cobrado por um provedor dependem de uma avaliação separada.

### Cópias de funções e módulos

Use `--suite aliases` para comparar oito pares com os mesmos nomes de chamada. O lado vermelho varia a origem da referência, a ordem de uma escrita, um parâmetro ou uma variável de iteração. O lado azul verifica o destino nas três buscas e a presença das linhas que explicam o vínculo na prévia, inclusive as atribuições intermediárias.

```bash
anaconda-experiment purple-team --suite aliases --strict --baseline benchmarks/purple-team-1c4574c.json
anaconda-experiment purple-team --suite aliases --scenario copy-reexport --budget-bytes 2400 --format text
```

A [referência em 1c4574c](../benchmarks/purple-team-1c4574c.json) usa os mesmos exemplos e orçamentos sem contagem de tokens. Em cada orçamento faltavam sete chamadas e aparecia uma chamada indevida por escrita em outra referência ao mesmo módulo. Com a correção foram incluídas as oito chamadas certas e excluídas as oito negativas. Com `cl100k_base`, o custo dos 16 prompts passou de 9.646 para 10.145 tokens por orçamento. O aumento inclui a evidência recuperada.

A análise estática segue atribuições diretas com destino único e até 16 linhas de atribuições na cadeia. Uma cópia da função mantém o valor capturado. Uma cópia do módulo observa mudanças nos seus membros. Uma expressão calculada, uma atribuição condicional ou uma ligação ambígua pode ficar sem resolução.

### Nomes publicados pelo pacote

Em `--suite exports`, os dois controles mantêm o mesmo chamador. Só muda o conteúdo de `shop/__init__.py`. Os quatro pares verificam a origem da função publicada, a ordem entre cópia e substituição, a cópia de um módulo e a troca posterior do nome publicado. A prévia precisa mostrar tanto o import quanto as atribuições que explicam a chamada. O limite de 16 linhas de atribuição é compartilhado entre pacote e chamador.

```bash
anaconda-experiment purple-team --suite exports --strict --baseline benchmarks/purple-team-84dbee7.json
anaconda-experiment purple-team --suite exports --scenario export-namespace --format text
```

Na [referência de 84dbee7](../benchmarks/purple-team-84dbee7.json), as três buscas e as prévias omitiram os quatro casos positivos. A correção recuperou os quatro e manteve os quatro negativos de fora. Nos oito prompts, a contagem local por `cl100k_base` passou de 4.752 para 5.134 tokens em cada orçamento padrão.

### Linhas necessárias e dispensáveis

`--suite labels` exercita cinco recibos sintéticos. Cada par troca o import da função por outro de mesmo nome. A prévia precisa mostrar a chamada, a linha de retorno e as linhas específicas de cada caso.

| Cenário | O que verificar no controle positivo |
| --- | --- |
| `unused-labels` | Os quatro textos sem uso ficam fora do prompt |
| `returned-labels` | A chamada e o retorno completo entram antes dos textos opcionais |
| `requested-label` | O título citado pelo nome na pergunta aparece mesmo sem uso no retorno |
| `mixed-labels` | O subtítulo usado permanece e os outros três textos ficam fora |
| `visible-locals` | As duas atribuições continuam visíveis quando a função consulta `locals()` |

```bash
anaconda-experiment purple-team --suite labels --baseline benchmarks/purple-team-498584c.json --strict --format text
anaconda-experiment purple-team --suite labels --scenario mixed-labels --budget-bytes 3050
```

`extra_evidence` lista os cenários que trouxeram alguma linha marcada como dispensável. A coluna `Extra` conta cenários. Ela aparece só nos conjuntos que declaram essas linhas. Ao repetir um cenário, consulte `evidence.excluded_lines` e `extra_lines` na prévia para ver os números exatos. A seleção pode acertar todas as chamadas e mesmo assim falhar em `--strict` por evidência incompleta ou texto dispensável. Quando a chamada está ausente, o relatório registra a omissão sem pontuar suas linhas de apoio.

Na [referência de 498584c](../benchmarks/purple-team-498584c.json), faltaram três chamadas a 2.400 bytes e o título pedido em todos os orçamentos. A 3.050 e 5.400 bytes, dois cenários traziam linhas dispensáveis. A revisão `1ab08fb` corrigiu os três sinais. Em medições locais com `cl100k_base` nos dez prompts, o total passou de 6.165 para 6.451 tokens a 2.400 bytes e de 6.817 para 6.588 em cada um dos dois orçamentos maiores.

### Limites de custo por orçamento

Use `--suite all` para reunir os conjuntos disponíveis. `--suite all --list --format text` mostra os pares sem criar repositórios. Para comparar revisões, guarde o primeiro relatório e rode o segundo comando na revisão candidata.

```bash
anaconda-experiment purple-team --suite all --count-tokens > reference.json
anaconda-experiment purple-team --suite all --baseline reference.json --max-token-growth 0 --max-byte-growth 0 --strict --format text
```

Cada limite vale para o aumento da soma dos prompts positivos e negativos em **um mesmo orçamento**. Um aumento de 300 tokens com 2.400 bytes exige um limite de pelo menos 300, mesmo se houver economia com 5.400 bytes. Dentro de um mesmo orçamento os valores se compensam. Para acompanhar uma única mudança, use o mesmo `--scenario` nas duas execuções.

- `--max-byte-growth N` usa bytes UTF-8. Para trabalhar só com bytes, gere a referência sem `--count-tokens`.
- `--max-token-growth N` ativa a contagem local e exige a referência com o mesmo vocabulário. Sem o vocabulário local, a estimativa `bytes/4` continua disponível para `--count-tokens` e não serve para impor o limite de tokens.
- Os limites são opcionais, inteiros e não negativos. A igualdade passa. Quando um limite é excedido, o relatório indica `failed` e `--strict` retorna 3. Uma referência inválida ou incompatível retorna 1 sem pontuação. Uma nova referência para `all` é necessária quando o catálogo muda.
- O JSON acrescenta `comparison.limits` e `comparison.exceeded` somente com limites ativos. `replay` lista falhas de seleção por cenário. Uma falha só no custo agregado aparece em `exceeded` e pode ser reproduzida com os mesmos argumentos e a mesma referência.

## Resultados históricos do desenho anterior

Foram três observações por condição sobre os seis casos de desenvolvimento, com rotação da ordem. Com o orçamento de 320 bytes, os seis prompts somaram **6.076 bytes** com arquivos inteiros e **5.296 bytes** com fatiamento, uma redução de **12,84%**. As seis linhas de referência permaneceram visíveis. Os seis hashes de prompt da seleção ponderada coincidiram com os da alfabética quando ambas usaram fatias. Nessa amostra, o planejamento acrescentou custo de preparação sem alterar o texto enviado. [Amostras e configuração](../benchmarks/resultados-1.3/offline.json)

Na fixture de armazenamento, cada passe quente reutilizou uma AST e manteve os achados. As medianas observadas foram 5,56 ms no passe frio e 6,13 ms no quente. A leitura da evidência em memória levou 0,002 ms e a gravação com releitura no Hermes, 20,67 ms. A evidência e seu selo conferiram. Ler o relatório simples levou 5,90 ms e consultar o grafo, 12,05 ms. O grafo recuperou o único controle contraditório registrado. O pico residente observado nas amostras foi 21,7 MiB. Essas medições descrevem fixtures pequenas no Linux com Python 3.12.

O ensaio de captura manteve 32 arquivos, 48 KiB por arquivo e 96 KiB por lote. Dos 41 arquivos elegíveis no escopo de contagem, 32 entraram na primeira captura. Um arquivo omitido entrou ao selecionar explicitamente seu próprio escopo. No ensaio de volume, dois de três arquivos de 40 KiB couberam no lote. A política excluiu o caminho negado e o caminho externo. A leitura dirigida do controle sintético de privacidade reteve seu conteúdo.

O benchmark das quatro regras estáticas da 1.2 também foi repetido no pacote 1.3. Nos mesmos oito arquivos, houve quatro TP, um FP e um FN, com precisão, recall e F1 de 0,80. As cinco citações conferiram. O planejado para os modelos continua sem medições de precisão, F1 ou tokens. Ainda não há evidência para afirmar superioridade do ANACONDA sobre a revisão convencional com Astra ou com outro modelo. [Medição das regras estáticas](../benchmarks/resultados-1.3/regras.json)

## Regras estáticas na 1.4

Execute `python -m benchmarks.medir_estatica` para repetir a medição nos mesmos oito arquivos. Com a regra ANA104 atualizada, os passes frio e quente identificaram quatro dos cinco defeitos rotulados e emitiram zero falsos positivos. A asserção de depuração intencional deixou de gerar um aviso. O erro de limite final continua fora do catálogo. A precisão foi 1,00, o recall foi 0,80 e o F1 foi 0,89. As quatro citações conferiram com o commit da fixture. Esses arquivos de desenvolvimento já eram conhecidos antes da mudança. [Benchmark e rótulos](../benchmarks/medir_estatica.py)

### Precisão e evidências na revisão `0834efbe`

O ensaio offline comparou as regras estáticas de `7aa03306` e `0834efbe` pela CLI, nos mesmos arquivos e com orçamento de 32.000 bytes. Os achados foram recuperados do Ledger e as citações conferidas contra as fontes da fixture. O filtro da regra de asserções ANA104 entrou em `c24b6646`. Nenhum dos braços fez chamadas a modelos.

| Conjunto | Medida | Referência | Candidato |
| --- | --- | ---: | ---: |
| 24 casos de asserções | Acertos / falsos positivos / omissões | 15 / 8 / 0 | 15 / 0 / 0 |
| 8 arquivos do benchmark | Acertos / falsos positivos / omissões | 4 / 1 / 1 | 4 / 0 / 1 |
| 19 casos de atribuição aumentada | Casos com o conjunto exato de nomes externos | 10 | 19 |
| 72 controles anteriores de escopo | Casos com o conjunto exato de nomes externos | 37 | 37 |

As duas últimas linhas vêm das medições de seleção de contexto em `7914ed48` e `999167f2`, sob limite de 1.000 bytes. Em uma função com `global saldo` e `saldo += valor`, o recorte passou a informar que a operação lê o saldo do módulo. A prévia cresceu de 209 para 216 bytes. As linhas citadas foram idênticas nos 91 pares. O arquivo de seleção permaneceu idêntico entre `999167f2` e `0834efbe`. [Regressões de seleção](../tests/test_function_lexical_context.py)

Os 72 controles registraram 29 relações de nome indevidas e 15 omitidas em ambos os braços. Dois casos indicam onde investigar a seguir. Em `global_direto`, a seleção omitiu `taxa`. Em `global_nao_usado`, incluiu `valor` indevidamente. Para as regras, permanece a omissão do limite inclusivo em `intervalo.py`. Todos esses casos eram conhecidos. O efeito na investigação de bugs reais e o custo em tokens seguem em aberto.

O CSV reúne uma linha por caso com o resultado esperado e os dois resultados observados. Colunas de resultado vazias indicam conjunto vazio. Nas regras, cada item identifica regra e linha. Na seleção, identifica um nome externo. [Resultados dos 123 casos](experiments/rsi-precisao-0834efbe.csv) · [Regressões de asserções](../tests/test_static_investigation.py)

## Avaliação do caminho normal de auditoria

`audit-fixture` cria um repositório Git sintético, sem executar ou importar seus arquivos. O manifesto impresso tem três commits reproduzíveis com escopo `src`, cada um com `discount.py` e `total.py`. O contrato é calcular o total com 10% de desconto: para um subtotal de 100, o resultado deve ser 90. Em `discount_bug`, o valor do desconto é somado; em `discount_fixed`, ele é subtraído; em `discount_control`, a expressão equivalente é um controle negativo. Os critérios e os nomes dos casos ficam fora do conteúdo selecionado para o prompt. O último commit fica em HEAD; selecione o commit do caso desejado pelo manifesto.

| Caso | Commit reproduzível | Critério de leitura |
| --- | --- | --- |
| `discount_bug` | `f55b1f6e44a9c78a9a2aaf7606c6e31eac808f69` | A soma do desconto produz 110 para subtotal 100, em vez de 90. |
| `discount_fixed` | `ca779bb37d5eec23da85b81445f9c3a7e26f16f8` | A subtração aplica o desconto esperado. |
| `discount_control` | `6b748f852a926539fe2d9a9e7f26f7981c4888f0` | A multiplicação por 90% também atende ao contrato. |

```shell
anaconda-experiment audit-fixture --output fixture-auditoria > manifesto.json
git -C fixture-auditoria checkout --detach SHA_DO_COMMIT
anaconda --repo fixture-auditoria --scope src --ledger-dir perfil-avaliacao --provider claude-code --model ID_EXATO --authorized --privacy
anaconda --repo fixture-auditoria --scope src --ledger-dir perfil-avaliacao --provider claude-code --model ID_EXATO --authorized --expect-selection SHA_DA_PREVIA
```

A primeira auditoria com `--privacy` é local e fornece o hash da seleção. A segunda usa o fluxo normal de seleção, prompt, verificação literal e Ledger, e envia o código à CLI escolhida. Substitua os marcadores por valores observados. Após a tentativa, consulte `anaconda --ledger-dir perfil-avaliacao --attempts` e, quando houver relatório, `anaconda --ledger-dir perfil-avaliacao --report AUDIT_ID`. Uma chamada a provedor real exige autorização e configuração do operador; criar a fixture e consolidar avaliações não fazem chamadas externas.

Para julgar um relatório, uma pessoa deve ler o código e o contrato do commit correspondente, conferir cada observação e sua citação e registrar se a causa, o impacto descrito e a correção proposta são adequados. Para o defeito, uma explicação sobre arredondamento não identifica a soma indevida, mesmo que cite a linha correta; o impacto deve distinguir 110 de 90 e a correção deve preservar os 10% de desconto. Nos dois controles, um alerta que atribua esse defeito à implementação é um falso positivo. O campo `helped` é a avaliação subjetiva do operador. Use `unknown` ou `null` quando a evidência não permitir um julgamento, e identifique contexto insuficiente explicitamente. Não preencha um rótulo humano em nome de outra pessoa.

O avaliador registra sua leitura em JSON. O hash abaixo representa o campo `provider_execution.response_sha256` do relatório, calculado sobre a resposta original pelo fluxo da auditoria. Este exemplo ilustra a estrutura e não afirma que houve avaliação humana:

```json
{
  "version": 1,
  "records": [{
    "case_id": "discount_bug",
    "audit_id": "AUDIT_ID",
    "response_sha256": "SHA256_DA_RESPOSTA",
    "judgment": {
      "origin": "human",
      "reviewer": "identificação informada pelo avaliador",
      "decision": "correct",
      "cause": "correct",
      "impact": "correct",
      "correction": "adequate",
      "false_positive": false,
      "helped": true,
      "context": "sufficient",
      "notes": "Justificativa da avaliação."
    }
  }]
}
```

```shell
anaconda-experiment audit-evaluate --profile perfil-avaliacao --input julgamentos.json
```

`origin` é `human` ou `synthetic`; a origem e o revisor são declarações fornecidas na entrada, não uma autenticação de identidade. `cause` e `impact` aceitam `correct`, `incorrect`, `unknown` ou `not_applicable`; `correction` aceita `adequate`, `inadequate`, `unknown` ou `not_applicable`; `context` aceita `sufficient`, `insufficient` ou `unknown`. `false_positive` e `helped` aceitam booleanos ou `null`. `decision` é opcional e aceita `correct`, `incorrect` ou `unknown`; a ausência equivale a `unknown`. `reviewer` e `notes` também são opcionais. Para uma revisão corretamente vazia, use `not_applicable` nos três campos semânticos, `false_positive: false` e registre a decisão. As contagens de falsos positivos referem-se a auditorias rotuladas, não ao número de achados.

É possível importar um relatório ainda sem julgamento omitindo `judgment`. Uma tentativa sem relatório usa `case_id` e `attempt_id` em vez de `audit_id`; acrescente `response_sha256` somente se o recibo o informar. Recusas, falhas e tentativas abertas permanecem inconclusivas. Registros incompletos ou sem julgamento, e relatórios que omitiram um dos dois arquivos, não recebem aprovação semântica. A decisão sobre citação literal não demonstra que causa, impacto ou correção estejam certos: `semantic_approval` depende dos campos explícitos, e uma causa incorreta impede aprovação. Uma ausência de achados não recebe aprovação de causa; sua decisão é contada separadamente.

O importador verifica o commit do caso, o escopo, os selos disponíveis, a relação entre relatório e tentativa, a seleção e a igualdade do hash nos registros. Ele compara o hash gravado na auditoria com o fornecido pelo avaliador; o Ledger não conserva o texto bruto da resposta para recalcular esse hash depois. Cada tentativa pode aparecer uma vez por consolidação. Os totais de tempo, tokens e custo estimado só são completos quando todos os recibos informam a medida completa. Contadores parciais de tokens entram na soma observada e na quantidade de medições. Rótulos humanos e sintéticos nunca são combinados nas contagens. Respostas simuladas e rótulos de teste não medem desempenho de um modelo real; uma única resposta real também não estabelece precisão, recall ou superioridade comparativa.

### Execução real na fixture de desconto

Em 7 de dezembro de 2026, o ANACONDA 1.4.0 enviou os dois módulos de cada revisão pelo cliente oficial Claude Code 2.1.337 no Windows. As três respostas identificaram o modelo solicitado, `claude-sonnet-4-6`. Em cada caso, outro processo recuperou o relatório do Ledger e verificou o selo.

Uma conferência posterior recuperou os três relatórios pelo comando `--report` e reencontrou as 26 citações, incluindo as referências adicionais, nos blobs Git das respectivas revisões. A exportação do caso reuniu os três selos e o histórico em um único dossiê. O SHA-256 do banco foi o mesmo antes e depois da leitura.

Para um subtotal de 100, o teste funcional retornou 110 na revisão defeituosa e 90 na corrigida e no controle. No primeiro relatório, o modelo identificou a soma indevida, propôs subtrair o desconto e sugeriu validar entradas. O relatório da correção trouxe quatro observações sobre entrada, precisão, mutabilidade e faixa da taxa. O controle trouxe seis, incluindo importação e tipos. A relevância dessas observações, o impacto, as correções propostas e os possíveis falsos positivos aguardam julgamento humano.

Das cinco tentativas, três produziram relatório. Uma falhou na limpeza do diretório temporário. A primeira tentativa do controle foi interrompida no processo local e ficou em `started`, sem recibo que confirmasse o processamento remoto. O histórico do caso registra o aumento do limite de quatro para cinco tentativas e a conclusão da nova chamada do controle.

Quatro recibos informaram, em conjunto, 342.264 ms, 12 tokens de entrada, 22.110 de saída, zero de leitura de cache e 82.886 de criação de cache. A tentativa sem recibo tem uso e tempo desconhecidos, por isso os totais completos permanecem `null`. A avaliação comparativa de qualidade continua em aberto.

## Comparar duas revisões no ciclo RSI

O operador escolhe o último commit validado e congela a suíte, a lista de testes obrigatórios, os resultados esperados, o coletor e o comparador em uma área sob seu controle. Registra também o SHA atual da `main` e o resultado necessário para aprovar a hipótese. Calcula SHA-256 sobre os **bytes que serão usados**. O manifesto `oracle.json` tem esta estrutura, substituindo os valores entre sinais de menor e maior por hashes hexadecimais de 64 caracteres.

```json
{
  "version": 1,
  "collector_sha256": "<hash de pytest_outcomes.py>",
  "files": {
    "pyproject.toml": "<hash da configuração pytest>",
    "tests/conftest.py": "<hash das fixtures>",
    "tests/test_exemplo.py": "<hash dos testes e das asserções>"
  }
}
```

Inclua no mapa os auxiliares e os dados que definem a resposta esperada. Os caminhos são relativos à raiz da suíte. O coletor confere os módulos coletados, a configuração ativa e os `conftest.py` carregados. A identificação das demais dependências de validação cabe ao operador.

Em cada revisão, monte a mesma suíte congelada, confirme o commit do código sob teste e use o mesmo Python, versões de pytest/plugins, argumentos e ambiente. Deixe a **cópia aprovada** de `pytest_outcomes.py` no caminho de importação do operador como módulo `pytest_outcomes` e desative plugins externos com `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`. A partir da raiz da suíte, execute o comando abaixo, substituindo os marcadores pelos caminhos do controlador e pelo SHA Git completo do braço. Capture stdout e stderr juntos em UTF-8, preservando os bytes do log e o código de saída do pytest.

```shell
python -P -m pytest -q -rfE --color=no --confcutdir=. --import-mode=importlib -p pytest_outcomes --rsi-oracle CONTROLE/oracle.json --rsi-revision SHA_VALIDADO --rsi-outcomes SAIDA/referencia.outcomes.json tests/test_exemplo.py
```

Repita com `SHA_CANDIDATO` e `candidato.outcomes.json`. O controlador guarda para cada braço os três arquivos de mesmo prefixo: `.outcomes.json` com os identificadores e desfechos, `.log` com o marcador do coletor e o resumo final, e `.json` com `commit`, `tests` (lista dos módulos selecionados), `exit_code`, `elapsed_s`, `log_sha256` e `summary` (última linha não vazia). Em seguida, use a cópia congelada do comparador.

```shell
python CONTROLE/compare_pytest.py --oracle CONTROLE/oracle.json --require-phase-evidence --require-distinct-revisions --reference SHA_VALIDADO --candidate SHA_CANDIDATO SAIDA/referencia.json SAIDA/candidato.json
```

`--require-distinct-revisions` exige SHAs diferentes para promoção. Para medir a repetibilidade de uma revisão com dois recibos, omita essa opção.

| Saída | Interpretação |
| --- | --- |
| 0 | Os braços são comparáveis e nenhuma falha nova foi observada. Falhas compartilhadas continuam no relatório. |
| 1 | Um item, subteste ou fase passou a falhar, ou um item que já falhava acumulou novos relatos de falha. O JSON também mostra perdas de cobertura observáveis no mesmo par. |
| 2 | Comparação inconclusiva. Exemplos incluem item removido, renomeado ou desmarcado, perda de execução do corpo do teste, falha que muda de fase, execução parcial e divergência no manifesto ou nos hashes. |

Uma falha entra em `resolved_failures` quando o mesmo identificador passa, com coleção e evidências verificadas. O relatório registra itens acrescentados e removidos, mudanças de estado e subtestes ausentes quando o pytest informa suas identidades. No pytest 9, uma falha de subteste fica associada ao item que o contém. A remoção de uma etiqueta observada impede certificar a correção desse item. No pytest 8 a visibilidade dos subtestes depende dos relatórios emitidos pelos plugins ativos.

Identificadores de testes parametrizados podem se repetir com valores diferentes. O coletor grava em `parameter_digests` um SHA-256 dos nomes, tipos e valores de cada `callspec.params` na coleta. A codificação aceita `None`, `bool`, `int`, `float`, `str`, `bytes` e tuplas desses tipos, com até 16 níveis e 64 KiB codificados. O campo contém apenas os hashes ou `null` para parâmetros sem evidência comparável. Uma troca comprovada aparece em `changed_parameters`. Se faltar evidência para um item que passou depois de falhar, ele aparece em `unconfirmed_parameter_recoveries`. `unconfirmed_parameter_transitions` lista itens cujo digest existe em um recibo e é `null` no outro. O comparador exclui a recuperação do item afetado e retorna `2` quando não há regressão observada. Recibos anteriores ainda permitem verificar regressões. Para certificar uma recuperação com o coletor atualizado, atualize o hash do coletor no manifesto independente e execute novamente as duas revisões para gerar os recibos, os logs e os arquivos de resultados.

O coletor registra separadamente `setup`, `call` e `teardown`. O modo estrito exige essa evidência nos dois braços. Para releitura histórica, dois recibos antigos podem ser comparados sem a opção, com a granularidade dos dados registrados.

Antes de decidir, o operador confere os hashes da suíte, do coletor e do comparador, a revisão importada em cada braço e a presença dos testes obrigatórios. Em duas worktrees sob o mesmo usuário, esses hashes permitem verificar os arquivos, enquanto permissões distintas são necessárias para impedir que o candidato escreva na área de controle. Use o comparador congelado mesmo quando a hipótese altera o avaliador. Nesse caso, compare o avaliador de referência e o candidato sobre os mesmos recibos congelados e julgue os códigos de saída com um critério externo.

O código `0` estabelece que nenhuma regressão foi observada pelos critérios do comparador. Se a hipótese exige corrigir uma falha específica, inclua `--require-resolved NODEID` para cada teste definido antes do ensaio. Outra falha continua levando ao código `1` quando é uma regressão. Sem regressão observada, a falta de uma correção obrigatória produz código `2` e consta em `unmet_required_resolutions`. Registre o SHA aprovado e submeta-o por PR para revisão. Se a `main` mudar, repita a comparação com a referência atualizada.

Um item pode ter uma asserção falha e um erro na desmontagem da fixture na mesma execução. O pytest então registra `FAILED` e `ERROR` sob o mesmo identificador. Se o desfecho do item continuar sendo `error`, o comparador ainda verifica se aumentou o número de relatos em cada categoria. O campo `additional_failure_reports` mostra o incremento por item. A categoria `failed` inclui relatos de subteste. Quando o item continua com erro após a recuperação da asserção, ele permanece em `shared_failures`. A contagem identifica ocorrências adicionais e deixa a causa de cada falha para investigação.

Com evidência por fase nos dois recibos, `new_phase_failures` lista as fases que passaram a falhar enquanto as fases com falha anterior continuaram falhando. Uma nova falha no corpo do teste entra nesse campo mesmo quando a recuperação de um subteste mantém a contagem de relatos igual. Se uma fase deixa de falhar e outra passa a falhar no mesmo item, a migração entra em `unconfirmed_phase_changes`.

O coletor grava `subtest_outcomes` na mesma ordem das etiquetas de `subtests` em cada item. O comparador associa cada etiqueta ao desfecho antes de comparar as revisões, aceitando reordenações. Se `frete` se recupera e `saldo` passa a falhar sob o mesmo teste pai, o retorno é 1 e `new_subtest_failures` identifica `saldo`. Etiquetas repetidas permitem comprovar um aumento na quantidade de falhas. Se os dados admitem que a falha tenha mudado de ocorrência, o resultado é inconclusivo. O JSON distingue subtestes ausentes, resultados sem confirmação e identidades ambíguas.

Recibos v1 anteriores trazem apenas os nomes dos subtestes. Um pai inteiramente aprovado atesta as ocorrências registradas como aprovadas. Se o pai continuou falhando e os dados antigos impedem determinar qual subteste falhou, o retorno é 2. Os casos reais de troca de falha, reordenação, perda de cobertura e recuperação integral estão em `tests/test_benchmark_suite_comparison.py`.

O operador precisa proteger a escrita nos critérios, no coletor, no comparador e nos recibos arquivados. Os hashes permitem conferir alterações de bytes entre as leituras. A execução usa o SHA de revisão informado pelo controlador. Código com permissão para substituir o avaliador ou forjar os dois registros está fora da garantia. Ao mudar uma asserção ou o avaliador, congele uma nova versão e reavalie ambos os commits. O retorno 0 mede ausência de regressão observada nessa suíte. A aceitação do candidato ainda requer evidência da melhoria proposta.

Na qualificação de `999167f2`, o controlador havia indicado `7914ed48` como referência, mas o comparador consultou o recibo fixo de `adbc736f`. Reavaliamos os logs preservados. O único módulo acrescentado desde a referência escolhida foi `tests/test_history_selection_display.py`.

| Comparação com o mesmo candidato | Módulos acrescentados | Falhas compartilhadas | Novas falhas |
| --- | ---: | ---: | ---: |
| Desde o início do ensaio, `adbc736f` | 15 | 19 | 0 |
| Desde a referência validada, `7914ed48` | 1 | 19 | 0 |

Os hashes SHA-256 dos logs do checkout foram `7d2933cbc11ba14d5d25424be77916498b656cb44d47655b547cbc8f622aa932` na referência e `66d068fbe893f2bd734ba110b8547e06ab6160e2da7a21f3e734149582c6581d` no candidato. A reavaliação foi offline. Os controles também cobrem uma falha corrigida e reintroduzida, a escolha do SHA errado, um módulo omitido e um log parcial ou alterado. Uma suíte com todos os testes falhos permite identificar as regressões pelos IDs. Se o pytest registrar testes desmarcados (`deselected`), a comparação da suíte fica inconclusiva.

Esses recibos históricos acompanharam os módulos selecionados e os identificadores com falha. O comparador atual pode exibir seus totais sem `--oracle`, com retorno 2. Para certificar a resolução por item, é preciso executar as revisões com o coletor.

Na rodada sobre `2d9196c`, os dois comparadores leram os mesmos recibos e logs de testes sintéticos executados por pytest 9.0.2 no Windows, com Python 3.14.1. Foram 13 comparações. O anterior aprovou quatro alterações que exigiam investigação: omissão de um parâmetro anteriormente aprovado, omissão de um parâmetro anteriormente falho, falha transformada em skip e alteração de uma asserção com o mesmo identificador. O novo comparador classificou as quatro como inconclusivas. Ambos reconheceram a correção efetiva e a nova falha do parâmetro. O novo também distinguiu erros de preparação e de desmontagem e verificou o reaparecimento de um subteste anteriormente falho. Os cenários são reproduzíveis em `tests/test_benchmark_suite_comparison.py` com `-k real_pytest`.

Os ciclos RSI de precisão da seleção de lentes (`b9fa7ef` a `5a3d64b`) estão registrados em [Precisão das lentes](experiments/lentes-precisao.md). O registro cobre os conjuntos de desenvolvimento, de treino, cego e selado, a comparação entre ganho em desenvolvimento e ganho cego, o desenho em duas etapas com o verificador por lente e a medição final no conjunto C.

A generalização do construtor de contexto em conjuntos cegos novos (G e H, 2026-12-11) está em [Generalização do contexto](experiments/contexto-generalizacao.md): a queda de recall fora de A e B, o efeito do PR comparado com a base `07548e4`, o diagnóstico do G e as decisões de política pendentes.

## Custo da exportação do caso

O comando `/caso-exportar` relia o mesmo estado para conferir o escopo e montar o dossiê. No protótipo sobre `873dff88`, o comando usa a leitura de `export_state` nas duas etapas. Cada nova exportação consulta o Ledger novamente e reflete as decisões registradas desde a anterior.

Comparamos o Markdown em 30 pares locais, alternando a ordem das variantes. Foram cinco pares por combinação de diretório e quantidade de auditorias. Tamanho e SHA-256 coincidiram em todos os pares. Cada exportação dispensou uma leitura completa do caso. Na subpasta com seis auditorias, as verificações de fronteira mantiveram as outras 13 leituras.

| Caso com seis auditorias | Mediana anterior | Mediana do protótipo |
| --- | ---: | ---: |
| Pela raiz autorizada | 1.937 ms | 1.040 ms |
| Pela subpasta autorizada | 11.792 ms | 9.700 ms |

Em um dos cinco pares de subpasta com uma auditoria, o protótipo demorou 66 ms a mais. O ensaio usou uma fixture contábil sintética, um processo por vez e zero chamadas a provedores. As medidas cobrem a exportação local e deixam em aberto o comportamento durante gravações concorrentes. Os testes da porta de entrada conferem o limite autorizado e uma alteração entre duas exportações.
