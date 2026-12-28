# Auto-RSI: guia do operador

O auto-RSI propõe patches para o próprio ANACONDA a partir de métricas agregadas e mede cada candidato com um avaliador congelado. Uma guarda decide se o candidato supera a base. Antes de aplicar um diff até mesmo no worktree descartável, a CLI o exibe e exige aprovação humana vinculada ao SHA-256. O patch aceito fica `VALIDADO` no ledger e não é aplicado ao repositório principal, commitado nem enviado. A aplicação final depende de uma segunda revisão humana.

Este guia descreve o comportamento da CLI. O módulo `anaconda_harness/rsi_commands.py` executa os comandos e `anaconda_harness/rsi_cli.py` interpreta argumentos e apresenta os resultados. O ciclo, a guarda e a verificação do diário ficam em `anaconda_harness/rsi.py`.

## Planejar sem enviar

Na raiz do ANACONDA, escolha um arquivo de produção do commit atual para estimar um ciclo de melhoria da seleção de contexto.

```shell
anaconda rsi ciclo --previa --repo . --scope anaconda_harness --alvo anaconda_harness/retrieval.py --provider codex
```

`--previa` ou `--preview` mostra o commit, o modelo solicitado, os arquivos selecionados, as dependências usadas apenas pelas assinaturas, a política de envio, a estimativa de tokens e o orçamento. A prévia exige `--repo` e `--scope`. Se você informar `--dev-set`, o programa também confere o selo e mostra o SHA-256 de `MANIFESTO.sha256`. A prévia não chama o provedor, não inicia a suíte ou o avaliador e não grava uma execução no diário, mesmo com `--authorized`.

A prévia e a execução são comandos independentes. Use o mesmo `--ledger-dir` na prévia, no ciclo e em `rsi status`. Se o perfil estiver criptografado, cada comando pede a senha no terminal, inclusive a prévia, que consulta a política de envio.

Para exigir a mesma versão do conjunto em outro comando, copie os 64 dígitos do SHA-256 do manifesto e use `--manifest-sha256 SHA256` com `--dev-set`. A conferência ocorre antes da seleção de fontes. Se o conjunto mudar, mesmo que tenha sido selado outra vez, o RSI interrompe o pedido.

A prévia mostra quantas reservas cabem nos limites de ciclos, tokens e custo. Por exemplo, com 250 tokens disponíveis e uma reserva de 125 tokens por ciclo, cabem dois ciclos mesmo que `--max-ciclos` seja 3. Uma reserva igual ao limite cabe no orçamento. O console mostra também valores menores que um centavo de dólar ou um segundo. A projeção não estima a duração. Uma resposta mais longa ou o vencimento do prazo pode encerrar a execução antes.

Use `--format json` com `--preview` para obter o plano em um único objeto. Os campos `targets`, `tests` e `neighbors` mostram os caminhos selecionados. `allow_send` informa a política do repositório. `reservation` descreve um ciclo e `projection` traz os totais estimados e os limites que impediriam a próxima reserva. Se a primeira reserva já ultrapassar um teto, o comando de execução para antes da confirmação, da avaliação da base e da abertura do diário.

Para usar um modelo do login do ChatGPT, consulte `anaconda modelos` e acrescente `--provider codex --model ID`, substituindo `ID` pelo nome escolhido. A estimativa usa um pedido curto. As métricas da base e os motivos das rejeições anteriores podem aumentar a entrada no ciclo real. No PowerShell, `--alvo .\anaconda_harness\retrieval.py` também é aceito.

Para planejar com o esforço `persistent` do GPT‑6.3 Astra, use

```shell
anaconda rsi ciclo --previa --repo . --scope anaconda_harness --alvo anaconda_harness/retrieval.py --provider codex --model gpt-6.3-astra --effort persistent
```

Na execução real, o ANACONDA confere o nível no catálogo do Codex antes de enviar cada pedido. O prazo do ciclo é compartilhado entre as gerações. A seleção de `persistent` pode aumentar o consumo de tokens e a duração de uma resposta. Ela preserva o orçamento configurado e a revisão humana de cada proposta. A reserva é uma estimativa e uma resposta pode ultrapassá-la.

## Pré-requisitos do ciclo real

- Um repositório Git com o ANACONDA em `HEAD`. O ciclo parte do commit atual e mede a base num worktree descartável.
- Um conjunto de desenvolvimento em uma pasta separada. A pasta de `--dev-set` não pode estar dentro do repositório nem conter o repositório.
- O conjunto precisa estar selado com um arquivo `MANIFESTO.sha256` na raiz da pasta. Cada arquivo, exceto o próprio manifesto, ocupa uma única linha no formato `<sha256>  <caminho relativo>`, com dois espaços. Um caminho repetido invalida o selo, mesmo que os valores sejam iguais. O formato não representa CR ou LF nos nomes, por isso a selagem recusa esses caminhos antes de gravar o manifesto. Qualquer arquivo novo, removido ou alterado quebra o selo e aborta o ciclo.
- Um provedor autenticado: `claude-code` (padrão) ou `codex`. O ciclo envia pedidos de patch ao provedor escolhido.

### Criar e validar casos A/B

Na raiz do projeto, escolha uma pasta nova fora do repositório. O diretório pai precisa existir. Para experimentar o formato sem perfil, sem provedor e sem executar o código dos casos, use

```shell
anaconda rsi exemplo --repo . --dev-set ../dev
anaconda rsi validar-casos --dev-set ../dev --format json
```

`exemplo` (`init`) cria um caso Python com dois arquivos. O comando exige `--repo`, recusa um destino já existente, mesmo vazio, e deixa o conjunto sem selo para você editar. Um único exemplo ajuda a entender o formato. Para avaliar uma mudança real, inclua casos representativos e reserve outros para conferir se o resultado se mantém em exemplos novos.

| Arquivo | Conteúdo |
| --- | --- |
| `casos.jsonl` | Um objeto JSON por caso, com `id`, `language`, `files`, `query` e `target`. O alvo contém `file` e `symbol`. |
| `casos/ID/` | Os arquivos UTF-8 listados em `files`, com caminhos relativos a essa pasta. Use a mesma grafia no alvo e no gabarito. |
| `gabarito.jsonl` | Um objeto para cada `id`, com o mapa `essenciais` de caminhos para números de linha. `relevantes` e `defeito` são opcionais. |

As linhas começam em 1. Uma quebra LF, CRLF ou CR separa duas linhas físicas. Cada caso precisa de pelo menos uma linha essencial. O avaliador A/B e a pré-validação conferem as coordenadas nos arquivos listados e contam referências repetidas uma única vez. Aceitam inteiros e sequências de dígitos decimais entre aspas, inclusive em conjuntos antigos. Recusam booleanos, números com parte decimal, referências fora do arquivo, chaves JSON duplicadas e IDs repetidos. Se uma linha essencial também aparece em `relevantes`, ela entra uma única vez na contagem de relevantes.

`validar-casos` (`check-cases`) confere o formato de um rascunho ou de um conjunto selado. Em caso de sucesso, o JSON traz `status` igual a `valid` e as contagens de casos, arquivos, linguagens e linhas. Se houver um erro, o comando retorna código 1 e identifica o primeiro problema em `reason`. Quando disponíveis, `source` e `line` apontam para um registro de metadados. Por exemplo, `invalid_line` em `gabarito.jsonl`, linha 3, pede que você confira as coordenadas do terceiro registro físico do gabarito. A saída omite nomes de arquivos de código, perguntas e respostas.

Use `verificar` para conferir se os arquivos ainda correspondem ao selo. Um conjunto pode ter todos os hashes corretos e faltar um gabarito. No ciclo padrão A/B, acrescente `--validar-casos` (`--check-cases`) à prévia e à execução para conferir o formato antes de abrir o perfil. A opção exige `--dev-set` e fixa o manifesto conferido até a preparação do pedido. Outros avaliadores podem usar um formato próprio, por isso a validação A/B é opcional no ciclo.

Durante a medição, `--validar-casos` também confere se cada ID de `casos.jsonl` aparece uma única vez no resultado, com a linguagem correta. A ordem pode mudar. Se a base divergir, a execução para antes da primeira proposta e o JSON indica `case_mismatch`. Se apenas o candidato divergir, o RSI rejeita esse patch por métricas inconsistentes. O relatório e o diário não mostram os IDs.

O RSI confere se o recall informado corresponde a uma contagem inteira de linhas do gabarito. Com três linhas essenciais, só são possíveis 0, 1/3, 2/3 e 1. As linhas essenciais também contam como relevantes. O total de linhas selecionadas, a precisão e o recall das linhas relevantes precisam concordar com as fontes e entre si.

Cada registro de metadados e o relatório do avaliador precisam ser objetos JSON com chaves únicas e números finitos. O limite é de 64 níveis de objetos e listas, incluindo a raiz. Aspas escapadas e colchetes dentro de textos não acrescentam níveis.

Quando o relatório informa o número de linhas, a precisão precisa corresponder a um número inteiro de acertos. O total de bytes das linhas deve incluir os separadores entre elas, mesmo quando todas estão vazias. Sem linhas selecionadas, o contexto ainda pode gastar bytes com cabeçalhos, mas os bytes das linhas e os acertos precisam ser zero.

O avaliador A/B padrão captura um único pedido local por caso, no momento em que a conversa o envia. Confere as instruções, a pergunta original sem histórico adicional e o tamanho real do texto em bytes UTF-8. Se o tamanho informado divergir ou ultrapassar o orçamento, a medição desse braço falha.

As fontes enviadas precisam coincidir com a seleção declarada. Cada recorte deve manter o texto original das linhas, a numeração em ordem crescente e o marcador `…` entre dois trechos descontínuos. Um arquivo integral em JSON deve conter todo o texto. Linhas repetidas, omitidas ou alteradas invalidam a medição e contam como falha. Uma linha citada apenas na pergunta não dá crédito de cobertura.

O avaliador também reconstrói a sequência inteira de fontes. Texto solto antes, entre ou depois dos recortes invalida a medição, mesmo que seja uma linha verdadeira do arquivo. A legenda, os avisos declarados, as ressalvas dos candidatos Java e o rótulo de dependências omitidas podem acompanhar os trechos nas posições previstas. Esses avisos consomem bytes do pedido e não contam como linhas de código.

Se o avaliador informar o recall das linhas relevantes e omitir o total selecionado, o RSI verifica se existe uma seleção possível. Por exemplo, com dois acertos relevantes, uma precisão de 2/3 exige três linhas selecionadas. Uma precisão de 75% exigiria 8/3 de linha. O RSI rejeita a segunda medição com `inconsistent_metrics`, mesmo sem `--mostrar-casos`.

Em relatórios antigos que omitem também o recall das linhas relevantes, `--validar-casos` verifica se alguma seleção possível explica a precisão. Se o caso tem uma única linha relevante e ela é essencial, errar essa linha obriga a precisão a ser zero.

Mesmo sem o número de linhas, o total de bytes precisa comportar a seleção. Três linhas, por exemplo, exigem pelo menos dois bytes para as quebras entre elas. Se o relatório informa `bytes_linhas`, esse limite vale para o conteúdo. Caso contrário, o RSI usa `bytes` como limite superior. Um texto vazio pode representar uma linha vazia ou nenhuma linha.

### Selar e verificar o conjunto

Prepare os arquivos em uma pasta separada. Na raiz do repositório, substitua `../dev` pela pasta do conjunto e execute os comandos no terminal.

```shell
anaconda rsi selar --dev-set ../dev --repo .
anaconda rsi verificar --dev-set ../dev --repo . --format json
anaconda rsi verificar --dev-set ../dev --mudancas
anaconda rsi ciclo --previa --repo . --scope anaconda_harness --dev-set ../dev --validar-casos --format json
```

`selar` (`seal`) cria `MANIFESTO.sha256` e confere o resultado. Por padrão, o comando preserva um manifesto válido existente. Se você alterar os arquivos de propósito, revise as mudanças antes de executar `anaconda rsi selar --dev-set ../dev --repo . --substituir` (`--replace`). Guarde o novo hash e refaça a prévia. `verificar` (`verify`) apenas confere o conjunto. Ambos funcionam sem perfil ou provedor e aceitam `--repo` para rejeitar pastas que se sobrepõem ao repositório.

Com `--format json`, os dois comandos retornam `manifest_sha256` e o estado `sealed` ou `verified`. Um conjunto inválido resulta em código 1. O diário registra esse SHA-256 no campo `manifesto_sha256` da entrada `base`. Compare resultados apenas quando o conjunto for o mesmo.

Ao criar ou substituir um manifesto, a CLI ordena os caminhos relativos por código Unicode, usa `/` entre pastas e grava UTF-8 com quebras de linha LF. Arquivos com os mesmos nomes e bytes agora geram o mesmo selo em Windows, Linux e macOS. As quebras de linha das fontes continuam contando no hash. Um selo válido anterior conserva seus bytes e seu hash até uma substituição explícita. A função Python `seal_dataset` mantém o formato nativo anterior.

Antes de substituir o manifesto, use `verificar --mudancas` (`verify --changes`). A consulta conta os arquivos atuais, inalterados, adicionados, removidos e modificados. Não grava o selo nem exibe caminhos. Uma renomeação conta como remoção e adição. Se houver mudanças, o retorno é 1 e o JSON traz `status` igual a `changed`. O campo `manifest_sha256` ainda identifica o manifesto anterior. Se o manifesto estiver ilegível ou malformado, o resultado é `invalid`, sem contagens.

Use arquivos e pastas regulares no conjunto, inclusive na raiz. A CLI recusa pastas vazias, links simbólicos e junções. O manifesto deve ser um arquivo independente, sem outros vínculos físicos. A API Python `seal_dataset` (também `selar_conjunto`) continua aceitando a inicialização de uma pasta vazia. Esvaziar um conjunto que já continha arquivos e tentar selá-lo novamente produz um erro e preserva o manifesto existente.

Ao selar o conjunto, a função escreve e sincroniza uma cópia temporária na mesma pasta. Antes de substituir o arquivo anterior, confere os dados novamente e verifica se outra gravação alterou o manifesto. Se houver uma mudança ou erro de leitura, revise a pasta e execute o comando outra vez.

O RSI reserva a publicação com a pasta temporária `.manifest-publication-lock` na raiz do conjunto. Se houver outra selagem em andamento, aguarde a conclusão e confira o manifesto antes de tentar novamente. Uma interrupção abrupta pode deixar a reserva na pasta. Nesse caso, confirme que não há selagem ativa e que a reserva está vazia antes de removê-la. Evite editar o conjunto durante a publicação, pois programas externos podem ignorar a reserva.

Na primeira selagem pelo terminal, o Windows usa renomeação exclusiva. Em Linux e macOS, o volume precisa permitir vínculos físicos para publicar o novo arquivo sem sobrescrever um manifesto criado por outro processo.

A CLI guarda o SHA-256 da estimativa até medir a base, inclusive enquanto espera sua confirmação ou o acesso ao perfil. Na API Python, passe o valor devolvido por `verify_seal(pasta)` em `execute_cycle(..., expected_manifest=valor)` para exigir a mesma versão. Se os arquivos divergirem do selo ou o manifesto mudar durante a execução, a verificação seguinte levanta `IntegrityViolation` (alias `IntegridadeViolada`). O ciclo para e o diário registra `abortado`, com o consumo já informado. Uma nova execução mede a base de novo.

Para repetir uma prévia, passe o valor de `commit` como `--commit-esperado` (`--expected-commit`) e o de `manifest_sha256` como `--manifest-sha256`. As opções funcionam em `base`, `ciclo` e `avaliar-diff`. Use o identificador Git completo, com 40 ou 64 dígitos hexadecimais. Se a revisão divergir, a operação para antes da confirmação. O comando mantém o checkout atual.

### Fixar o limite de cada prompt A/B

Use `--orcamento-bytes N` ou `--budget-bytes N` em `base`, `avaliar-diff` e `ciclo` para medir o contexto com um limite específico. Informe um inteiro de 1 a 2147483647, com até dez dígitos. O limite inclui o texto da pergunta e as instruções do prompt, em UTF-8. Se for pequeno demais, a conversa pode ficar sem espaço para as fontes. O orçamento de tokens e custo do provedor continua separado.

```shell
anaconda rsi base --repo . --dev-set ../dev --orcamento-bytes 5400 --mostrar-casos 5 --format json
```

Com a opção ativa, as prévias, o resultado da base e o relatório do diff local informam `budget_bytes`. O RSI exige que a base e o candidato confirmem o mesmo valor inteiro em `orcamento_bytes`. O contexto de cada caso precisa caber no orçamento, inclusive nas medições antigas sem o tamanho do prompt. Quando o braço `anaconda` informa `bytes_prompt`, o tamanho precisa ser inteiro, incluir todos os bytes do contexto e respeitar o limite. Uma divergência no limite ou no tamanho impede a comparação e produz `budget_mismatch`.

Sem a opção, o avaliador recebe os argumentos habituais e usa seu próprio limite. O avaliador A/B deste repositório usa 32.000 bytes por padrão.

### Exigir medições repetíveis

Use `--medicoes N` ou `--measurements N` em `base`, `avaliar-diff` ou `ciclo`. N é o total de medições por revisão, de 1 a 5. O padrão é 1. Na API Python, use `execute_cycle(..., measurements=N)`.

```shell
anaconda rsi base --repo . --dev-set ../dev --validar-casos --medicoes 3 --prazo 600 --format json
```

Com três medições, o RSI mede a base três vezes e cada candidato que passa nos testes outras três vezes. Cada medição usa uma cópia limpa do mesmo commit. Para o candidato, o RSI reaplica o mesmo diff. A proposta, a confirmação e a suíte continuam ocorrendo uma vez por tentativa. As repetições são locais, compartilham o prazo global e mantêm o limite de bytes por pedido.

O RSI confere o orçamento, as referências, os agregados e as métricas de cada caso por ID, inclusive os indicadores opcionais presentes. A ordem dos casos pode mudar. Para o braço ANACONDA, o RSI compara a ocorrência de erros e ignora o texto do diagnóstico. Métricas iguais, por si só, não comprovam que o texto enviado foi idêntico.

Se a base variar, a execução para antes de pedir uma proposta. Se o candidato variar, o RSI rejeita o patch com `unstable_measurement` e encerra com `medicao_instavel`, sem pedir outra proposta. Com mais de uma medição, as prévias, os resultados locais e o histórico da execução informam a quantidade solicitada em `measurements`. O diário guarda essa quantidade e os motivos de parada. A comparação das repetições não grava IDs, impressões de contexto ou resultados individuais no diário.

Quando uma repetição diverge, `rsi base` e `rsi avaliar-diff` mostram a primeira medição afetada. No JSON, `instability.observation` indica o número da medição (2 a 5, com contagem separada para a base e o candidato). O campo `instability.cause` indica o que ocorreu. Os códigos `result_changed` e `reference_changed` distinguem uma mudança nas métricas do ANACONDA de uma mudança nas referências. `invalid_result` indica métricas inconsistentes e `evaluation_failed` indica que a avaliação falhou. Para o candidato, `apply_failed` indica falha nas verificações de aplicação do patch e `outside_worktree` indica que o avaliador não conseguiu carregar a cópia de trabalho confirmada. O relatório omite os dados parciais da etapa que falhou e as mensagens internas do avaliador.

## Medir a base sem provedor

Para saber em quantos casos o contexto selecionado pelo commit atual inclui todas as linhas essenciais, use o conjunto já selado.

```shell
anaconda rsi base --repo . --dev-set ../dev --validar-casos --prazo 300 --format json
```

`base` (`baseline`) exibe o commit completo, o SHA-256 do manifesto, o prazo e as condições de isolamento. Confira esses dados antes de digitar `MEDIR`, um espaço e os 12 primeiros dígitos do commit, exatamente como aparecem no terminal. Uma recusa cancela a medição. Se o commit ou o selo mudar enquanto você responde, repita o comando e reveja os dados.

Essa operação executa o avaliador congelado e código do commit em uma cópia descartável. No Linux, requer Bubblewrap. No Windows e no macOS, o código ainda pode acessar a rede e arquivos locais. Use apenas um commit em que confie. A medição dispensa provedor, perfil e diário. Ela não executa a suíte de testes nem gera propostas.

O prazo começa depois da confirmação. O padrão é 1.800 segundos. Use `--prazo` (`--deadline`) com um valor positivo em segundos. O avaliador tem seu próprio teto de 1.800 segundos. Use `--manifest-sha256` para exigir um selo específico e `--validar-casos` (`--check-cases`) para conferir o formato A/B antes da confirmação.

Com `--format json`, os avisos e o pedido de confirmação vão para a saída de erro. Em caso de sucesso, a saída padrão contém um objeto com `status` igual a `measured`, `schema_version` igual a 1, `source` igual a `local_baseline`, `commit`, `manifest_sha256`, `evaluator_sha256`, `reference_sha256` e `metrics`. As métricas incluem casos completos, total de casos, recall essencial, precisão, bytes e falhas. Uma medição avulsa fica fora do histórico de `status`. Um ciclo posterior mede a própria base novamente.

Para exigir que todos os casos do ANACONDA sejam medidos sem erros, use `--exigir-zero-falhas` (`--require-zero-failures`). A opção valida os casos antes da confirmação e confere todos os resultados, mesmo quando `--mostrar-casos` limita a lista.

```shell
anaconda rsi base --repo . --dev-set ../dev --exigir-zero-falhas --mostrar-casos 5 --format json
```

Se houver erro de execução em algum caso, o comando devolve código 1 e o JSON mantém as métricas, com `status` igual a `failed` e `reason` igual a `case_failures`. Um caso com recall parcial ainda conta como medido. A opção considera apenas as falhas do ANACONDA no A/B. Sem a opção, uma medição concluída continua retornando código 0 e `status` igual a `measured`, mesmo que `metrics.falhas` seja maior que zero.

Para exigir também que o ANACONDA inclua **todas as linhas essenciais em todos os casos**, use `--exigir-todos-completos` (`--require-all-complete`).

```shell
anaconda rsi base --repo . --dev-set ../dev --exigir-todos-completos --mostrar-casos 5 --format json
```

A opção inclui a verificação de erros de execução. Se faltar uma linha essencial, a medição retorna código 1 com `status` igual a `failed`, `reason` igual a `incomplete_cases` e as métricas disponíveis. Se também ocorrer um erro de execução, o motivo é `case_failures`. O limite de casos exibidos afeta só a lista de detalhes. A exigência se aplica ao braço ANACONDA. Uma medição válida com todos os casos completos e sem erros mantém o código 0 e o formato habitual.

Para exigir as mesmas referências nessa nova medição, copie `reference_sha256` e use `--referencias-sha256 SHA256` ou `--reference-sha256 SHA256` com `base`, `ciclo` ou `avaliar-diff`. O hash inclui o orçamento, a identidade dos casos e os resultados dos outros braços do A/B. A ordem dos casos pode mudar. O RSI compara o hash antes de solicitar uma proposta ou executar os testes do candidato. Se houver divergência, a execução para e o diff local informa `reference_mismatch`.

Em `base`, o aviso de confirmação inclui o hash esperado. Se as referências não coincidirem, a medição termina com código 1 e `reason` igual a `reference_mismatch`. Nesse caso, o comando omite as métricas e os detalhes dos casos. Quando as referências coincidem, o JSON inclui `expected_reference_sha256` e `reference_check` igual a `verified`. Essa indicação se refere ao conjunto de comparação. Os critérios de falhas e completude continuam valendo para o ANACONDA.

A prévia mostra `expected_reference_sha256` e `reference_check` igual a `pending`. O resultado do diff local só indica `verified` depois de conferir a base. O candidato também precisa preservar os resultados de referência da base, mesmo quando a opção foi omitida.

Para investigar o resultado, inclua `--mostrar-casos N` (`--show-cases N`), com N de 1 a 100. Essa opção ativa a validação dos casos. O relatório começa pelas falhas e depois prioriza menor recall, menor precisão e a ordem das linhas de `casos.jsonl`. Os números de linha começam em 1 e incluem linhas em branco.

Ao combinar `--mostrar-casos` com `--orcamento-bytes`, o relatório mostra o tamanho do prompt em `prompt_bytes` e o saldo em `remaining_bytes` quando o avaliador fornece essa medição. No diff local, uma diferença de tamanho aparece mesmo sem alteração da pontuação se os dois lados informarem o tamanho. Se só um lado tiver a medição, ela aparece apenas quando outra métrica do caso mudar. Esses detalhes ficam fora do diário.

```shell
anaconda rsi base --repo . --dev-set ../dev --mostrar-casos 5 --format json
```

O campo opcional `case_details` informa a linha do registro (`line`), o total de linhas essenciais (`essential_lines`), quantas faltaram (`missing_lines`), recall essencial (`recall`), precisão (`precision`), bytes e se a seleção falhou (`failed`). Quando medido, o recall de todas as linhas relevantes aparece em `relevant_recall`. Um recall incompatível com uma quantidade inteira de linhas resulta em `inconsistent_metrics`. A saída omite IDs, perguntas, nomes de fontes, gabaritos e mensagens do avaliador.

## Avaliar um diff local sem provedor

Use `avaliar-diff` (ou `evaluate-diff`) para medir uma alteração que você já tem. A partir da raiz do repositório, salve um diff Git em um arquivo separado. Por exemplo, para uma alteração em `retrieval.py`, use

```shell
git diff --output=../candidato.diff HEAD -- anaconda_harness/retrieval.py
anaconda rsi avaliar-diff --previa --repo . --scope anaconda_harness --alvo anaconda_harness/retrieval.py --arquivo-diff ../candidato.diff --dev-set ../dev --validar-casos --format json
```

O conjunto de desenvolvimento precisa estar selado. A prévia verifica o manifesto, os arquivos e a política do perfil. Ela não executa o projeto, não consulta um modelo e não grava uma tentativa. O teste de aplicação pelo Git só ocorre após a aprovação. Para repetir os mesmos dados, copie os valores completos de `commit`, `diff_sha256` e `manifest_sha256` para as opções `--expected-commit`, `--diff-sha256` e `--manifest-sha256`.

O arquivo indicado por `--arquivo-diff` (`--diff-file`) deve conter um diff Git com cabeçalhos LF, em UTF-8, com até 256 KiB. Indique cada alvo de produção com `--alvo` ou `--target`. Ao menos um deles precisa mudar. O diff também pode adicionar testes pytest em `tests/`. Nesse caso, informe a raiz Git em `--repo` e inclua os arquivos novos no diff. O Git ignora arquivos ainda não rastreados ao gerar o diff do exemplo. Arquivos protegidos e testes existentes continuam bloqueados. A avaliação local funciona mesmo quando a política desativa o envio ao provedor.

Cada alvo de produção pode ter até 768 KiB no commit escolhido. A prévia confere o tamanho no inventário Git sem carregar o conteúdo dos arquivos de produção. O limite do diff continua em 256 KiB.

Para executar, retire `--previa`. Confira o commit, o manifesto, o diff e o aviso de isolamento. Digite `EXECUTAR` seguido de um espaço e dos 12 primeiros caracteres do SHA-256 mostrado. Essa confirmação autoriza o código da base e do candidato em cópias descartáveis. No Windows e no macOS, o código pode acessar a rede e os arquivos locais. Se recusar, a execução termina antes da medição e da abertura do diário.

O RSI usa a cópia do diff lida para revisão, mesmo que alguém substitua o arquivo. O prazo padrão é de 7.200 segundos. O RSI sempre verifica os testes novos. Para exigir que o diff inclua um arquivo pytest novo, adicione `--exigir-red-green`. Toda avaliação exige uma melhora estrita, preserva os casos completos e deixa o patch validado para revisão. A árvore de trabalho original permanece intacta.

Com `--format json`, a revisão aparece na saída de erro e o relatório na saída padrão. O resultado traz `source` igual a `local_diff`, consumo do provedor zerado, `patch_id`, métricas e variações. A prévia válida e o resultado `validated` retornam código 0. A rejeição, o cancelamento, o prazo esgotado ou a falha retornam 1. Erros de argumentos podem retornar 2. Para uma rejeição, consulte `reason`. Por exemplo, `red_unproven` significa que não houve prova de falha na base e `green_unproven` indica que não houve prova de sucesso no candidato. Consulte o registro depois com `anaconda rsi status --execucao ultima --tentativas` no mesmo perfil.

### Ver quais casos mudaram

Acrescente `--mostrar-casos N` ou `--show-cases N` a `avaliar-diff`, com N de 1 a 100. O comando valida o conjunto antes de abrir o perfil. A prévia confere os dados sem fazer medições.

```shell
anaconda rsi avaliar-diff --repo . --scope anaconda_harness --alvo anaconda_harness/retrieval.py --arquivo-diff ../candidato.diff --dev-set ../dev --mostrar-casos 5
```

O relatório compara os casos pelo ID validado e mostra apenas os que mudaram. Ele prioriza novas falhas, depois perdas de casos completos, outras quedas de recall essencial, perdas de precisão, quedas no recall das linhas relevantes e as demais mudanças. Dentro de cada grupo, vale a ordem das linhas físicas de `casos.jsonl`, incluindo as linhas em branco.

Por exemplo, `casos.jsonl linha 9 · linhas essenciais ausentes 0 → 2 de 4` indica que a base recuperou as quatro linhas essenciais e o candidato deixou duas de fora. Em seguida aparecem as métricas de cada versão.

Com `--format json`, o campo `case_details` contém uma lista como esta

```json
[
  {
    "line": 9,
    "essential_lines": 4,
    "baseline": {"missing_lines": 0, "recall": 1.0, "precision": 0.5, "bytes": 48, "failed": false},
    "candidate": {"missing_lines": 2, "recall": 0.5, "precision": 0.5, "bytes": 48, "failed": false}
  }
]
```

Uma comparação sem mudanças produz uma lista vazia. Os detalhes aparecem mesmo quando uma regra de aceitação rejeita o candidato medido. O campo fica ausente se a opção foi omitida ou se faltou uma medição comparável, por exemplo, quando os testes falham. Os detalhes individuais ficam fora do diário e do histórico de patches. A saída omite IDs dos casos, perguntas, fontes, gabaritos e mensagens do avaliador.

## Rodar o ciclo

Também é possível usar `anaconda rsi cycle` com as mesmas opções e confirmações de `anaconda rsi ciclo`.

```shell
anaconda rsi ciclo --repo . --dev-set C:\conjuntos\dev --scope anaconda_harness --authorized
```

Para executar o ciclo, informe `--repo`, `--dev-set`, `--scope` e `--authorized`. Se faltar algum deles, o comando termina com código 2 e nada é enviado.

| Opção | Padrão | Efeito |
| --- | --- | --- |
| `--previa` ou `--preview` | desligada | Preparar apenas o plano local. |
| `--format text` ou `--format json` | `text` | Gerar texto ou JSON. JSON só está disponível na prévia do ciclo. |
| `--manifest-sha256 SHA256` | sem valor fixado | Exigir o hash de manifesto obtido em outra consulta. Requer `--dev-set`. |
| `--referencias-sha256 SHA256` | sem valor fixado | Exigir os resultados de referência de uma medição anterior. Requer `--dev-set`. |
| `--medicoes N` ou `--measurements N` | `1` | Exigir de 1 a 5 medições A/B iguais por revisão dentro do mesmo prazo. |
| `--commit-esperado COMMIT` | sem valor fixado | Exigir o mesmo commit completo da prévia. |
| `--check-cases` ou `--validar-casos` | desligada | Conferir casos A/B, fontes e linhas do gabarito antes de abrir o perfil. Requer `--dev-set`. |
| `--preserve-complete` ou `--preservar-completos` | sempre ativa | Rejeitar o candidato se qualquer caso completo na base ficar incompleto. |
| `--no-new-failures` ou `--sem-novas-falhas` | sempre ativa | Rejeitar o candidato se um caso que rodou sem erro na base passar a falhar. |
| `--require-red-green` ou `--exigir-red-green` | desligada | Exigir que o patch inclua ao menos um arquivo pytest novo. |
| `--alvo CAMINHO` ou `--target CAMINHO` | seleção do escopo | Restringir a edição a um arquivo de produção existente. Repita para selecionar outros arquivos. |
| `--max-cycles N` ou `--max-ciclos N` | `3` | Número máximo de ciclos. |
| `--max-tokens N` | `200000` | Teto de tokens somados de todos os ciclos. |
| `--max-cost USD` ou `--max-custo USD` | `5.0` | Teto de custo estimado em dólares. |
| `--deadline S` ou `--prazo S` | `7200` | Prazo total em segundos a partir da confirmação. Os pedidos ao Codex e ao Claude Code usam o menor entre o tempo restante e o limite do cliente, inclusive sem `--effort`. |
| `--usd-per-mtok USD` ou `--usd-por-mtok USD` | estimativa conservadora de `rsi.py` | Preço por milhão de tokens usado na estimativa de custo. |
| `--max-output N` ou `--max-saida N` | `32000` (`MAX_OUTPUT_TOKENS`) | Saída máxima prevista por ciclo. Serve para a reserva e para estimar o gasto quando faltam contadores. Valor menor que 1 termina com código 2 e nada é enviado. |
| `--provider` | `claude-code` | Provedor do patch: `claude-code` ou `codex`. |
| `--model ID` | modelo padrão do provedor | Modelo solicitado. |
| `--effort NÍVEL` ou `--esforco NÍVEL` | escolha do cliente | Nível anunciado pelo Codex para o modelo. `persistent` exige `gpt-6.3-astra`. |
| `--blue` | desligado | Solicitar o programa Daybreak Blue. |
| `--ledger-dir DIR` | `.anaconda` | Diretório do ledger e do diário. |

Com `--alvo`, o ciclo só aceita mudanças nos arquivos indicados e testes Python novos em `tests/`. O programa rejeita alterações em dependências de leitura antes de pedir a revisão. Se o commit ou a seleção mudar entre a estimativa e a geração, repita o planejamento. Para pedir um módulo de produção novo, use [`implementar --novo`](anaconda.md#desenvolver-com-patches).

Todo patch que acrescenta arquivos pytest em `tests/` precisa comprovar **RED/GREEN**. A prévia e a consulta `status --run latest` identificam essa regra com `prove_new_tests` igual a `true`. A opção `--exigir-red-green` também exige a presença de um arquivo novo e aparece como `require_red_green` igual a `true`. Sem a opção, mudanças apenas em produção continuam sujeitas à suíte e à comparação A/B.

Após a aprovação do diff, o RSI aplica ao commit de base os novos arquivos Python de `tests/`, incluindo os auxiliares importados pelos testes. Em cada arquivo de teste novo, pelo menos um caso precisa falhar durante a chamada. Outros casos desse arquivo podem passar na base. Uma falha de coleta, preparação ou limpeza não comprova RED. Um caso obrigatório pulado ou excluído também invalida a prova. Se o teste importa um módulo de produção que só existirá após a mudança, faça essa importação dentro do teste para que a coleta possa terminar.

O RSI testa diretamente os nomes `test_*.py` e `*_test.py`. Se houver outros módulos Python novos em `tests/`, ele compara os casos e parâmetros coletados na base e na proposta antes de executar os testes. A coleta inclui a descoberta normal da pasta e, quando houver, a seleção personalizada de `python -m pytest`. Assim, um padrão como `python_files = check_*.py` também exige prova. Um auxiliar sem casos em ambas as cópias não substitui o teste exigido por `--exigir-red-green`. Com `--alvo`, a exceção de escopo continua restrita aos dois padrões convencionais.

Em outra cópia, o RSI aplica o diff inteiro e roda os mesmos arquivos explicitamente para comprovar GREEN. Ele compara os identificadores e parâmetros dos testes nas duas execuções. Para funções e métodos, confere também o arquivo e a linha da definição que o pytest selecionou. Duas definições condicionais com o mesmo nome podem exercer comportamentos diferentes.

Quando um parâmetro é uma `dataclass` ou um membro de `Enum`, o RSI também confere a classe que o criou. No checkout, exige uma declaração única e direta no módulo ou na classe que a contém, em um arquivo Python de até 1 MiB. Um alias da mesma classe é válido. Classes locais de fábrica, declarações em laços e redefinições com o mesmo nome não comprovam identidade, mesmo com campos e valores iguais. Fora do checkout, o RSI exige que o próprio Python informe a linha da declaração, disponível a partir da versão 3.13.

No pytest 8 e no 9, o RSI registra o rótulo e os parâmetros de `unittest.subTest` na entrada de cada bloco e confere o resultado ao sair. Assim, se o teste esvaziar uma lista, a comparação ainda considera o conteúdo que a lista tinha na entrada. Em subtestes aninhados, o RSI conta cada bloco externo uma vez, mesmo quando uma falha interna impede o `unittest` de emitir o resultado do bloco externo. O pytest 9 também oferece a fixture nativa `subtests`. Os subtestes podem mudar de ordem. Uma omissão, substituição, mudança de tipo ou repetição adicional invalida a prova. Quando os parâmetros registrados não podem ser comparados, a validação termina antes da medição A/B.

A suíte completa roda em uma cópia limpa após a prova dirigida. Uma suíte personalizada na API Python segue a mesma regra. Se o comando for idêntico ao da prova, o RSI aproveita o resultado do GREEN. Todas as etapas compartilham o prazo do ciclo. O diário e o pedido seguinte recebem apenas motivos fixos, sem a saída do pytest.

Na suíte padrão e nos comandos personalizados `python -m pytest`, o RSI confere a coleta, a execução e a finalização da sessão. Exige pelo menos um teste aprovado e rejeita casos excluídos, interrupções com saída zero, falhas ocultas, `xfail`, `xpass` e pulos durante a chamada. Outros comandos personalizados continuam sujeitos ao código de saída e ao prazo.

Depois de executar a suíte do candidato, o RSI coleta os casos do commit original com as mesmas opções e para antes de executá-los. Assim, uma correção pode fazer um teste antigo voltar a passar. Cada caso da base precisa manter o identificador, a localização da definição e os parâmetros. Se o pytest encontrar uma configuração acima do checkout, o RSI desconta o prefixo temporário do caminho. Mover um módulo, trocar de função sob o mesmo nome, alterar o valor de um parâmetro mantendo o nome exibido ou passar a ignorar um teste reprova a proposta. Ao listar arquivos explicitamente, só os seletores de testes comprovadamente novos ficam fora da coleta da base.

Para itens personalizados, o RSI compara a localização e os parâmetros informados ao pytest. Em `--doctest-modules`, vários exemplos podem aparecer como um único teste aprovado. O RSI confere quantos exemplos ativos o interpretador executou e compara a linha, a entrada, o resultado esperado e as opções de cada exemplo. A suíte completa pode ganhar exemplos ou ativar um exemplo antes pulado. Remover, alterar ou pular um exemplo ativo da base invalida a comparação.

Na suíte completa, um `skipif` com condição booleana verdadeira e motivo preenchido pode omitir uma chamada já dispensada na base. Essa exceção não vale para os testes obrigatórios da prova RED/GREEN. Os recibos temporários comparam os casos por resumos de tamanho fixo. Os nomes e parâmetros coletados não são copiados para o diário.

Antes de enviar qualquer coisa, o comando confere o selo do conjunto e mostra o orçamento, a estimativa de tokens e custo por ciclo, o provedor e uma limitação. Em seguida, pede a confirmação literal:

```text
Digite RSI para iniciar:
```

Qualquer outra resposta, ou a entrada fechada, cancela com código 1 e nada é enviado. Depois de cada resposta válida do provedor, a CLI mostra uma representação segura do diff e seu SHA-256. O operador precisa digitar `EXECUTAR <12 primeiros caracteres do SHA-256>` para autorizar aquele conteúdo exato no worktree descartável. Uma resposta diferente recusa o candidato antes de aplicar o diff, rodar a suíte ou iniciar o avaliador. Ao final, o comando mostra o motivo da parada, as métricas da base, os tokens e o custo somados e uma linha por ciclo com o ID do patch, o estado e os motivos de rejeição.

## Consultar o diário

```shell
anaconda rsi status --ledger-dir .anaconda
anaconda rsi status --ledger-dir .anaconda --format json
anaconda rsi status --execucoes --limite 5 --ledger-dir .anaconda
anaconda rsi status --execucao ultima --ledger-dir .anaconda
anaconda rsi status --run 0 --limit 25 --ledger-dir .anaconda --format json
```

Use `--execucoes` ou `--runs` para encontrar uma execução. A lista começa pela mais recente e mostra o número para consultar os detalhes com `--run`. Com `--format json`, a lista fica em `runs`, o total do diário em `total_runs` e o início da execução mais antiga da página em `next_before` quando há mais resultados. Para continuar, passe esse número em `--runs --before SEQ` ou `--execucoes --antes SEQ`. Essa consulta considera apenas execuções iniciadas antes de SEQ. Mesmo se chegarem registros novos, a navegação mantém a ordem e evita repetições. Pare quando `next_before` for nulo.

Use `--run latest` ou `--execucao ultima` para consultar a execução mais recente. Para uma execução específica, informe o número da entrada `inicio`, contado a partir de zero. O número continua válido quando novas execuções entram no diário. O comando retorna código 1 e `not_found` em JSON se a entrada solicitada não iniciar uma execução.

O objeto `run` reúne a base, o orçamento, as métricas dos candidatos, os IDs dos patches, as contagens e o consumo. O estado é `finished`, `aborted` ou `incomplete`. Os totais vêm do registro final, inclusive após uma interrupção. Sem encerramento, o consumo final fica nulo. Esse estado também pode indicar uma execução ainda em andamento. Uma nova chamada a `rsi ciclo` mede a base de novo.

O campo `recorded_cycles` conta as entradas de ciclo disponíveis no diário. Se uma gravação falhar, o registro de encerramento pode informar mais ciclos em `cycles` do que o diário conseguiu armazenar. As contagens de validações e rejeições consideram apenas os registros disponíveis. O consumo por ciclo aparece quando foi registrado, mesmo se o total final for desconhecido.

Nos ciclos rejeitados, `run.recent[].reason` traz o código do primeiro motivo reconhecido pelo RSI. O terminal mostra o mesmo código. Por exemplo, `red_unproven` indica que o teste novo não comprovou a falha na base e `guard_rejected` indica que a comparação de métricas reprovou o candidato. Se o primeiro motivo estiver ausente ou for desconhecido, a consulta omite o campo. Isso também vale para diários antigos. Nenhum diagnóstico livre é exibido.

Em `status --run latest --format json`, cada candidato medido pode trazer `case_changes`. O RSI associa os resultados pelo ID do caso, mesmo quando a ordem muda. O diário guarda somente as quatro contagens em `mudancas_casos`. A consulta omite o bloco quando faltam dados ou quando as contagens divergem das métricas, inclusive em registros antigos.

| Campo | Mudança da base para o candidato |
| --- | --- |
| `completed` | O caso passou a incluir todas as linhas essenciais. |
| `lost` | Faltou pelo menos uma linha essencial em um caso antes completo. |
| `new_failures` | A seleção passou a registrar erro no caso. |
| `recovered` | A seleção voltou a terminar sem erro no caso. |

### Critérios obrigatórios de aprovação

O ciclo e a avaliação de diff comparam cada candidato com a base original. O candidato precisa melhorar a quantidade de casos completos, o recall essencial médio ou a precisão média. Se os três valores empatarem, precisa usar menos bytes de contexto. Uma queda de precisão média impede a aprovação mesmo quando mais casos ficam completos.

Mesmo com ganho nas métricas gerais, o RSI recusa cinco tipos de regressão por ID, nesta ordem.

| Motivo da rejeição | Exemplo |
| --- | --- |
| `complete_case_lost` | Dois casos ficam completos e um caso antes completo perde uma linha essencial. |
| `new_case_failure` | O caso A se recupera e o caso B passa a falhar. O total de falhas permanece igual. |
| `case_recall_lost` | Um caso passa de 3 para 2 linhas essenciais recuperadas em 4, enquanto outro sobe de 1 para 3 em 4. |
| `case_precision_lost` | A precisão de um caso cai de 50% para 25%, enquanto a de outro sobe de 50% para 100%. |
| `case_relevant_recall_lost` | O caso mantém suas duas linhas essenciais, mas perde uma das outras duas relevantes. Seu recall de linhas relevantes cai de 100% para 75%. |

A comparação individual usa os valores de recall e precisão sem arredondamento, mesmo quando a média arredondada indica empate. A precisão média vem dos resultados de cada caso. O diário registra apenas as quatro contagens de `case_changes`, sem IDs nem pontuações individuais.

Se a base informar o recall de linhas relevantes de um caso, o candidato precisa informar um valor válido para o mesmo ID. Omitir o valor gera `inconsistent_metrics` e invalida a medição inteira. A regra preserva medições antigas sem esse indicador. Aumentar apenas esse recall não basta para aprovar o candidato.

O RSI também recalcula os agregados opcionais informados para o conjunto inteiro e por linguagem. Ele confere o recall médio de linhas relevantes, a fração de casos completos, os totais de bytes das linhas e de tokens e o custo em bytes e tokens por caso completo. Para cada custo, usa o total dividido pela quantidade de completos, arredondado a uma casa decimal, ou `null` quando nenhum caso ficou completo. Uma divergência ou a ausência dos valores necessários para conferir um agregado invalida a medição.

A prévia e o histórico das novas execuções mostram `preserve_complete`, `no_new_failures`, `preserve_case_recall`, `preserve_precision`, `preserve_case_precision` e `preserve_case_relevant_recall` com valor `true`. O histórico antigo mostra somente as regras registradas à época. A CLI ainda aceita as opções antigas. Na API Python, passar `preserve_complete=False` ou `no_new_failures=False` a `execute_cycle` mantém as verificações obrigatórias.

Cada contagem compara o candidato à base da própria execução. A consulta `status --compare` entre duas medições continua mostrando diferenças agregadas. Sem os IDs individuais no diário, não é possível reconstruir as trocas de casos entre dois candidatos.

Use `--limit N` ou `--limite N` para exibir de 1 a 100 registros recentes. Com `--run`, o limite vale para os ciclos listados. Com `--runs`, vale para as execuções na página. O padrão é 10 e os totais consideram a execução inteira. Os estados são os da avaliação original. Use `/patches ID` no mesmo perfil para conferir o estado atual antes de revisar a proposta.

O relatório compara cada candidato medido com a base da própria execução. Em texto, as variações de recall e precisão aparecem em pontos percentuais. No JSON, `delta` contém as diferenças nas unidades originais, calculadas como candidato menos base. Por exemplo, uma precisão que passa de 0,75 para 0,80 aparece como +5 p.p. em texto e `0.05` em JSON. Se faltarem métricas, a base registrada no ciclo divergir ou o número de casos mudar, `delta` fica nulo. A comparação não altera a decisão registrada sobre o patch.

### Conferir tentativas interrompidas

Uma solicitação pode terminar antes de gerar um registro de ciclo. Para conferir as tentativas de uma execução, use

```shell
anaconda rsi status --execucao ultima --tentativas --ledger-dir .anaconda
anaconda rsi status --run 0 --attempts --limit 5 --ledger-dir .anaconda --format json
```

O campo `run.attempts` informa quantas tentativas foram identificadas (`total`), quantas têm ciclo (`with_cycle`), quantas não têm (`without_cycle`) e quantos ciclos não puderam ser associados a uma tentativa (`unmatched_cycles`). A lista `recent` mostra as últimas tentativas em ordem de criação. O limite afeta a lista exibida e mantém as contagens da execução inteira.

Cada tentativa mostra o ID do patch, o estado atual e o número do registro de ciclo (`cycle_seq`), se houver. Um patch pode ter sido descartado ou aplicado após a avaliação. O estado original continua no histórico de ciclos. O RSI confere o vínculo com o registro inicial da execução. Para patches antigos, exige também um ciclo com o mesmo ID, o commit da base, a origem RSI e o hash da entrada anterior. Uma tentativa antiga sem esses dados pode ficar fora da lista.

Quando existe um ciclo correspondente, os tokens e o custo vêm dele. Sem ciclo, aparecem somente as medições disponíveis na tentativa. Valores desconhecidos, como o total de tokens de uma mensagem parcial ou a quantidade de chamadas ausente no recibo, ficam nulos no JSON. Os totais da execução continuam vindo do encerramento do diário. A consulta não soma recibos aos ciclos nem expõe o diff, o pedido ou a mensagem de erro do provedor.

### Comparar duas medições

Escolha dois números do diário. O registro de início de uma execução e o registro de base apontam para a mesma medição. Já o número de um ciclo seleciona o candidato daquele ciclo. Por exemplo, se a primeira execução começou no registro 0 e o candidato de outra execução aparece no registro 12, use

```shell
anaconda rsi status --comparar 0 12 --ledger-dir .anaconda
anaconda rsi status --compare 0 12 --ledger-dir .anaconda --format json
```

O JSON traz `comparison.from`, `comparison.to` e `comparison.delta`. A variação é a segunda medição menos a primeira. Uma redução de 200 bytes aparece como `-200`. A consulta preserva a decisão registrada sobre cada candidato e não executa código do projeto.

Cada candidato também informa `diff_sha256` quando o ciclo registrou um hash válido. O campo `source` vale `local_diff` somente quando o início da execução identifica um diff local com esse mesmo hash. Para conferir se dois candidatos mediram o mesmo diff, compare os dois hashes completos. A ausência do hash em um diário antigo não impede a comparação de métricas. As medições de base não recebem esses campos.

Os commits podem ser distintos. As duas medições precisam ter métricas completas, o mesmo número positivo de casos e os mesmos hashes de manifesto, avaliador e resultados de referência. Um candidato também precisa repetir a base da sua execução. Sem essas garantias, o comando retorna código 1, `status` igual a `incomparable` e um motivo em `reason`, sem calcular a variação. Por exemplo, `reference_mismatch` indica que os resultados de referência ou a régua de avaliação mudaram. Um número inexistente ou de outro tipo retorna `not_found`. Registros antigos sem os hashes continuam disponíveis em `--run`.

Quando o avaliador informa o limite do prompt A/B, a entrada de base guarda o valor em `orcamento_bytes`. O relatório de `--execucao` e os dois lados de `--comparar` mostram esse limite em `budget_bytes`, inclusive quando o avaliador usou seu próprio padrão. Se os dois valores conhecidos diferirem, a consulta retorna `budget_mismatch` sem calcular uma variação. Para diários antigos, a comparação continua exigindo o mesmo hash de referência, que já inclui o limite usado na medição.

### Integridade do diário

O prazo inclui a espera pelo perfil em uso por outro terminal. Se o prazo vencer durante essa espera, o resultado é `prazo` com zero ciclos. O diário do outro processo permanece intacto. Se o limite de espera do perfil vencer antes, a CLI informa que o perfil está ocupado.

Depois de obter acesso exclusivo, cada execução registra entradas encadeadas por hash. No perfil comum, o diário fica em `rsi/diario.jsonl` dentro da pasta do perfil. No perfil criptografado, fica no banco SQLCipher `review-ledger.sqlite3`.

Para converter o perfil padrão, feche as outras sessões, faça uma cópia de segurança da pasta inteira e execute `anaconda --encrypt-profile --ledger-dir .anaconda`. A conversão verifica e incorpora o diário existente ao banco. Ao concluir, remove o JSONL original. A conversão não altera as cópias anteriores.

`rsi status` confere a cadeia inteira. Em texto, mostra o caminho do arquivo ou do banco, o total de entradas e até dez registros recentes, com número de sequência, tipo (`inicio`, `base`, `ciclo`, `fim` ou `abortado`), ID do patch e estado, motivo de parada ou erro.

Com `--format json`, uma verificação bem-sucedida retorna `status` igual a `verified` e inclui `total`, o hash da última entrada em `last_sha256` e a consulta escolhida em `recent`, `run`, `runs` ou `comparison`. O hash fica nulo quando o diário está vazio.

**Para detectar a perda das últimas entradas**, guarde fora do perfil o trecho `--checkpoint SEQ:SHA256` exibido pelo comando em texto. Em JSON, use `total - 1` e `last_sha256` de um diário não vazio. Repita a consulta com esse argumento. Novas entradas são permitidas. Se a entrada guardada estiver ausente ou tiver outro hash, o comando retorna código 1 e `checkpoint_mismatch`. A conferência sempre percorre a cadeia inteira, inclusive os registros posteriores ao ponto salvo.

Se a sequência ou os hashes divergirem, o comando termina com código 1 e o campo `status` vale `invalid`. Um erro de leitura do diário pode resultar em `unreadable`. Se o desbloqueio do perfil falhar, a CLI informa o erro no terminal antes de produzir qualquer JSON.

Uma última entrada válida pode terminar sem quebra de linha. Ao acrescentar a próxima entrada, o ANACONDA inclui o separador necessário. Se a última entrada estiver incompleta, o ANACONDA interrompe a gravação e preserva o diário.

Em uma entrada `abortado`, `ciclos` conta os ciclos concluídos. Os totais de tokens e de custo incluem os recibos já recebidos, mesmo se houver interrupção ao interpretar a resposta, durante a revisão do diff, nos testes ou na avaliação. Se a resposta vier vazia ou pertencer a outro modelo, os contadores e custos válidos ainda entram na conta. O RSI usa os subtotais informados de cache ou raciocínio quando faltam os totais correspondentes e evita somá-los duas vezes.

Quem usa `execute_cycle` em Python deve passar o comando de testes sem dados sensíveis. O RSI verifica os argumentos antes de abrir o perfil, inclusive quando um valor está separado da opção. Por exemplo, mantenha credenciais fora dos argumentos de linha de comando. O diário pode conter o comando aprovado. Em caso de exceção, registra o tipo do erro sem copiar a mensagem do integrador.

## Estados do patch

Na API Python, `approve_patch(diff, sha256)` deve retornar `True` para autorizar o teste daquele diff ou `False` para recusá-lo. Qualquer outro valor rejeita a proposta e interrompe a execução com `ValueError` antes de testar o candidato ou pedir outra proposta.

A guarda exige melhora estrita. Para o recall essencial e a precisão, a média informada e a média recalculada a partir dos casos precisam coincidir nas nove casas decimais usadas para classificar os ganhos. O RSI verifica perdas de precisão antes do arredondamento. Se as médias divergirem nas nove casas, o RSI rejeita o candidato ou, se a divergência estiver na base, interrompe a execução antes da primeira proposta.

Ao comparar vários casos, o RSI exige um identificador de texto não vazio e único para cada um. Quando o avaliador inclui resultados por linguagem, o RSI confere cada grupo contra seus próprios casos, inclusive as contagens, os bytes e as médias. Os nomes das linguagens aparecem no pedido e passam pela verificação de privacidade. Um grupo ausente, extra ou trocado interrompe a medição da base ou rejeita o candidato, mesmo que o total geral esteja correto.

Se a verificação de privacidade detectar dados sensíveis na proposta, o ciclo a rejeita antes de mostrá-la ao revisor. O registro mantém o motivo e o consumo da chamada. O diff e a explicação ficam de fora.

Cada candidato passa pela mesma máquina de estados do modo implementação:

```text
PROPOSTO → VALIDADO → APLICADO
         ↘ REJEITADO   ↘ DESCARTADO
```

- `PROPOSTO`: a intenção foi registrada antes de qualquer ação. Um patch que ficou nesse estado indica uma execução interrompida.
- `REJEITADO`: o diff foi recusado pela validação, pela revisão humana anterior à execução, pelos testes ou pela guarda. Os motivos ficam no ledger e no diário.
- `VALIDADO`: o candidato passou nos testes e a guarda o aceitou. Ele fica à espera de revisão e não é aplicado, commitado nem enviado.
- `APLICADO`: um humano aplicou o patch na árvore de trabalho, sem commit.
- `DESCARTADO`: um humano descartou o patch validado.

## Revisar e aplicar

Use o mesmo `--ledger-dir` do ciclo. No console:

| Comando | Ação |
| --- | --- |
| `/patches [ID]` | Listar os 100 patches mais recentes do perfil ou consultar uma proposta de qualquer data sem executá-la. Se os oito primeiros caracteres coincidirem com os de outro patch, use o ID completo. |
| `/aplicar ID` | Mostrar o commit base, o resultado dos testes e o diff. Pedir `sim` e depois o ID curto, ou o completo se o curto for ambíguo. Aplicar na árvore de trabalho sem commit. |
| `/descartar ID` | Marcar um patch `VALIDADO` como `DESCARTADO`. |

Sem terminal interativo, a aplicação exige repetir o ID completo do patch:

```shell
anaconda aplicar patch_<32 hexadecimais> --repo . --ledger-dir .anaconda --yes-i-reviewed patch_<32 hexadecimais>
```

`--yes-i-reviewed` exige o ID completo. Para propostas de `criar` ou `implementar`, também vale em `anaconda testar` para [testar antes de aplicar](anaconda.md#desenvolver-com-patches). Patches do ciclo RSI seguem a avaliação própria do ciclo. Depois de aplicar, revise com `git diff`, rode os testes relevantes e faça o commit manualmente, se for o caso.

## Limitações

O avaliador da base roda antes da geração de propostas. Cada diff passa por revisão e aprovação explícita antes de qualquer teste do candidato. A suíte e o avaliador usam worktrees descartáveis distintos, ambiente mínimo e prazo. O carregamento automático de plugins do pytest fica desativado. Indique explicitamente os plugins necessários no projeto.

**Linux.** Instale o pacote de sistema `bubblewrap` e confirme que `/usr/bin/bwrap` pode criar namespaces de usuário, montagem, rede e processos. Esses requisitos também valem para os testes de `/aplicar`. Em caso de falha de inicialização, a execução para sem repetir o comando na máquina e sem contar a falha como um teste vermelho na base.

Cada execução recebe rede separada, diretórios temporários privados e acesso de leitura aos binários e bibliotecas do sistema e do Python. A suíte pode escrever no worktree. Só o avaliador recebe também o conjunto de desenvolvimento e o script congelado, ambos para leitura, e uma pasta exclusiva para o resultado. Reserve uma pasta somente para o conjunto. Todo o conteúdo dessa pasta fica visível ao avaliador. O espaço de endereçamento é limitado a 2 GiB por processo, respeitando limites anteriores mais baixos. O diretório temporário privado e a memória compartilhada (`/dev/shm`) têm até 512 MiB cada. Um arquivo pode chegar a 4 GiB. O supervisor aplica o limite de até 512 processos ou threads dentro do ambiente isolado antes de liberar o comando. A execução para se o supervisor não conseguir confirmar o processo ou aplicar o limite. O Linux isenta o usuário root desse limite. Em kernels antigos, as outras tarefas do usuário podem reduzir o número de vagas disponíveis. Esses tetos não limitam o consumo total da árvore de processos nem a soma dos arquivos gravados no worktree.

**Windows e macOS.** A rede e os arquivos do usuário continuam acessíveis. No Windows, o harness solicita ao Job Object limites de memória e processos, encerramento ao fechar o grupo e restrições de interface. No macOS, o grupo de processos permite encerrar a execução ao fim do prazo. Use um ambiente descartável para avaliar código que exija isolamento adicional.

Antes de testar um patch no Windows, execute `anaconda --doctor` ou use `/diagnostico` na sessão. O campo `windows_job` mostra as configurações que o sistema devolveu para um grupo vazio, sem executar comandos. Se alguma aparecer como não confirmada, evite executar o RSI e os testes de patches nesse ambiente. Algumas camadas de compatibilidade aceitam o pedido e devolvem limites zerados. Mesmo quando o sistema confirma a configuração, verifique a aplicação dos limites com os testes de `tests/test_sandbox_git.py` em Windows nativo.

Em todos os sistemas, a saída JSON do avaliador deve ser um arquivo regular, sem links, com no máximo 64 MiB. A conferência do selo, a revisão de cada diff e a confirmação final de aplicação continuam necessárias.

O código do candidato roda no mesmo processo do avaliador. Um candidato pode, em princípio, interferir na própria medição. O hash do avaliador congelado e o selo do conjunto detectam alterações em disco, mas não em memória.

O orçamento é conferido antes de cada ciclo. A reserva inicial é a entrada estimada mais `--max-saida`. Antes do envio, o ANACONDA refaz a estimativa com as métricas e os motivos de rejeição já incluídos no pedido. Para tokens e custo, vale sempre o maior valor entre a reserva anterior, a estimativa atual e o maior consumo observado em um ciclo.

Se a soma do gasto com a reserva ultrapassar um dos tetos, o terminal mostra a reserva que não coube. O pedido fica sem envio e nenhuma tentativa de patch é aberta para ele. A saída máxima não é imposta ao provedor, então uma única resposta ainda pode ultrapassar o teto.

Com contadores completos, o ANACONDA usa os tokens informados, inclusive quando o total é zero. O Claude Code informa separadamente a leitura e a gravação de cache. O Codex já inclui a leitura na entrada. Em respostas concluídas com contadores incompletos, o ANACONDA usa o maior valor entre a estimativa e o consumo conhecido em cada parte, entrada e saída. Por exemplo, com previsão de 20 tokens de entrada e 10 de saída, um recibo que informa apenas 250 de entrada leva a uma estimativa de 260 tokens.

No Claude Code, quando o resultado omite um contador já recebido em uma mensagem parcial, o RSI preserva esse valor e trata a medição como incompleta. Um contador repetido entra uma só vez. No Codex, os totais de entrada e de tokens informados no evento final também servem como limites inferiores do consumo, mesmo em caso de falha.

Se o cliente falhar ou a geração for interrompida, a entrada `abortado` soma aos ciclos anteriores apenas os tokens já informados pelo cliente. O custo vem do recibo, quando disponível, ou da tarifa aplicada aos tokens conhecidos. Sem recibo nem contadores, o diário mantém o total anterior. Esse total pode ficar abaixo da cobrança efetiva do provedor.

O prazo começa na confirmação inicial. A preparação, a avaliação da base, o pedido ao provedor, a revisão do diff e os testes compartilham esse tempo. A suíte, o avaliador e cada comando Git para preparar as cópias e aplicar o diff recebem o menor valor entre seus limites individuais e o tempo restante. O terminal deixa você terminar a resposta à revisão. Se o prazo já passou, a aprovação não inicia os testes. A remoção das cópias mantém seu próprio limite para permitir a limpeza mesmo com o prazo vencido. Essa etapa e a gravação do diário ainda podem levar alguns segundos.

Quando um pedido ao modelo consome o prazo global, o diário registra `fim` com o motivo `prazo`. Se o limite próprio do cliente venceu primeiro, ou se a falha ocorreu na consulta do catálogo ou do login, o diário registra `abortado`. Uma tentativa de patch interrompida fica rejeitada. As medições disponíveis no recibo entram no registro da tentativa e no consumo da execução, mesmo que a resposta não tenha produzido um candidato.

Na API Python, ao usar `implementation_generator` com `execute_cycle`, o cliente recebe o tempo restante do ciclo mesmo que o gerador tenha sido criado sem prazo. Se o gerador já tiver um prazo mais curto, ele prevalece. Quem fornece uma função de geração própria precisa fazer a função respeitar o limite de tempo.

Se faltar tempo para medir a base, o diário termina com zero ciclos. Se uma resposta já chegou, seu consumo entra no total e uma proposta que ficou sem validação completa recebe `REJEITADO`.

O campo `parada` da entrada `fim` traz um destes motivos, conferidos nesta ordem:

| Motivo | Quando |
| --- | --- |
| `prazo` | O tempo decorrido atingiu `--prazo`. |
| `max_ciclos` | O número de ciclos atingiu `--max-ciclos`. |
| `max_tokens` | Os tokens somados atingiram `--max-tokens`. |
| `max_custo_usd` | O custo somado atingiu `--max-custo`. |
| `max_tokens_previsto` | Os tokens somados mais a reserva de tokens passariam de `--max-tokens`. |
| `max_custo_previsto` | O custo somado mais a reserva de custo passaria de `--max-custo`. |

A revisão humana é obrigatória. A guarda aceita um candidato com base nas métricas do conjunto de desenvolvimento, e isso não garante que o patch esteja correto, seguro ou alinhado ao projeto.

## Módulos congelados na prática

O avaliador mede, além do braço `anaconda`, três braços de referência: `arquivo_alvo`, `todos_arquivos` e `grep_janela`. O ciclo compara o orçamento de bytes, os agregados gerais e por linguagem desses braços e os resultados de referência de cada caso. A comparação associa cada caso ao seu ID, à linguagem e ao defeito. A ordem das linhas pode mudar. Trocar um caso, alterar o orçamento ou redistribuir resultados de referência entre casos rejeita o candidato com `SCALE_CHANGED` (alias `REGUA_ALTERADA`). O diário guarda o resumo SHA-256 da comparação em `referencias_sha256`, sem incluir os identificadores dos casos.

Os três braços contam e recortam linhas com `slicing.physical_lines`, então um patch que mude essa função muda a régua e é rejeitado. Na prática, ela está congelada, mesmo fora da lista de protegidos. O avaliador também importa `experiment_data.fixture_repository` para montar o repositório do braço `anaconda`. Ela não entra nos braços de referência. Se um patch a quebrar, o braço `anaconda` falha ou o avaliador nem carrega, e o candidato não supera a base.

## Arquivos protegidos

Patches que tocam arquivos protegidos são rejeitados antes de qualquer execução. A fonte da verdade é `anaconda_harness/rsi_protegidos.json`. Ela inclui, entre outros, o avaliador em `benchmarks/`, os fluxos em `.github/`, o próprio `rsi.py`, a validação de patches e o ledger. Também ficam nela `cli.py`, que recebe as autorizações, `repository_actions.py`, que confere as citações, `providers.py`, que repassa a autorização e confere a resposta de cada cliente, `codex.py` e `claude_code.py`, que iniciam os clientes sem ferramentas, `review.py`, que bloqueia o envio de segredos, `patch_ui.py`, que pede a aprovação humana, e `engineering_context.py`, que define o que é teste. Os módulos de apoio que essas partes usam para conter caminhos, travar a auditoria, conferir a identidade do modelo e contar o orçamento seguem a mesma regra. A lista vale também para `/implementar` no código do próprio ANACONDA. Consulte o arquivo para a lista atual, em vez de confiar numa cópia.

## Regras operacionais

- Numa máquina com pouca RAM, não rode a suíte inteira nem os benchmarks manualmente. Rode só os arquivos de teste relevantes, um por vez, com `-p no:cacheprovider`. O próprio ciclo já roda a suíte e o avaliador no worktree descartável.
- Use sempre o Python do ambiente virtual pelo caminho absoluto.
- Não guarde o conjunto de desenvolvimento nem o gabarito dentro do repositório.
- Para arquivar o histórico, feche as sessões e guarde uma cópia protegida da pasta inteira do perfil fora da máquina. Nos perfis criptografados, inclua o arquivo oculto `.anaconda-sqlcipher` junto com o banco.
