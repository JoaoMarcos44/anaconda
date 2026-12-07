# Claude Code no ANACONDA

O provedor opcional `claude-code` envia texto para o binário nativo que o operador instalou. Funciona na CLI e no console em Windows, macOS e Linux. O pacote ANACONDA não distribui o executável da Anthropic. `--provider codex` continua sendo o padrão. Os relatórios históricos do antigo transporte HTTP mantêm seu rótulo de origem.

## Preparar a instalação

1. Instale o Claude Code nativo oficial, versão 2.1.285 ou posterior. O executável deve estar em um diretório confiável do PATH fora do checkout. A versão mínima fornece os controles de interrupção de troca de modelo usados nesta integração. [Instalação nativa e verificação do binário](https://code.claude.com/docs/en/setup) · [Controles da CLI](https://code.claude.com/docs/en/env-vars)
2. Siga o procedimento da Anthropic para verificar a assinatura GPG do manifesto da versão e a impressão digital da chave. Copie o valor de `platforms.<plataforma>.checksum` do manifesto assinado para `ANACONDA_CLAUDE_CODE_SHA256`. No PowerShell use `$env:ANACONDA_CLAUDE_CODE_SHA256 = '<64 caracteres hexadecimais>'`. Em Linux e macOS use `export ANACONDA_CLAUDE_CODE_SHA256='<64 caracteres hexadecimais>'`. O ANACONDA resolve o destino do link de instalação, confere o formato nativo e calcula o SHA-256 antes de iniciar a CLI. Repita a verificação do manifesto quando o binário for atualizado. O diretório de instalação e o PATH devem permanecer sob controle do operador durante a execução. [Manifestos e assinaturas oficiais](https://code.claude.com/docs/en/setup)
3. Entre com `claude auth login`. Use `anaconda login claude-code` para consultar versão, SHA-256, modalidade e compatibilidade antes de enviar uma pergunta. O adaptador lê até 32 KiB do JSON de `claude auth status`. Somente o método, o provedor e o plano reconhecidos podem entrar no recibo. Endereços de e-mail, identificadores de conta, caminhos e diagnóstico bruto ficam fora do Ledger. [Autenticação oficial](https://code.claude.com/docs/en/authentication) · [Contrato de auth status](https://code.claude.com/docs/en/cli-reference)
4. Consulte `/model` na CLI oficial e escolha o ID exato de um modelo habilitado para a sua conta e organização. O exemplo abaixo usa `claude-sonnet-4-6`. A presença de um ID no comando ou no console do ANACONDA não comprova acesso. CVP e Mythos exigem confirmação independente do provedor. `anaconda --doctor` mostra se encontrou o executável e se o checksum foi configurado. O diagnóstico não inicia o Claude Code. [Seleção e restrições de modelos](https://code.claude.com/docs/en/model-config)

O padrão `ANACONDA_CLAUDE_AUTH_MODE=subscription` exige login positivo, a modalidade `claude.ai`, o provedor `firstParty` e um plano pessoal reconhecido informados pelo cliente (Pro, Max ou Ultra). A ausência do plano, uma rota externa ou a presença de uma variável de chave, token ou redirecionamento reconhecida impede o envio nessa modalidade. O cliente pode omitir o plano em certas versões. O diagnóstico exibe `auth_route_compatible` para que o operador possa conferir sua instalação. A detecção de substituições examina apenas os nomes das variáveis no ambiente.

Para uma conta comercial, um operador que queira explicitamente usar a autenticação e a cobrança configuradas na CLI oficial pode escolher `ANACONDA_CLAUDE_AUTH_MODE=client`. Essa opção vale apenas para o Claude Code. Em modo não interativo, uma chave de API presente pode ter precedência sobre a assinatura. [Modalidades e precedência](https://code.claude.com/docs/en/authentication) · [Referência do Claude Code](https://code.claude.com/docs/en/cli-reference)

## Revisar um commit

Para inspecionar o destino, o commit e os arquivos selecionados localmente, execute uma prévia.

```shell
anaconda --repo . --scope src --provider claude-code --model claude-sonnet-4-6 --authorized --privacy
```

Para efetivamente enviar esse lote, copie o `selection_id` da prévia para o comando abaixo. A autorização vale para o escopo, modelo e seleção informados. Uma mudança no commit, destino ou prompt invalida o identificador. A política do repositório e a verificação de privacidade continuam valendo.

```shell
anaconda --repo . --scope src --provider claude-code --model claude-sonnet-4-6 --authorized --expect-selection SHA256_DA_PREVIA
```

No console, use `/provedor claude-code`, `/modelo ID`, `/repo CAMINHO`, `/escopo src` e `/privacidade`. Ao executar `/auditar`, confira o destino e confirme o envio. Uma pergunta avulsa por `--prompt` também exige `--authorized`, inclusive para texto colado. No console, a conversa com fontes pede autorização para o conjunto exibido e reaproveita essa autorização enquanto o contexto estiver vinculado à mesma seleção. O histórico textual da conversa fica em memória. `/limpar` o descarta.

A análise estática continua disponível sem binário, login ou acesso à rede.

```shell
anaconda --repo . --scope src --authorized --analyze
```

## Execução e recibos do Hermes

O adaptador usa o modo documentado `claude -p`, stdin textual e JSON por linha em stdout. Ele abre um diretório de trabalho temporário vazio, desativa as ferramentas da revisão e usa uma configuração MCP vazia. O lote não aparece nos argumentos do processo. Cada chamada aceita um turno, até 180 segundos, 10.000.000 bytes de entrada, 2 MiB no fluxo de eventos e 256 KiB na resposta final. O orçamento e os limites de captura do repositório continuam se aplicando. O diretório temporário deve ficar fora de um checkout Git. Personalizações e hooks do operador ou da organização que a CLI carregar continuam sujeitos às políticas da instalação oficial. Ctrl+C ou o fim do prazo encerra a árvore de processos local. No Windows, a limpeza aguarda até cinco segundos pela confirmação de saída dos processos antes de liberar o diretório temporário. O ANACONDA não retenta nem escolhe outro modelo ou provedor. Uma recusa, uma falha de autenticação ou permissão, ou um modelo divergente informado pelo binário encerra a revisão. As políticas de conta, o roteamento e as configurações gerenciadas continuam sob controle do Claude Code. O modo sem persistência de sessão não altera as políticas de retenção ou telemetria do provedor. [Execução não interativa](https://code.claude.com/docs/en/headless) · [Referência da CLI](https://code.claude.com/docs/en/cli-reference) · [Uso de dados](https://code.claude.com/docs/en/data-usage)

O fluxo reconhece `model_refusal_no_fallback` e `model_refusal_fallback`. Qualquer um deles encerra a leitura na primeira recusa. Pedidos de ferramenta, permissões negadas, recusa de conteúdo, limite de uso e interrupção têm desfechos distintos. Com `--include-hook-events`, o recibo pode registrar contagens de eventos de hook, modo de permissão e número de skills, plugins e servidores MCP informados na inicialização. Esses dados descrevem o que a CLI expôs na execução. A ausência de um evento deixa a atividade desconhecida. [Eventos do Claude Code](https://code.claude.com/docs/en/headless) · [Referência da CLI](https://code.claude.com/docs/en/cli-reference)

O Hermes cria uma tentativa antes de iniciar o provedor. Um relatório aceito vincula o identificador da tentativa ao commit, escopo, seleção, blobs Git, citações literais e selo de integridade. O campo `model` contém o ID solicitado. Em `provider_execution`, `reported_model` contém o ID observado nas mensagens ou no uso por modelo, `elapsed_ms` mede a duração local e `outcome` registra o desfecho. A falta de um modelo efetivo verificável deixa a auditoria inconclusiva e impede a criação de achados. A versão e o checksum do binário e os tempos da CLI acompanham o recibo quando disponíveis. `provider_usage` traz os contadores informados de entrada, saída e cache. Quando o único uso disponível vem de uma mensagem parcial, `usage_source` indica `assistant_message`. `result` identifica os contadores finais. Um valor ausente é desconhecido, inclusive se o processo foi interrompido após começar a solicitação. `estimated_cost_usd`, quando fornecido, é a estimativa do Claude Code. A cobrança e os limites da assinatura dependem da conta. [Contabilização oficial de uso e custo](https://code.claude.com/docs/en/agent-sdk/cost-tracking)

Use `anaconda --attempts` para consultar tentativas e recusas do perfil local. Cada pergunta enviada ao Claude Code com autorização do operador gera um recibo de execução de tipo `conversation`, com ID e, quando aplicável, commit e digest das fontes. Perguntas, respostas e trechos de código ficam fora desse recibo. Use `anaconda --report AUDIT_ID` para recuperar o relatório de uma auditoria. Uma resposta inválida ou uma citação que não corresponde à linha do commit impede a criação do relatório. Diagnósticos brutos, conversas e credenciais ficam fora do diário de tentativas. Um encerramento abrupto do processo do ANACONDA pode deixar uma tentativa em `started`.

## Uso pessoal, API e distribuição

| Uso | Autenticação, cobrança e responsabilidades |
| --- | --- |
| Operador local com assinatura | O titular entra diretamente no Claude Code oficial e utiliza os modelos e a cota disponíveis. Os termos de consumidor cobrem planos individuais aplicáveis. Team e Enterprise seguem os termos comerciais aplicáveis à organização. |
| Conta de API ou provedor de nuvem | A conta, os métodos nativos habilitados, as políticas e a cobrança da API ou da nuvem são próprios. O ANACONDA delega ao cliente oficial os métodos habilitados pelo operador e pela organização. Uma assinatura pessoal e uma conta de API têm cobrança distinta. |
| Distribuição a terceiros | Distribuir este adaptador local não concede licença para redistribuir o binário, compartilhar assinaturas ou revender uso. Cada operador instala a CLI e entra no binário oficial com sua própria conta. Para um produto que oferece capacidades de Claude programaticamente a terceiros, a Anthropic orienta utilizar a API ou um provedor de nuvem suportado e aplicar os termos comerciais. Uma plataforma que hospeda o binário oficial também deve preservar as opções de autenticação e cumprir os requisitos de hospedagem da Anthropic. O adaptador não oferece login Claude.ai nem funciona como intermediário de credenciais ou cobrança. |

Documentação e termos consultados em 7 de dezembro de 2026. Consulte a versão aplicável ao seu plano e à forma de distribuição. [Conformidade do Claude Code](https://code.claude.com/docs/en/legal-and-compliance) · [Termos de consumidor](https://www.anthropic.com/legal/consumer-terms) · [Termos comerciais](https://www.anthropic.com/legal/commercial-terms)

Para um teste real aprovado na conta, o operador pode usar a CLI instalada com uma pergunta sintética sem repositório. Confira `provider_execution.cli_version`, `auth_method`, `reported_model`, `evaluation_status` e os contadores devolvidos no JSON.

```shell
anaconda login claude-code
anaconda perguntar "Qual é a soma de 2 e 3?" --provider claude-code --model ID_EXATO --authorized --format json
```

Os testes automatizados usam eventos e processos sintéticos. Acesso a um modelo e comportamento real da conta exigem um teste distinto, aprovado pelo operador.
