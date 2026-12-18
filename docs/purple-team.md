# Purple Team para investigar a seleção de contexto

Use `anaconda-experiment purple-team` para testar se mudanças pequenas no código alteram a busca ou as linhas que entrariam no prompt. Os [cenários](../anaconda_harness/_purple_cases) do [catálogo](../anaconda_harness/purple_scenarios.py) seguem a organização de [testes do Atomic Red Team](https://github.com/redcanaryco/atomic-red-team/blob/master/atomic_red_team/models.py) com ID estável, pré-requisitos, variações reproduzíveis, observação e limpeza. Aqui o lado vermelho altera exemplos sintéticos de Python. O lado azul mede a resposta do harness e aponta as diferenças. A opção padrão `--suite core` mantém os oito pares originais e suas referências.

| Conjunto | Pares | O que exercita |
| --- | ---: | --- |
| `core` | 8 | Imports, escopos, escritas e orçamentos |
| [`regressions`](#repetir-regressões-históricas) | 4 | Falhas de seleção já reproduzidas |
| [`aliases`](#cópias-de-funções-e-módulos) | 8 | Atribuições diretas e cópias de módulos |
| [`labels`](#linhas-necessárias-e-dispensáveis) | 5 | Valores usados, solicitados ou dispensáveis |
| [`exports`](#nomes-publicados-pelo-pacote) | 4 | Atribuições no inicializador do pacote |
| [`lifetime`](#nomes-temporários) | 6 | Cópias e escritas antes da troca de um nome |
| [`locals`](#nomes-locais-que-mudam-de-valor) | 6 | Reutilização de nomes dentro de uma função |
| [`spacing`](#comentários-e-linhas-em-branco) | 5 | Retornos separados da chamada e peso de comentários |
| [`chains`](#atribuições-encadeadas) | 6 | Uma origem comum para dois ou mais nomes |
| [`imports`](#nomes-importados-e-reutilizados) | 8 | Nomes importados que passam a guardar outros valores |
| [`returns`](#retornos-após-vários-textos) | 6 | Retorno direto depois de várias atribuições de texto |
| [`facades`](#funções-movidas-para-outro-módulo) | 7 | Uma função muda de arquivo e mantém o caminho de importação |
| [`reimports`](#imports-locais-de-origens-diferentes) | 8 | Um nome local importado de módulos diferentes |
| [`branches`](#mudanças-condicionais-de-nomes) | 8 | Cópias e substituições em caminhos alternativos |
| `all` | 89 | União dos conjuntos anteriores |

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

## Repetir regressões históricas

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

## Como ler e repetir um resultado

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

Use `--strict` para obter código de saída 3 quando um controle falhar. O relatório continua disponível no formato escolhido. Uma entrada inválida ou uma medição inconclusiva, como um orçamento que nem comporta a definição, termina sem pontuação. A listagem dispensa a criação de repositórios. Use `--list` com `--suite` e saída `json`, `text` ou `html`. Opções que exigem uma medição, como `--baseline`, `--count-tokens` ou `--budget-bytes`, geram erro com `--list`.

## Repetir parte do catálogo

Repita `--scenario` para investigar vários pares em uma rodada. Use `--suite all` para misturar conjuntos. Somente os pares indicados serão criados e medidos.

```sh
anaconda-experiment purple-team --suite all --scenario retired-write --scenario copy-local --strict --breakdown --format text
```

O comando valida todos os IDs antes de criar repositórios. Use a grafia exata do catálogo e indique cada ID uma única vez. A ordem das opções não altera a medição. O relatório segue a ordem do catálogo. Ao comparar versões, use o mesmo conjunto e os mesmos IDs nos dois comandos. Com vários pares, o resumo mostra os resultados do grupo e como repetir cada falha.

Para ver as linhas escolhidas em cada controle, indique um único ID. No formato de texto, `(full)` significa que o arquivo entrou inteiro. `Missing` aponta linhas de apoio ausentes e `Unnecessary` indica linhas dispensáveis que entraram na prévia.

```sh
anaconda-experiment purple-team --scenario two-callers --budget-bytes 2080 --budget-bytes 2100 --budget-bytes 2208 --format text
```

Neste exemplo, a pergunta cita primeiro `invoice` e depois `checkout`. No controle positivo, com 2.080 bytes só cabe a chamada de `checkout`. Com 2.100, a chamada de `invoice` passa a caber e tem prioridade. Com 2.208, as duas aparecem. Um orçamento maior pode trocar as linhas selecionadas. Confira a evidência de cada prévia antes de interpretar a mudança de pontuação.

## Comparar orçamentos em pouco espaço

Salve a medição completa em JSON. Depois use `--format compact` para consultar o resultado em uma linha sem repetir os testes.

```sh
anaconda-experiment purple-team --suite all --breakdown --count-tokens > measured.json
anaconda-experiment purple-team --from-report measured.json --format compact --strict
```

- `passing_budgets` reúne os limites em bytes por prompt que passaram em todas as verificações. Uma falha de busca afeta todos os orçamentos. Uma falha de seleção, evidência ou custo afeta o orçamento correspondente.
- `lowest_cost_budget` é o orçamento aprovado de menor custo total em `totals`. Cada total cobre as duas prévias de cada par. O critério `cost_metric` usa tokens medidos localmente quando disponíveis e bytes UTF-8 nos demais casos, inclusive com estimativas por `bytes/4`. Em caso de empate, vence o menor orçamento. Sem orçamento aprovado, o valor é `null`.
- `issues` conserva os IDs com falha. Em comparações, `comparison` mantém as diferenças de seleção, os totais e os limites excedidos. `over_limit_deltas` mostra os aumentos dos pares que ultrapassaram limites individuais. `--strict` devolve 3 se qualquer verificação falhar, mesmo quando outro orçamento passa.
- `source_report_sha256` identifica o relatório completo. Use o JSON original para `--baseline` e `--from-report`. O resumo omite trechos, comandos de repetição e o detalhamento dos pares aprovados.

Os formatos de texto e HTML também mostram a comparação quando há vários orçamentos. Ela se limita aos valores testados e aos critérios de cada par. Para ver como a decisão muda com pouco espaço, experimente o comando abaixo. A chamada aparece nos dois orçamentos. O retorno exigido só cabe no maior.

```sh
anaconda-experiment purple-team --suite spacing --scenario comment-weight --budget-bytes 2050 --budget-bytes 2400 --format compact
```

Na revisão `7d1de9a`, com 46 pares e os três orçamentos padrão, `cl100k_base` contou 4.690 tokens no relatório com `--breakdown` e 168 no resumo da mesma medição. A diferença só se aplica a quem usa a saída como contexto. Os 92 prompts de cada orçamento custaram 58.739, 59.182 e 60.415 tokens, respectivamente. O menor total aprovado ocorreu com 2.400 bytes por prompt. A qualidade de uma resposta real pode depender de linhas opcionais presentes apenas com mais espaço.

## Ler o relatório sem rede

Use `--format html` para gerar uma página autônoma no terminal. O comando escreve na saída padrão. Escolha nomes de arquivos novos para evitar que o redirecionamento substitua resultados anteriores.

```sh
anaconda-experiment purple-team --suite all --list --format html > catalog.html
anaconda-experiment purple-team --suite all --breakdown --count-tokens --strict --format html > controls.html
anaconda-experiment purple-team --scenario two-callers --budget-bytes 2080 --budget-bytes 2100 --budget-bytes 2208 --format html > callers.html
```

Abra o arquivo localmente. O catálogo reúne a variação e o resultado esperado. Na página de resultados, cada orçamento tem sua própria tabela. Expanda **Pair costs** para ver os custos por par. A página já abre os grupos com excesso de custo e lista os pares acima do limite primeiro. As diferenças com sinal usam a referência da opção `--baseline`. As mudanças entre dois orçamentos são identificadas pelo orçamento anterior.

- `Precision n/a` indica que a busca ou a prévia não trouxe nenhuma chamada positiva nem falsa positiva. Confira o recall e as omissões.
- Um controle pode falhar com precisão e recall de 100% se uma linha de apoio estiver ausente, entrar uma linha dispensável ou o custo exceder o limite.
- Com um ID, confira as linhas por controle. Com vários, consulte o comando para repetir cada falha de seleção.
- A página contém apenas texto e estilos locais, dispensa JavaScript e não carrega recursos da internet. `--strict` continua retornando 3 para falhas mesmo quando o relatório foi escrito com sucesso.
- O SHA-256 em **Scenarios and report identity** identifica o conteúdo medido no protocolo JSON. Para usar `--baseline`, guarde o relatório em JSON.

## Reabrir uma medição salva

Guarde o JSON original e use `--from-report` para gerar outra apresentação ou comparar custos. Só o primeiro comando abaixo mede as prévias. Os outros leem o arquivo sem Git, sem vocabulário local e sem consultar provedores.

```sh
anaconda-experiment purple-team --suite all --breakdown --count-tokens > measured.json
anaconda-experiment purple-team --from-report measured.json --format text
anaconda-experiment purple-team --from-report measured.json --format html > measured.html
```

Para aplicar outro limite aos mesmos dados, compare duas medições compatíveis. No exemplo abaixo, os pares da versão atual já foram medidos e a referência está no repositório. O último comando termina com código 3 porque o limite de 155 bytes por par é ultrapassado.

```sh
anaconda-experiment purple-team --suite labels --breakdown > receipts.json
anaconda-experiment purple-team --from-report receipts.json --baseline benchmarks/purple-team-498584c-pairs.json --max-pair-byte-growth 155 --strict --format html > costs.html
```

- Para `--from-report`, use a saída original gerada sem `--baseline`. O arquivo define conjunto, cenários, orçamentos e método de contagem. Ao reabrir, omita `--suite`, `--scenario`, `--budget-bytes` e `--count-tokens`. Para outra seleção ou medição, execute novamente os cenários.
- Se a medição inclui `--breakdown`, a referência para compará-la também precisa incluir o detalhamento. Custos que não foram registrados ficam indisponíveis. Uma estimativa de tokens continua sendo uma estimativa ao reabrir.
- Com `--report-sha256` e `--baseline-sha256`, confira os dois identificadores registrados separadamente. Para um único cenário, o leitor confere as linhas e os destinos das chamadas e recalcula os indicadores a partir das observações salvas. Com vários cenários, o JSON permite conferir os totais, as listas de falhas e os custos registrados. Em ambos os casos, a comparação usa os identificadores de entrada salvos. A versão instalada da busca só é exercitada em uma nova medição.

## Investigar um par da medição original

Para descobrir quais linhas faltaram mesmo depois de atualizar o harness, use
`--keep-evidence` ao medir. Consulte o resumo e escolha um ID. No exemplo
abaixo, só o primeiro comando cria repositórios e calcula prévias.

```sh
anaconda-experiment purple-team --suite all --budget-bytes 2210 --budget-bytes 2400 --count-tokens --breakdown --keep-evidence > run.json
anaconda-experiment purple-team --from-report run.json --format compact
anaconda-experiment purple-team --from-report run.json --inspect return-used --format text
anaconda-experiment purple-team --from-report run.json --inspect return-used --format html > return-used.html
```

O JSON de vários pares ganha `observations`. Para cada controle o arquivo
registra o commit sintético, os destinos encontrados nas três buscas,
as linhas selecionadas e os custos por orçamento. O texto vem dos exemplos
instalados. O leitor verifica o hash desses exemplos e recalcula os
indicadores de todos os pares antes de mostrar um deles. Se um exemplo
registrado mudou, abra o arquivo com a versão do catálogo que o gerou.
O acréscimo de outros IDs ao catálogo não altera a consulta.

Com 73 pares e esses dois orçamentos, o arquivo passou de 18.176 para
168.955 bytes. Os 146 commits sintéticos e as 292 prévias foram os mesmos.
Em `return-used`, o retorno da linha 14 e a atribuição da linha 5 ficaram
de fora com 2.210 bytes. A prévia completa ocupou 2.211 bytes. Uma medição
adicional com esse limite exato recuperou ambas as linhas.

- Use `--keep-evidence` na saída JSON de uma medição original, sem
  `--baseline`. Com um único par o JSON já inclui as linhas. Em um relatório
  agregado antigo, `--repeat run.json --keep-evidence` cria uma medição
  atual. As linhas da execução antiga não podem ser recuperadas pelos totais.
- Com `--inspect ID`, o resultado tem o formato e o hash próprios de uma
  medição individual. `--strict` avalia o par escolhido. Para avaliar o
  conjunto completo, omita `--inspect`.
- Para comparar o mesmo par em dois arquivos, acrescente `--baseline old.json`.
  Os dois devem incluir esse ID, as evidências e as mesmas condições de
  medição para o par. Os demais IDs podem variar. Use `--report-sha256` e
  `--baseline-sha256` com os valores dos arquivos completos, guardados à parte.
  O campo `comparison.baseline_sha256` identifica a referência completa.

## Medir de novo os mesmos pares

Use `--repeat` com o JSON original de uma medição, gerado sem `--baseline`. O comando cria novos repositórios temporários e executa a versão instalada da busca e da prévia. Ele recupera os IDs na ordem do catálogo, os orçamentos e o método de contagem. Assim, uma seleção salva com `--suite all` pode ser repetida mesmo depois de o catálogo ganhar novos pares.

| Objetivo | Opção | O que muda |
| --- | --- | --- |
| Consultar o resultado salvo | `--from-report run.json` | Sem Git ou nova medição |
| Ver as linhas de um par salvo | `--from-report run.json --inspect return-used` | Reconstrói o par a partir das observações salvas |
| Repetir os pares originais | `--repeat run.json` | Novas observações, com verificação das entradas originais |
| Conferir o que melhorou ou piorou | `--repeat run.json --baseline run.json` | Compara a nova medição com a salva |
| Investigar só as falhas anteriores | `--repeat run.json --failed-only` | Mede os pares afetados em todos os orçamentos originais |

Experimente a [referência de imports](../benchmarks/purple-team-65c2652.json). A primeira linha mede oito pares e mostra as diferenças. A segunda mede os sete que falhavam. O par que acertou os dois controles na versão antiga fica de fora.

```sh
anaconda-experiment purple-team --repeat benchmarks/purple-team-65c2652.json --baseline benchmarks/purple-team-65c2652.json --strict --format text
anaconda-experiment purple-team --repeat benchmarks/purple-team-65c2652.json --failed-only --format compact
```

Para reproduzir uma triagem de orçamento, salve o relatório antes de restringir a seleção. No catálogo de 73 pares com `facades`, quatro pares falharam em 2.210 bytes e passaram em 2.400. A segunda medição criou oito repositórios em vez de 146 e refez 16 prévias em vez de 292. Com `cl100k_base`, o total de tokens dessas prévias passou de 185.738 para 10.172 porque a seleção ficou menor. O custo por par repetido permaneceu igual. Nenhuma prévia foi enviada a um modelo.

```sh
anaconda-experiment purple-team --suite all --budget-bytes 2210 --budget-bytes 2400 --breakdown --count-tokens > run.json
anaconda-experiment purple-team --repeat run.json --failed-only --format html > failures.html
```

- `--failed-only` seleciona a união das omissões, falsos positivos, evidências incompletas e linhas dispensáveis, sem duplicar pares. Os IDs vêm dos indicadores conferidos. A CLI nunca executa comandos gravados no relatório. Se todos passaram, a opção retorna código 1 sem iniciar Git. Use `--strict` para obter código 3 se a nova medição ainda apresentar falhas.
- Uma repetição completa confere o hash de entrada depois de reconstruir os commits. Com `--keep-evidence` na medição original, a repetição também confere os commits do subconjunto de falhas. Um relatório agregado sem as observações só permite conferir o conjunto inteiro. Para comparar um subconjunto, forneça uma referência dos mesmos pares e orçamentos. Confira `--report-sha256` e `--baseline-sha256` com valores guardados separadamente.
- Para repetir, omita `--list`, `--scenario`, `--suite`, `--budget-bytes`, `--count-tokens` e `--from-report`. O detalhamento por par é preservado e pode ser acrescentado com `--breakdown`. Uma medição estimada continua usando `bytes/4`. Uma medição com `cl100k_base` exige o vocabulário local correspondente.
- Valores conflitantes de conjunto, arquivo de medição, referência, hash esperado ou limite de crescimento retornam código 1 antes da medição. A seleção manual aceita vários IDs com `--scenario` e até oito valores distintos de `--budget-bytes`.

## Comparar versões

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

### Conferir uma referência conhecida

Se você registrou o campo `report_sha256` em um local de confiança, use `--baseline-sha256` para exigir exatamente essa referência. O comando a seguir confere os seis pares da suíte `locals` na raiz do checkout.

```sh
anaconda-experiment purple-team --suite locals --baseline benchmarks/purple-team-6cd5721.json --baseline-sha256 2a387c12ff327619818e9bb4148da17529682902b44443d57cb455f7e2017a18 --breakdown --strict --format text
```

Esse valor identifica o conteúdo do relatório sem o próprio campo de hash, com chaves ordenadas e codificação UTF-8. A indentação do arquivo não afeta o cálculo. Ler o valor do mesmo arquivo durante a comparação não confirma a procedência.

Antes de executar o Git, a comparação verifica o hash, os IDs e os totais dos controles, as taxas de precisão e recall, a coerência dos custos e as mudanças entre orçamentos. Um par cuja chamada faltou não pode, ao mesmo tempo, ser contado como uma chamada com linhas de apoio ausentes. Uma referência inconsistente encerra a medição com código 1, sem pontuação. A confirmação final de `inputs_sha256` usa os commits sintéticos da nova medição.

## Cópias de funções e módulos

Use `--suite aliases` para comparar oito pares com os mesmos nomes de chamada. O lado vermelho varia a origem da referência, a ordem de uma escrita, um parâmetro ou uma variável de iteração. O lado azul verifica o destino nas três buscas e a presença das linhas que explicam o vínculo na prévia, inclusive as atribuições intermediárias.

```bash
anaconda-experiment purple-team --suite aliases --strict --baseline benchmarks/purple-team-1c4574c.json
anaconda-experiment purple-team --suite aliases --scenario copy-reexport --budget-bytes 2400 --format text
```

A [referência em 1c4574c](../benchmarks/purple-team-1c4574c.json) usa os mesmos exemplos e orçamentos sem contagem de tokens. Em cada orçamento faltavam sete chamadas e aparecia uma chamada indevida por escrita em outra referência ao mesmo módulo. Com a correção foram incluídas as oito chamadas certas e excluídas as oito negativas. Com `cl100k_base`, o custo dos 16 prompts passou de 9.646 para 10.145 tokens por orçamento. O aumento inclui a evidência recuperada.

A análise estática segue atribuições diretas a nomes simples, com até 16 linhas de atribuições na cadeia. Uma cópia da função mantém o valor capturado. Uma cópia do módulo observa mudanças nos seus membros. Se uma cadeia ultrapassar o limite, ela ainda pode indicar que um membro foi substituído. A cadeia incompleta não comprova uma chamada. Uma expressão calculada, uma atribuição condicional ou uma ligação ambígua pode ficar sem resolução.

## Atribuições encadeadas

Em `unit = charge = unit.total`, o Python avalia `unit.total` uma vez, antes de substituir `unit`. Os dois nomes recebem a mesma função. Já em `first = second = rates`, os nomes se referem ao mesmo módulo. Uma escrita em `second.total` também altera o que `first.total` e `rates.total` vão chamar.

```sh
anaconda-experiment purple-team --suite chains --baseline benchmarks/purple-team-7d1de9a.json --breakdown --strict --format text
anaconda-experiment purple-team --suite chains --scenario chain-source --format text
anaconda-experiment purple-team --suite chains --scenario chain-write --format text
```

Os seis pares exercitam atribuições locais, nomes de módulo, reuso do nome da origem, ordem de captura, escrita por outro nome e reexportação por pacote. A linha da atribuição conta uma vez no limite de 16 linhas mesmo quando há vários destinos. A regra exige nomes simples à esquerda e uma referência direta à direita. O desempacotamento e os destinos mistos, como uma combinação de nome e atributo, ficam fora dessa regra.

Na [referência de 7d1de9a](../benchmarks/purple-team-7d1de9a.json), faltavam cinco chamadas e uma ligação indevida aparecia nas três buscas e em cada prévia. Os seis positivos e os seis negativos passaram após a correção. As chamadas recuperadas acrescentaram 419 tokens e a exclusão da relação incorreta retirou 74. Os 12 prompts passaram de 7.276 para 7.621 tokens por orçamento com `cl100k_base`.

## Nomes importados e reutilizados

Uma função pode importar um módulo como `fee`, fazer `fee = fee.total` e chamar `fee()`. Para saber qual arquivo consultar, é preciso localizar o import em vigor ao ler `fee.total`. Se houver um segundo import, os usos posteriores seguem o novo valor. Uma cópia feita antes continua ligada ao que foi guardado.

```sh
anaconda-experiment purple-team --suite imports --baseline benchmarks/purple-team-65c2652.json --breakdown --strict --format text
anaconda-experiment purple-team --suite imports --scenario import-between --format text
anaconda-experiment purple-team --suite imports --scenario import-conditional --format text
```

Os oito pares cobrem troca do nome, exclusão de uma cópia, escrita antes e depois da troca, reimportação e alterações condicionais. Uma possível escrita dentro de um `if` ou laço afeta o módulo acessível ao entrar no bloco. Chamadas e capturas anteriores ao bloco mantêm a ligação que tinham. A busca continua conservadora dentro de um laço, pois uma chamada pode ocorrer depois de uma escrita da iteração anterior. Imports locais conflitantes ou sem origem comprovada podem ficar sem resolução.

Na [referência de 65c2652](../benchmarks/purple-team-65c2652.json), as três buscas e as prévias em cada orçamento apresentavam seis omissões e duas relações incorretas. Com a correção os oito positivos e oito negativos passaram. Os 16 prompts passaram de 9.788 para 10.118 tokens por orçamento com `cl100k_base`, incluindo as linhas recuperadas.

## Imports locais de origens diferentes

Em `--suite reimports`, o mesmo nome local troca de origem ao longo
de uma função. Por exemplo, a primeira chamada abaixo vai para
`calc.total`. A segunda vai para `other.total`.

```python
def checkout():
    from .calc import total as fee
    amount = fee()
    from .other import total as fee
    return amount, fee()
```

O conjunto também cobre a cópia de uma função antes da troca e a
substituição de um atributo por outro nome para o módulo. Uma troca de
nome preserva a mudança no módulo original. Imports condicionais e
conflitos na raiz de um pacote podem impedir uma conclusão.

```sh
anaconda-experiment purple-team --repeat benchmarks/purple-team-448ae0f.json --baseline benchmarks/purple-team-448ae0f.json --strict --format text
anaconda-experiment purple-team --suite reimports --scenario switch-write --format text
```

A [referência de 448ae0f](../benchmarks/purple-team-448ae0f.json) perdeu
seis chamadas e aceitou duas ligações indevidas em cada busca e orçamento.
Com a correção, os oito controles positivos e oito negativos passaram.
As 16 prévias de cada orçamento passaram de 9.788 para 10.099 tokens
com `cl100k_base`. Para medir a referência, use o catálogo que introduziu
`reimports` com o restante do código em `448ae0f` e execute
`anaconda-experiment purple-team --suite reimports --breakdown`.

## Mudanças condicionais de nomes

A suíte `branches` verifica chamadas feitas antes de uma condição e depois
de um novo vínculo explícito. Também confere alterações feitas por outro
nome que pode representar o mesmo módulo.

```python
def checkout(flag):
    from . import calc, other
    unit = calc
    if flag:
        unit = other
    unit.total = other.total
    return calc.total()
```

Com `flag` falso, a atribuição substitui `calc.total`. A busca deixa a
chamada sem destino confirmado porque o resultado depende do caminho.
Uma cópia de `unit` também pode alterar o mesmo módulo. Uma variável de
iteração com o mesmo nome tem escopo próprio.

```sh
anaconda-experiment purple-team --repeat benchmarks/purple-team-e1d8a5e.json --baseline benchmarks/purple-team-e1d8a5e.json --format text --strict
anaconda-experiment purple-team --suite branches --scenario branch-copy --format text
```

A [referência de e1d8a5e](../benchmarks/purple-team-e1d8a5e.json) usa o
catálogo que introduziu `branches` com o restante do código em `e1d8a5e`.
Cada busca e orçamento recuperou quatro chamadas e eliminou quatro falsos
positivos. As 16 prévias passaram de 10.080 para 10.110 tokens por orçamento
com `cl100k_base`.

## Retornos após vários textos

Se o valor de uma chamada volta ao usuário depois de dois textos de apresentação e várias linhas de comentário, a busca pode identificar a função certa e ainda omitir o `return`. O conjunto `returns` verifica separadamente a chamada, o retorno e os textos que devem ficar dentro ou fora da prévia.

```sh
anaconda-experiment purple-team --repeat benchmarks/purple-team-17e5348.json --baseline benchmarks/purple-team-17e5348.json --strict --format text
anaconda-experiment purple-team --suite returns --scenario return-used --format html > result.html
anaconda-experiment purple-team --suite returns --scenario return-near --budget-bytes 2060 --budget-bytes 2400 --format compact
```

A janela padrão considera até cinco instruções depois da chamada para recuperar um retorno direto. Pode atravessar até quatro atribuições de uma linha com constantes de texto ou bytes, sem contar comentários isolados e linhas vazias. A análise para se encontrar outra operação ou se o nome do resultado tiver sido sobrescrito. Um texto pedido na pergunta ou usado pelo código ainda pode ser incluído. Em um orçamento menor, a chamada e as linhas que explicam sua origem têm prioridade sobre um retorno simples.

Na [referência de 17e5348](../benchmarks/purple-team-17e5348.json), todos os pares já tinham a ligação correta. Cinco dos seis positivos não mostravam o retorno. Com a correção os seis pares passaram e os 12 prompts passaram de 7.579 para 7.616 tokens de `cl100k_base` por orçamento. A métrica `incomplete_evidence` identifica uma linha necessária ausente mesmo com precisão e recall de 100%.

## Funções movidas para outro módulo

Um módulo público pode continuar importando uma função que passou para outro arquivo. Por exemplo, no Anaconda, `planning.py` usa `physical_lines` por meio de `slicing.py`, que importa a implementação de `python_bindings.py`. O conjunto `facades` verifica se a busca chega à definição e se a prévia mostra a origem da chamada.

```sh
anaconda-experiment purple-team --suite facades --scenario facade-split --format text
anaconda-experiment purple-team --suite facades --scenario facade-load --format html > load.html
anaconda-experiment purple-team --repeat benchmarks/purple-team-7de3e7f.json --baseline benchmarks/purple-team-7de3e7f.json --strict
```

Os sete pares verificam imports com vários nomes, renomeação, cópias, substituições, mudanças de atributo, imports locais e a primeira carga do módulo. Se o chamador altera a implementação, a ordem importa. Uma função que o módulo já capturou continua disponível. O par `facade-load` exige a linha da carga anterior que comprova essa ordem.

A análise segue um único intermediário explícito e compartilha o limite de 16 linhas de atribuições com o chamador. Imports ambíguos, nomes instáveis e cadeias de dois intermediários continuam sem resolução. O harness lê apenas os arquivos autorizados e nunca importa o código do exemplo.

Na [referência de 7de3e7f](../benchmarks/purple-team-7de3e7f.json), os sete chamadores positivos estavam ausentes. Após a correção, as três buscas e as prévias nos três orçamentos padrão identificaram os sete positivos e excluíram os sete negativos. Com as linhas recuperadas, os 14 prompts passaram de 8.316 para 8.950 tokens de `cl100k_base` por orçamento.

## Nomes publicados pelo pacote

Em `--suite exports`, os dois controles mantêm o mesmo chamador. Só muda o conteúdo de `shop/__init__.py`. Os quatro pares verificam a origem da função publicada, a ordem entre cópia e substituição, a cópia de um módulo e a troca posterior do nome publicado. A prévia precisa mostrar tanto o import quanto as atribuições que explicam a chamada. O limite de 16 linhas de atribuição é compartilhado entre pacote e chamador.

```bash
anaconda-experiment purple-team --suite exports --strict --baseline benchmarks/purple-team-84dbee7.json
anaconda-experiment purple-team --suite exports --scenario export-namespace --format text
```

Na [referência de 84dbee7](../benchmarks/purple-team-84dbee7.json), as três buscas e as prévias omitiram os quatro casos positivos. A correção recuperou os quatro e manteve os quatro negativos de fora. Nos oito prompts, a contagem local por `cl100k_base` passou de 4.752 para 5.134 tokens em cada orçamento padrão.

## Nomes temporários

Um pacote pode publicar uma função e apagar o nome que usou para importá-la. O valor publicado continua disponível. Se um nome temporário foi usado para substituir uma função no módulo, apagar o nome também preserva essa alteração.

```python
from .calc import total as temporary

price = temporary
del temporary
```

A suíte `lifetime` verifica os dois efeitos e também cobre uma importação posterior no chamador. A análise segue a ordem das instruções diretas no nível do módulo. Para uma cópia condicional, o harness pode descartar uma relação incerta. O suporte não abrange todos os efeitos possíveis de código dinâmico.

```sh
anaconda-experiment purple-team --suite lifetime --baseline benchmarks/purple-team-2e0db54.json --breakdown --strict --format text
anaconda-experiment purple-team --suite lifetime --scenario later-client-import
```

A [referência de 2e0db54](../benchmarks/purple-team-2e0db54.json) registra quatro omissões e duas inclusões indevidas nos seis pares. Após a correção as três buscas e as prévias acertaram os seis positivos e os seis negativos nos orçamentos padrão. Com `cl100k_base`, as quatro recuperações acrescentaram 356 tokens e a retirada dos dois falsos positivos economizou 186. Os 12 prompts passaram de 7.500 para 7.670 tokens em cada orçamento.

## Nomes locais que mudam de valor

A suíte `locals` acompanha seis pares dentro de funções. Nos exemplos abaixo, a chamada usa o valor de `fee` no lado direito da atribuição. O resultado só substitui a função depois da chamada.

```python
from . import calc

def checkout():
    fee = calc
    fee = fee.total
    fee = fee()
    return fee
```

| ID | O que muda entre os controles |
| --- | --- |
| `saved-local` | Origem da função guardada antes de apagar o nome temporário |
| `last-local` | Ordem de duas atribuições à mesma variável |
| `rename-local` | Módulo de onde vem a função atribuída ao próprio nome do módulo |
| `result-local` | Função chamada antes de o resultado ocupar sua variável |
| `released-write` | Atributo modificado por uma referência depois descartada |
| `redirected-write` | Módulo que recebeu a escrita depois de uma troca de referência |

```sh
anaconda-experiment purple-team --suite locals --baseline benchmarks/purple-team-6cd5721.json --strict --breakdown --format text
anaconda-experiment purple-team --suite locals --scenario last-local --format text
```

A [referência de 6cd5721](../benchmarks/purple-team-6cd5721.json) registra quatro omissões e duas inclusões indevidas nas três buscas e em cada orçamento padrão. Após a correção, os seis positivos e os seis negativos ficaram corretos. Na contagem com `cl100k_base`, incluir a evidência dos quatro positivos acrescentou 327 tokens. Remover as duas chamadas indevidas economizou 140. Os doze prompts passaram de 7.408 para 7.595 tokens por orçamento.

A análise segue atribuições diretas em ordem. Uma escrita condicional, um alvo de iteração ou outra origem ambígua pode impedir que a análise confirme uma relação. Cada nova atribuição que integra a prova continua sujeita ao limite de 16 linhas.

## Linhas necessárias e dispensáveis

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

## Comentários e linhas em branco

Na [referência de cec3587](../benchmarks/purple-team-cec3587.json), as cinco chamadas corretas foram selecionadas e as cinco incorretas ficaram de fora. Mesmo assim, faltou o retorno em três casos e dois incluíram rótulos dispensáveis. O caso `spaced-label` apresentou os dois problemas.

```sh
anaconda-experiment purple-team --suite spacing --baseline benchmarks/purple-team-cec3587.json --breakdown --strict --format text
anaconda-experiment purple-team --suite spacing --scenario comment-gap --format text
anaconda-experiment purple-team --suite spacing --scenario inline-label --format text
```

Em `comment-gap`, a chamada está na linha 3 e o retorno na 12. A prévia pode aproveitar uma linha livre da janela para incluir o retorno. Se o orçamento só comportar a chamada e os imports que a justificam, o retorno fica de fora. O relatório indica a linha ausente. Em `inline-label`, o comentário na mesma linha da atribuição fica junto do texto.

Após a correção, os dez prompts passaram de 19.941 para 19.692 bytes e de 6.525 para 6.404 tokens com `cl100k_base`, em cada um dos três orçamentos padrão. As três linhas de retorno voltaram e os dois rótulos dispensáveis saíram. Para reproduzir a comparação de bytes em um checkout de `cec3587`, use o arquivo `anaconda_harness/purple_scenarios.py` que introduziu `spacing` e execute o primeiro comando sem `--baseline`, sem o caminho da referência e sem `--strict`.

### Investigar o limite da chamada

```sh
anaconda-experiment purple-team --suite spacing --scenario comment-weight --budget-bytes 2050 --budget-bytes 2400 --format text --strict
```

O código de saída esperado é 3. Com 2.050 bytes, a prévia inclui o import, a assinatura e a chamada. A linha de retorno não cabe e o relatório lista uma evidência incompleta. Com 2.400 bytes, o retorno entra. A referência `b4553a3` omitia o chamador inteiro no primeiro orçamento. A distinção importa ao medir a economia de tokens. Recuperar uma chamada aumenta o custo da prévia menor.

Quando há vários chamadores, a seleção tenta incluir cada chamada com o resultado antes de aproveitar o espaço restante para chamadas sem o retorno. Uma segunda chamada na linha do retorno, um comentário nessa linha ou uma reatribuição impedem esse encurtamento.

## Limites de custo por orçamento

Use `--suite all` para reunir os conjuntos disponíveis. `--suite all --list --format text` mostra os pares sem criar repositórios. Para comparar revisões, guarde o primeiro relatório e rode o segundo comando na revisão candidata.

```bash
anaconda-experiment purple-team --suite all --count-tokens > reference.json
anaconda-experiment purple-team --suite all --baseline reference.json --max-token-growth 0 --max-byte-growth 0 --strict --format text
```

Cada limite vale para o aumento da soma dos prompts positivos e negativos em **um mesmo orçamento**. Um aumento de 300 tokens com 2.400 bytes exige um limite de pelo menos 300, mesmo se houver economia com 5.400 bytes. Dentro de um mesmo orçamento os valores se compensam. Para identificar onde o custo mudou, use o [detalhamento por par](#custo-de-cada-par).

- `--max-byte-growth N` usa bytes UTF-8. Para trabalhar só com bytes, gere a referência sem `--count-tokens`.
- `--max-token-growth N` ativa a contagem local e exige a referência com o mesmo vocabulário. Sem o vocabulário local, a estimativa `bytes/4` continua disponível para `--count-tokens` e não serve para impor o limite de tokens.
- Os limites são opcionais, inteiros e não negativos. A igualdade passa. Quando um limite é excedido, o relatório indica `failed` e `--strict` retorna 3. Uma referência inválida ou incompatível retorna 1 sem pontuação. Uma nova referência para `all` é necessária quando o catálogo muda.
- O JSON acrescenta `comparison.limits` e `comparison.exceeded` somente com limites ativos. `replay` lista falhas de seleção por cenário. Uma falha só no custo agregado aparece em `exceeded` e pode ser reproduzida com os mesmos argumentos e a mesma referência.

## Custo de cada par

Um cenário pode consumir mais tokens mesmo quando o total do orçamento diminui. Use `--breakdown` para guardar a soma do controle positivo e do negativo por cenário em cada orçamento. O comando aproveita as prévias já medidas. Para ver as diferenças em uma referência real de [cinco recibos](../benchmarks/purple-team-498584c-pairs.json), rode na raiz do checkout.

```sh
anaconda-experiment purple-team --suite labels --baseline benchmarks/purple-team-498584c-pairs.json --breakdown --format text
```

Em 3.050 e 5.400 bytes, o título solicitado voltou à prévia e elevou o custo de um par. O texto dispensável de outros dois pares saiu. A tabela mostra a diferença observada em cada um desses orçamentos. A coluna de tokens vem da repetição local com `cl100k_base`.

| Cenário | Bytes UTF-8 | Tokens |
| --- | ---: | ---: |
| `requested-label` | +156 | +25 |
| `mixed-labels` | −258 | −117 |
| `unused-labels` | −354 | −137 |
| **Total dos cinco pares** | **−456** | **−229** |

O resumo de texto mostra todos os pares na primeira medição. Na comparação, mostra só os que mudaram, com os que excederam algum limite primeiro. No JSON, `pair_costs` e `comparison.pair_cost_delta` preservam todos os pares. Um custo maior pode ser justificável quando o par recupera informação. Verifique também as linhas do cenário com `--suite labels --scenario requested-label`.

Para controlar o custo na sua própria revisão, guarde uma referência com o detalhamento. Com o vocabulário de tokens disponível localmente, os comandos abaixo permitem até 25 tokens de aumento por par e exigem que o total de cada orçamento fique estável ou diminua.

```sh
anaconda-experiment purple-team --suite all --breakdown --count-tokens > pairs.json
anaconda-experiment purple-team --suite all --baseline pairs.json --max-pair-token-growth 25 --max-token-growth 0 --strict --format text
```

- `--max-pair-byte-growth N` e `--max-pair-token-growth N` ativam o detalhamento na comparação. A referência também precisa de `--breakdown`. Os limites agregados continuam disponíveis de forma independente.
- O limite inclui a igualdade. Um excesso aparece em `comparison.pairs_exceeded` por orçamento, cenário e métrica. Com `--strict`, a saída é 3 mesmo quando o total agregado atende ao limite. Para reproduzir um excesso, use as mesmas opções e a mesma referência.
- Para trabalhar sem vocabulário, omita `--count-tokens` e use limites em bytes. A estimativa por bytes não permite impor limites em tokens.
- Referências antigas continuam válidas para comparações agregadas. Uma comparação detalhada exige que os pares, métricas e somas sejam coerentes com os totais de cada orçamento.
