# Auto-RSI: guia do operador

O auto-RSI propõe patches para o próprio ANACONDA a partir de métricas agregadas e mede cada candidato com um avaliador congelado. Uma guarda decide se o candidato supera a base. Antes de aplicar um diff até mesmo no worktree descartável, a CLI o exibe e exige aprovação humana vinculada ao SHA-256. O patch aceito fica `VALIDADO` no ledger e não é aplicado ao repositório principal, commitado nem enviado. A aplicação final depende de uma segunda revisão humana.

Este guia descreve o comportamento da CLI. Os detalhes internos, como a guarda, o orçamento e o bloqueio, estão em `anaconda_harness/rsi.py`.

## Planejar sem enviar

Na raiz do ANACONDA, escolha um arquivo de produção do commit atual para estimar um ciclo de melhoria da seleção de contexto.

```shell
anaconda rsi ciclo --previa --repo . --scope anaconda_harness --alvo anaconda_harness/retrieval.py --provider codex
```

`--previa` ou `--preview` mostra o commit, o modelo solicitado, os arquivos selecionados, as dependências usadas apenas pelas assinaturas, a política de envio, a estimativa de tokens e o orçamento. A prévia exige `--repo` e `--scope`. Se você informar `--dev-set`, o programa também confere o selo e mostra o SHA-256 de `MANIFESTO.sha256`. A prévia não chama o provedor, não inicia a suíte ou o avaliador e não grava uma execução no diário, mesmo com `--authorized`.

A prévia e a execução são comandos independentes. Use o mesmo `--ledger-dir` na prévia, no ciclo e em `rsi status`. Se o perfil estiver criptografado, cada comando pede a senha no terminal, inclusive a prévia, que consulta a política de envio.

Compare o SHA-256 exibido na prévia com o da estimativa antes de confirmar a execução. Se forem diferentes, repita o planejamento com a versão desejada do conjunto.

A prévia avisa se a reserva do primeiro ciclo ultrapassar `--max-tokens` ou `--max-custo`. Uma reserva igual ao limite cabe no orçamento. O console mostra também valores menores que um centavo de dólar ou um segundo.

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

### Selar o conjunto

Ainda não existe subcomando para selar o conjunto. Use a função `seal_dataset` pelo Python do ambiente virtual, sempre pelo caminho absoluto do executável:

```powershell
C:\caminho\do\repo\.venv\Scripts\python.exe -c "from pathlib import Path; from anaconda_harness.rsi import seal_dataset; print(seal_dataset(Path(r'PASTA')))"
```

O nome anterior `selar_conjunto` continua disponível. O comando grava `PASTA\MANIFESTO.sha256` e imprime o caminho do arquivo. O diário registra o SHA-256 desse manifesto no campo `manifesto_sha256` da entrada `base`. Regravar um manifesto com bytes idênticos preserva o valor. Compare resultados apenas quando o conjunto for o mesmo.

Use arquivos e pastas regulares dentro do conjunto. Remova links simbólicos e junções. O manifesto deve ser um arquivo independente, sem outros vínculos físicos. Uma pasta vazia pode ser inicializada, mas precisa de arquivos para servir de base à avaliação. Se um manifesto anterior já lista arquivos, esvaziar a pasta e selá-la novamente produz um erro e preserva o manifesto existente.

Ao selar o conjunto, a função escreve e sincroniza uma cópia temporária na mesma pasta. Antes de substituir o arquivo anterior, confere os dados novamente e verifica se outra gravação alterou o manifesto. Se houver uma mudança ou erro de leitura, revise a pasta e execute o comando outra vez.

A CLI guarda o SHA-256 da estimativa até medir a base, inclusive enquanto espera sua confirmação ou o acesso ao perfil. Na API Python, passe o valor devolvido por `verify_seal(pasta)` em `execute_cycle(..., expected_manifest=valor)` para exigir a mesma versão. Se os arquivos divergirem do selo ou o manifesto mudar durante a execução, a verificação seguinte levanta `IntegrityViolation` (alias `IntegridadeViolada`). O ciclo para e o diário registra `abortado`, com o consumo já informado. Uma nova execução mede a base de novo.

## Rodar o ciclo

Também é possível usar `anaconda rsi cycle` com as mesmas opções e confirmações de `anaconda rsi ciclo`.

```shell
anaconda rsi ciclo --repo . --dev-set C:\conjuntos\dev --scope anaconda_harness --authorized
```

Para executar o ciclo, informe `--repo`, `--dev-set`, `--scope` e `--authorized`. Se faltar algum deles, o comando termina com código 2 e nada é enviado.

| Opção | Padrão | Efeito |
| --- | --- | --- |
| `--previa` ou `--preview` | desligada | Preparar apenas o plano local. |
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

Antes de enviar qualquer coisa, o comando confere o selo do conjunto e mostra o orçamento, a estimativa de tokens e custo por ciclo, o provedor e uma limitação. Em seguida, pede a confirmação literal:

```text
Digite RSI para iniciar:
```

Qualquer outra resposta, ou a entrada fechada, cancela com código 1 e nada é enviado. Depois de cada resposta válida do provedor, a CLI mostra uma representação segura do diff e seu SHA-256. O operador precisa digitar `EXECUTAR <12 primeiros caracteres do SHA-256>` para autorizar aquele conteúdo exato no worktree descartável. Uma resposta diferente recusa o candidato antes de aplicar o diff, rodar a suíte ou iniciar o avaliador. Ao final, o comando mostra o motivo da parada, as métricas da base, os tokens e o custo somados e uma linha por ciclo com o ID do patch, o estado e os motivos de rejeição.

## Consultar o diário

```shell
anaconda rsi status --ledger-dir .anaconda
anaconda rsi status --ledger-dir .anaconda --format json
```

O prazo inclui a espera pelo perfil em uso por outro terminal. Se o prazo vencer durante essa espera, o resultado é `prazo` com zero ciclos. O diário do outro processo permanece intacto. Se o limite de espera do perfil vencer antes, a CLI informa que o perfil está ocupado.

Depois de obter acesso exclusivo, cada execução registra entradas encadeadas por hash. No perfil comum, o diário fica em `rsi/diario.jsonl` dentro da pasta do perfil. No perfil criptografado, fica no banco SQLCipher `review-ledger.sqlite3`.

Para converter o perfil padrão, feche as outras sessões, faça uma cópia de segurança da pasta inteira e execute `anaconda --encrypt-profile --ledger-dir .anaconda`. A conversão verifica e incorpora o diário existente ao banco. Ao concluir, remove o JSONL original. A conversão não altera as cópias anteriores.

`rsi status` confere a cadeia inteira. Em texto, mostra o caminho do arquivo ou do banco, o total de entradas e até dez registros recentes, com número de sequência, tipo (`inicio`, `base`, `ciclo`, `fim` ou `abortado`), ID do patch e estado, motivo de parada ou erro.

Com `--format json`, uma verificação bem-sucedida retorna `status` igual a `verified` e inclui `total`, as últimas entradas em `recent` e o hash da última entrada em `last_sha256`, nulo quando o diário está vazio. Guarde esse hash separadamente para comparar com uma leitura posterior da mesma execução. A cadeia por si só não detecta a perda das últimas entradas.

Se a sequência ou os hashes divergirem, o comando termina com código 1 e o campo `status` vale `invalid`. Um erro de leitura do diário pode resultar em `unreadable`. Se o desbloqueio do perfil falhar, a CLI informa o erro no terminal antes de produzir qualquer JSON.

Uma última entrada válida pode terminar sem quebra de linha. Ao acrescentar a próxima entrada, o ANACONDA inclui o separador necessário. Se a última entrada estiver incompleta, o ANACONDA interrompe a gravação e preserva o diário.

Em uma entrada `abortado`, `ciclos` conta os ciclos concluídos. Os totais de tokens e de custo incluem os recibos já recebidos, mesmo se houver interrupção ao interpretar a resposta, durante a revisão do diff, nos testes ou na avaliação. Se a resposta vier vazia ou pertencer a outro modelo, os contadores e custos válidos ainda entram na conta. O RSI usa os subtotais informados de cache ou raciocínio quando faltam os totais correspondentes e evita somá-los duas vezes.

Quem usa `execute_cycle` em Python deve passar o comando de testes sem dados sensíveis. O RSI verifica os argumentos antes de abrir o perfil, inclusive quando um valor está separado da opção. Por exemplo, mantenha credenciais fora dos argumentos de linha de comando. O diário pode conter o comando aprovado. Em caso de exceção, registra o tipo do erro sem copiar a mensagem do integrador.

## Estados do patch

Na API Python, `approve_patch(diff, sha256)` deve retornar `True` para autorizar o teste daquele diff ou `False` para recusá-lo. Qualquer outro valor rejeita a proposta e interrompe a execução com `ValueError` antes de testar o candidato ou pedir outra proposta.

A guarda exige melhora estrita. Para o recall essencial e a precisão, a média informada e a média recalculada a partir dos casos precisam coincidir nas nove casas decimais usadas na comparação. Se divergirem, o RSI rejeita o candidato ou, se a divergência estiver na base, interrompe a execução antes da primeira proposta.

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

O prazo começa na confirmação inicial. A preparação, a avaliação da base, o pedido ao provedor, a revisão do diff e os testes compartilham esse tempo. A suíte e o avaliador recebem o menor valor entre seus limites individuais e o tempo restante. O terminal deixa você terminar a resposta à revisão. Se o prazo já passou, a aprovação não inicia os testes. A limpeza das cópias de trabalho e a gravação do diário ainda podem levar alguns segundos.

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
