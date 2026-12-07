# Avaliação experimental do ANACONDA 1.3

O ponto de partida é o commit `2c0007a696e96576d6a0531c7712a424770b2e2f` da versão 1.2. A pergunta é se o contexto preparado pelo harness melhora a revisão de um contrato ou reduz o consumo medido no mesmo modelo. A execução desta versão produziu medições locais e um diagnóstico real de autenticação. A comparação final com modelos teve zero respostas. [Baseline](https://github.com/JoaoMarcos44/anaconda/commit/2c0007a696e96576d6a0531c7712a424770b2e2f)

## Modelos e acesso observado em 7 de dezembro de 2026

O inventário cruza os IDs da página pública **All models**, o catálogo distribuído na CLI oficial e, quando fornecida, a lista da conta via `GET /v1/models`. O snapshot público contém a URL, a data e o SHA-256 da página. Cada linha registra suas fontes. Um alias e uma versão datada conservam seus IDs. Um ID que aparece em vários catálogos recebe uma linha. A seleção normal do Codex tem precedência quando o modelo aparece nos dois transportes. [Catálogo público](https://developers.openai.com/api/docs/models/all/) · [Lista da conta API](https://platform.openai.com/docs/api-reference/models/list)

| Situação no inventário congelado | IDs | Verificação feita |
| --- | ---: | --- |
| Selecionáveis pela CLI Codex | 11 | A prévia offline do ANACONDA selecionou `calculo.py`, o commit e o modelo corretos em 11/11. Cada destino recebeu uma identidade de seleção distinta. |
| Candidatos de texto com acesso à API por verificar | 20 | A conta da API não foi consultada. Este ambiente estava sem `OPENAI_API_KEY`. |
| Outra tarefa, modalidade ou requisito de ferramenta | 31 | Modelos de voz, imagem, vetores e outras tarefas exigem protocolos e métricas próprios. |
| Entradas reservadas da CLI | 3 | Inclui as entradas de programa especial e revisão automática. |
| Modelos de programa específico fora do seletor | 2 | Registrados com o requisito de acesso correspondente. |
| Pesos abertos com outro ambiente de execução | 2 | O protocolo desta versão usa Codex ou Responses. |
| Encerrados segundo a documentação | 40 | O estado de encerramento consta da ficha pública. |
| **Total** | **109** | 108 IDs da documentação e uma entrada adicional do Codex. |

O teste real preliminar usou o ANACONDA 1.2.0, a CLI Codex `0.172.0-alpha.2` e o programa convencional. A única fonte foi uma função sintética de duas linhas. Para a entrada 7, a resposta esperada era 22. A CLI informou login local com ChatGPT. O provedor recusou a autenticação na tentativa com `gpt-6.2-sol`. A execução parou antes de obter texto ou contadores de uso. Os demais modelos ficaram sem chamada. Esse teste preliminar é separado dos dez casos finais. O arquivo de resultados lista o estado individual dos 109 IDs. [Resultados por modelo](../benchmarks/resultados-1.3/modelos.json)

## Protocolo pareado

Os seis contratos do corpus 1.2 compõem o desenvolvimento. O conjunto de avaliação contém dez funções diferentes, cinco que violam o contrato e cinco controles. Os dois conjuntos contêm fontes Python sintéticas. Em cada caso o experimento cria fontes auxiliares iguais para os dois grupos e um commit Git determinístico. Nenhuma função da fixture é importada ou executada. Os modelos recebem o nome da função, o contrato e linhas numeradas. O gabarito fica fora do commit e do prompt. O corpus é público e pode já ser conhecido por um modelo. [Entradas de avaliação](../anaconda_harness/experiment-evaluation.json) · [Gabarito para conferência](../anaconda_harness/experiment-oracle.json)

| Condição | Seleção de arquivos | Linhas da função |
| --- | --- | --- |
| `conventional` | Arquivos inteiros em ordem alfabética até o orçamento | Todas |
| `anaconda` | Planejamento de cobertura do motor 1.2 | Fatia regressiva do último `return` da função nomeada |
| `without_slice`, opcional | Mesmo planejamento de cobertura | Todas |
| `without_planning`, opcional | Mesma seleção alfabética | Mesma fatia regressiva |

As condições de um par compartilham a fonte, o contrato, o modelo solicitado, o transporte, o esquema de saída e o orçamento de bytes de fonte. A linha de base convencional usa a CLI oficial ou a API em modo textual com ferramentas desativadas. O resultado mede uma revisão de contrato sob essas condições. Dentro de um arquivo fatiado a numeração original é preservada. O critério do último retorno é fixo antes de consultar os rótulos e pode omitir um retorno antecipado. O custo mínimo por arquivo é um byte. Com orçamento de 320 bytes, a instrução e a serialização JSON aumentam o tamanho do prompt transmitido.

A ordem dos pares é embaralhada com semente registrada. A posição das condições gira entre casos, modelos e repetições. Cada chamada Codex abre uma sessão efêmera e cada requisição Responses é independente no cliente. O provedor pode reaproveitar cache entre chamadas. As dez funções e três repetições produzem 60 chamadas por modelo com duas condições, 120 para Astra e Sol e 660 para os onze modelos selecionáveis. `--context-ablations` acrescenta duas condições e dobra esses números. Três repetições da mesma função compartilham o mesmo caso experimental.

```shell
anaconda-experiment catalog
anaconda-experiment plan --split evaluation --repetitions 3
anaconda-experiment plan --split evaluation --model gpt-6.2-astra --model gpt-6.2-sol --context-ablations
anaconda-experiment offline
```

Após autenticar a conta da API, `anaconda-experiment api-catalog > conta.json` obtém os metadados da conta. Use `--api-catalog conta.json` em `catalog`, `plan` ou `run` para incorporá-los. Use `--codex-catalog arquivo.json` para reproduzir uma lista previamente exportada por `codex debug models`. O catálogo embutido da CLI pode ser consultado offline. IDs disponíveis apenas pela API de texto usam o endpoint oficial Responses com ferramentas desativadas e `store=false`. Compatibilidade com saída estruturada depende do modelo. A comparação ocorre dentro do mesmo transporte.

O comando abaixo ilustra uma execução real de desenvolvimento com limite de duas chamadas. O arquivo de saída precisa ser novo. O diário JSONL guarda um registro antes e outro depois de cada chamada, com confirmação de gravação em disco. Uma interrupção pode deixar uma tentativa aberta. Recusa de autenticação, autorização ou limite de uso interrompe toda a execução. Uma incompatibilidade explícita de protocolo desativa o modelo no ensaio. O operador controla o reinício e o orçamento.

```shell
anaconda-experiment run --split development --model gpt-6.2-sol --repetitions 1 --max-calls 2 --output ensaio.jsonl
```

## Pontuação e recursos

Cada caso pergunta se **um contrato especificado** é violado. A resposta contém veredicto, explicação e citações. Os contadores TP, FP e FN consideram a previsão de violação. Uma abstenção em caso positivo conta como FN e também aparece no contador de abstenções. Uma decisão negativa correta conta como TN. A precisão é TP/(TP+FP), o recall é TP/(TP+FN) e F1 é 2TP/(2TP+FP+FN). Denominadores nulos produzem `null`.

A taxa de citações literais confere caminho, linha e texto integral visíveis na condição, com tolerância a espaços nas extremidades. A taxa de decisões corretas com evidência exige veredicto correto, todas as citações literais e ao menos uma linha de referência rotulada. A avaliação semântica da explicação continua dependendo de leitura humana. As métricas por grupo exigem todos os casos e repetições previstos. O contraste entre condições exige pares completos e compatibilidade dos IDs de modelo devolvidos pelo serviço, quando disponíveis. Incidentes de transporte, recusas e respostas fora do esquema ficam explícitos no diário.

Tokens vêm dos contadores devolvidos pelo provedor. Entradas em cache fazem parte dos tokens de entrada. Campos ausentes permanecem `null`. O diário conserva somas observadas, quantas chamadas informaram o campo e o total quando completo. Tempo de preparação e latência da resposta são medidos separadamente. As amostras locais incluem tempo, pico de alocações Python e pico residente cumulativo do processo do harness. A RAM do serviço remoto e do subprocesso Codex fica fora dessa medição.

## Resultados offline desta versão

Foram três observações por condição sobre os seis casos de desenvolvimento, com rotação da ordem. Com o orçamento de 320 bytes, os seis prompts somaram **6.076 bytes** com arquivos inteiros e **5.296 bytes** com fatiamento, uma redução de **12,84%**. As seis linhas de referência permaneceram visíveis. Os seis hashes de prompt da seleção ponderada coincidiram com os da alfabética quando ambas usaram fatias. Nessa amostra, o planejamento acrescentou custo de preparação sem alterar o texto enviado. [Amostras e configuração](../benchmarks/resultados-1.3/offline.json)

Na fixture de armazenamento, cada passe quente reutilizou uma AST e manteve os achados. As medianas observadas foram 5,56 ms no passe frio e 6,13 ms no quente. A leitura da evidência em memória levou 0,002 ms e a gravação com releitura no Hermes, 20,67 ms. A evidência e seu selo conferiram. Ler o relatório simples levou 5,90 ms e consultar o grafo, 12,05 ms. O grafo recuperou o único controle contraditório registrado. O pico residente observado nas amostras foi 21,7 MiB. Essas medições descrevem fixtures pequenas no Linux com Python 3.12.

O ensaio de captura manteve 32 arquivos, 48 KiB por arquivo e 96 KiB por lote. Dos 41 arquivos elegíveis no escopo de contagem, 32 entraram na primeira captura. Um arquivo omitido entrou ao selecionar explicitamente seu próprio escopo. No ensaio de volume, dois de três arquivos de 40 KiB couberam no lote. A política excluiu o caminho negado e o caminho externo. A leitura dirigida do controle sintético de privacidade reteve seu conteúdo.

O benchmark das quatro regras estáticas da 1.2 também foi repetido no pacote 1.3. Nos mesmos oito arquivos, houve quatro TP, um FP e um FN, com precisão, recall e F1 de 0,80. As cinco citações conferiram. O planejado para os modelos continua sem medições de precisão, F1 ou tokens. Ainda não há evidência para afirmar superioridade do ANACONDA sobre a revisão convencional com Astra ou com outro modelo. [Medição das regras estáticas](../benchmarks/resultados-1.3/regras.json)
