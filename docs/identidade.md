# Identidade, evidências e termos dos clientes nativos

Uma auditoria online do ANACONDA só produz achados quando o binário nativo verificado informa o mesmo ID de modelo que o operador solicitou e as citações coincidem com o commit selecionado. Uma conversa pode exibir texto com a indicação de identidade inconclusiva. O motor estático offline usa a procedência das regras e do commit e continua independente de login e de modelos.

## Instalação e autorização

| Destino | Instalação verificada pelo operador | Login e metadados |
| --- | --- | --- |
| `codex` | Instale a distribuição nativa oficial. No Windows, o ANACONDA reconhece os SHA-256 dos executáveis x86-64 e ARM64 das versões 0.174.0, [0.177.4](https://github.com/openai/codex/releases/tag/rust-v0.177.4), [0.179.0](https://github.com/openai/codex/releases/tag/rust-v0.179.0) e [0.180.0](https://github.com/openai/codex/releases/tag/rust-v0.180.0). Para outro binário, confira a distribuição e configure o SHA-256 do **executável extraído** em `ANACONDA_CODEX_SHA256`. Um valor explícito tem precedência. | Use `/login entrar` no console ou `anaconda codex login` no shell. O cliente oficial abre o navegador quando é preciso entrar. O ANACONDA consulta `codex login status` para confirmar a sessão ChatGPT. |
| `claude-code` | Instale o cliente nativo 2.1.285 ou superior e configure `ANACONDA_CLAUDE_CODE_SHA256` com o valor do manifesto oficial cuja assinatura você verificou. | Use `claude auth login` e `claude auth status` diretamente no cliente. O diagnóstico `anaconda login claude-code` exibe versão, hash, modalidade e compatibilidade observadas. O uso pessoal exige confirmação da rota e do plano. |

O login, o diagnóstico e a conversa com Codex usam o mesmo perfil do cliente oficial, inclusive quando o operador configura `CODEX_HOME`. O adaptador inicia os subprocessos com as configurações de plataforma, navegador e rede necessárias ao cliente. As variáveis de chave e endpoint do shell, como `OPENAI_API_KEY` e `OPENAI_BASE_URL`, ficam fora desse ambiente. O Codex cuida da autorização no navegador, do retorno OAuth e do armazenamento da sessão. O subprocesso da conversa usa o tier padrão e desativa hooks, descoberta de instruções do projeto e inclusão do catálogo de skills. [Autenticação oficial do Codex](https://developers.openai.com/codex/auth/) · [Executáveis oficiais da versão 0.174.0](https://github.com/openai/codex/releases/tag/rust-v0.174.0)

Os dois adaptadores conferem o formato nativo e o SHA-256 do executável. Para configurar um checksum verificado no PowerShell, use `$env:ANACONDA_CODEX_SHA256 = '<sha256>'`. Em Linux e macOS, use `export ANACONDA_CODEX_SHA256='<sha256>'`. Com o Claude Code, use a variável correspondente. [Distribuições do Codex](https://github.com/openai/codex/releases) · [Verificação do Claude Code](https://code.claude.com/docs/en/setup) · [Autenticação do Claude Code](https://code.claude.com/docs/en/authentication)

## O que o recibo comprova

No Claude Code, o adaptador compara o modelo das mensagens do assistente e do mapa final de uso por modelo, quando informados. As mensagens precisam pertencer ao turno principal. Quando a última mensagem tem um único bloco textual, o texto precisa coincidir com o resultado final. Para atribuir o resultado apenas pelo modelo da mensagem, o adaptador exige essa coincidência. A seleção inicial é conferida e não constitui confirmação de atendimento. No protocolo JSONL público de `codex exec` consultado na versão 0.174.0, `thread.started` contém o ID da sessão e `turn.completed` contém consumo. Falta um campo de modelo efetivo nesse protocolo. A verificação de capacidade interrompe auditorias e ensaios Codex antes do envio. Na CLI de auditoria, o recibo pode registrar `phase=preflight` e `provider_calls=0`. Na conversa, o texto e o consumo podem ser preservados com identidade inconclusiva. A seleção de modelo de uma sessão, inclusive em interfaces de configuração, não atesta a resposta individual. Texto escrito pelo modelo, `--model`, o catálogo e o login local não atestam a identidade. Daybreak, CVP e Mythos exigem confirmação independente do provedor. [Esquema oficial do Codex](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/exec/src/exec_events.rs) · [Saída não interativa do Claude Code](https://code.claude.com/docs/en/headless)

O Hermes mantém o modelo solicitado, o ID observado, a invocação local, o ID da sessão do provedor quando disponível, o checksum do binário, digests de configuração, prompt e resposta, duração e uso informado. Uma configuração administrativa pode limitar o destino ou as ferramentas. O adaptador conserva essas regras e encerra o envio diante de uma recusa. O estado de execução e a avaliação são distintos. Falhas de autenticação, autorização, permissão de ferramenta, ferramenta inesperada, infraestrutura, limite de uso, interrupção, resposta incompleta e recusa de segurança têm categorias próprias. Uma recusa ou divergência de identidade não cria relatório de achados nem entra na pontuação como um caso negativo.

Use `anaconda --attempts` para consultar os desfechos no perfil. Nos relatórios aceitos, `--claims AUDIT_ID` vincula cada citação à ocorrência da auditoria e ao recibo. O selo Merkle abrange os metadados, o commit e as evidências. A leitura dos recibos atuais também confere um selo vinculado à tentativa, à seleção e ao destino. Os digests permitem conferir alterações com uma cópia independente da raiz. O campo de provedor identifica a CLI usada. O administrador pode configurar o destino permitido para o Claude Code. A identidade do modelo é uma observação do cliente oficial. Não há assinatura remota do provedor atestando o modelo. Os registros históricos conservam os campos originais e não recebem confirmação retroativa.

## Benchmarks

Cada diário é exclusivo de uma execução. O modo `live` identifica o caminho das CLIs oficiais, `synthetic_transport` identifica um transporte de teste fornecido localmente e `offline_import` identifica a pontuação de um arquivo importado. Cada tentativa registra o conjunto de dados, commit sintético, configuração, braço, repetição, provedor, modelo, sessão e digest da resposta, conforme disponível. O agregador confere os selos e a identidade e rejeita linhas de outra execução, outro provedor, outro conjunto ou uma repetição duplicada. Ensaios sem todos os pares válidos ficam sem métricas comparativas. Após recusa de segurança ou rejeição de autenticação ou autorização, a execução termina. Não há troca automática de modelo ou provedor. Confira um diário concluído em outra sessão com `anaconda-experiment verify ensaio.jsonl`. Para conferir uma raiz que você guardou separadamente, use `anaconda-experiment verify ensaio.jsonl --expected-root SHA256`. A verificação cobre o manifesto, os contextos, as tentativas e o resumo e recalcula as comparações localmente. [Protocolo e corpus](experimentos.md)

## Uso pessoal e distribuição

### OAuth do ChatGPT no ANACONDA

No uso local, o titular entra pelo cliente oficial com `anaconda codex login`
ou `anaconda login dispositivo`. O Codex gerencia a autorização OAuth e o perfil.
O ANACONDA consulta o estado pelo comando oficial e usa esse perfil para a
conversa local. Para rotinas programáticas como CI, a OpenAI orienta usar
autenticação por chave de API. [Autenticação do Codex](https://developers.openai.com/codex/auth/)

Com a sessão ChatGPT confirmada, `anaconda modelos` consulta o catálogo visível por meio de `codex debug models` no cliente verificado. O cliente pode consultar a rede ou reaproveitar o cache. O ANACONDA mantém apenas os identificadores selecionáveis e os níveis de raciocínio informados. A consulta não envia uma pergunta nem lê credenciais diretamente. O catálogo pode variar com a conta, o plano e a versão do cliente.

Use `anaconda --console modelos` e selecione `/modelo 1` na mesma sessão. Para iniciar outra sessão com uma escolha explícita, substitua `ID` em `anaconda --console --model ID` por um identificador da lista. O número da linha vale apenas para a lista atual. Uma mudança de provedor, um novo login ou a retomada de um checkpoint exige nova consulta para usar números.

Em scripts, `anaconda --models --format json` devolve `models` com `id`, `reasoning_efforts` e `default_reasoning_effort`. O campo `access_verified` permanece `false` porque a listagem não testa inferência. O recibo da resposta continua sendo a referência para verificar a identidade do modelo.

### Esforço de raciocínio

No console, use `/modelos` e escolha `/modelo gpt-6.3-astra persistent`. Também funciona `/modelo N persistent` quando `N` corresponde ao GPT‑6.3 Astra na lista atual. Para mudar só o esforço, use `/esforco high` ou `/effort high`. A conversa é mantida. `/esforco auto` remove a escolha explícita. No terminal interativo, concluir o login no mesmo modelo preserva o esforço. Se o login falhar e você entrar pelo cliente oficial, a próxima pergunta (inclusive privada) ou solicitação de patch usa o nível pendente. Ele volta a ficar ativo quando o provedor responde. Cancelar ou falhar no envio preserva a escolha pendente. Uma nova escolha explícita tem prioridade. Cada provedor mantém suas preferências separadamente. Ao retomar um checkpoint, o console procura o esforço salvo para o modelo retomado.

```shell
anaconda --console --model gpt-6.3-astra --effort persistent
```

O catálogo consultado em 23 de dezembro de 2026 com o Codex CLI 0.179.0 anunciou `low`, `medium` (padrão), `high`, `xhigh`, `max`, `ultra` e `persistent` para `gpt-6.3-astra`. O ANACONDA reserva `persistent` exclusivamente para esse ID. Consulte a lista da sua conta antes de escolher o nível. O cliente pode aplicar outra configuração quando nenhum esforço é solicitado.

`--effort` e `--esforco` funcionam em perguntas, no console e nos pedidos de `criar`, `implementar` e `rsi ciclo` com Codex. A prévia é local. Antes de enviar uma solicitação com nível explícito, o ANACONDA verifica a sessão e o catálogo no mesmo cliente oficial. Se o par não estiver listado, interrompe o envio sem escolher outro modelo ou esforço.

O cliente recebe `-c 'model_reasoning_effort="persistent"'` em `codex exec`. O recibo de uma proposta registra `requested_reasoning_effort` quando solicitado. Essa informação descreve o pedido. O fluxo JSONL do cliente não comprova qual modelo ou esforço efetivamente atendeu a chamada.

O nível `persistent` pode consumir mais tokens. O limite local de espera por solicitação passa de 180 segundos para até 24 horas, respeitando o prazo restante do ciclo RSI. Ctrl+C interrompe a espera. O processo continua efêmero, com as mesmas permissões e confirmações.

Referências da OpenAI consultadas em 23 de dezembro de 2026 — [trabalhos longos](https://learn.chatgpt.com/docs/long-running-work), [configuração do Codex](https://learn.chatgpt.com/docs/config-file/config-reference), [execução não interativa](https://learn.chatgpt.com/docs/non-interactive-mode) e [níveis no cliente 0.179.0](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/protocol/src/openai_models.rs).

### Acesso e distribuição

A OpenAI também documenta **Sign in with ChatGPT** para que projetos de código
aberto e apps pessoais executados localmente obtenham seu próprio consentimento
OAuth para chamadas elegíveis da Responses API. O acesso depende do plano, do
workspace e das permissões concedidas pelo usuário. Para oferecer esse uso do
plano em um produto pago ou hospedado remotamente, a OpenAI orienta solicitar
acesso. A autenticação do Codex App Server tem regras próprias para aplicações
locais ou de código aberto e a OpenAI recomenda migrar essas integrações.
Documentação conferida em 13 de dezembro de 2026.
[Quickstart oficial](https://developers.openai.com/siwc/quickstart) · [OAuth para código aberto](https://developers.openai.com/siwc/token-sharing-open-source) · [Regras do Codex App Server](https://developers.openai.com/codex/app-server/#auth-endpoints)

O operador local autentica-se em sua própria conta e usa os recursos habilitados para o seu plano. Para o Codex, a licença do software cliente é Apache-2.0. Os termos do serviço continuam aplicáveis ao acesso a modelos. Os termos pessoais da OpenAI vedam compartilhar credenciais ou disponibilizar a conta para terceiros. Organizações devem observar o contrato de serviços aplicável e as condições de uso das contas de seus usuários. O projeto distribui apenas o adaptador. Instalar o ANACONDA não distribui uma assinatura nem concede a terceiros acesso aos modelos. [Licença do cliente Codex](https://github.com/openai/codex/blob/main/LICENSE) · [Termos de uso da OpenAI](https://openai.com/policies/terms-of-use/) · [Contrato de serviços da OpenAI](https://openai.com/policies/services-agreement/)

No Claude Code, o titular pode entrar no binário oficial não modificado. Um serviço que o hospede deve preservar as opções nativas de autenticação e observar os termos comerciais aplicáveis. A Anthropic proíbe intermediar credenciais ou revender o uso das contas dos usuários. Para produtos que oferecem capacidades de Claude a terceiros por meio de uma interface própria, consulte as disposições comerciais para API ou nuvem suportada. A distribuição deste adaptador local não cria esse serviço. [Conformidade do Claude Code](https://code.claude.com/docs/en/legal-and-compliance) · [Termos de consumidor da Anthropic](https://www.anthropic.com/legal/consumer-terms) · [Termos comerciais](https://www.anthropic.com/legal/commercial-terms)

Fontes consultadas em 7 de dezembro de 2026. Os testes desta integração usam eventos e processos sintéticos. Um teste de conta real exige aprovação do operador.
