# ANACONDA: arquitetura

ANACONDA apoia a revisão defensiva estática de código autorizado. Ele captura fontes Git, organiza o contexto para o provedor escolhido e registra observações para revisão humana.

O console conecta conversa em texto, planejamento offline, mapa de importações Python, focos de revisão e adaptadores Codex e Claude ao console. A persistência local permite retomar configurações de revisão, comparar citações em outro commit e exportar as decisões tomadas. O pacote inclui um corpus versionado para avaliações controladas.

## Componentes e responsabilidades

| Componente | Implementação atual e evolução |
| --- | --- |
| **Scope & Policy Engine** | O perfil guarda caminhos permitidos e negados por repositório e uma regra de envio. A CLI aplica essas regras e verifica a privacidade do lote antes de cada chamada. |
| **Research Orchestrator** | A CLI combina captura Git, planejamento por diretórios, seleção de contexto e rechecagem de citações. Registra arquivos selecionados e omissões. O console também apresenta um mapa estático parcial de importações Python. |
| **Conversa** | O catálogo em `commands.py` alimenta o despachante, a ajuda, a conclusão com Tab e as instruções do modelo. O console e `--prompt` usam `Conversation.ask` para selecionar fontes, aplicar o orçamento, enviar o turno e guardar a resposta concluída. |
| **Model Gateway** | `providers.py` oferece as mesmas chamadas para os dois clientes, e só ele envia prompts. `codex.py` usa o binário oficial com `codex exec`. `claude_code.py` usa o binário oficial com `claude -p` e eventos JSONL. Os clientes cuidam do login. A conversa pode exibir texto com identidade inconclusiva. Uma auditoria formal exige identidade observada e citações válidas. |
| **Hermes Review Ledger** | `ledger.py` persiste tentativas, auditorias e achados. `workflow.py` registra decisões. `investigations.py` associa ao caso a hipótese, o contrato, as revisões de contexto, os limites e a próxima ação. |
| **Revisão humana e divulgação** | A pessoa responsável avalia os achados, registra decisões e autoriza comunicações. A CLI registra estados e notas, mas não verifica a identidade do operador nem envia divulgações. |

O plano e a comparação são locais. Uma auditoria online requer autorização para enviar o contexto selecionado ao provedor. A prévia do console identifica o destino, o modelo, o foco, o commit e o prompt ordenado por SHA-256. A conferência final ocorre sob o bloqueio do perfil. Os adaptadores fazem revisão de texto estático.

## Reutilização de contexto e dependências

- A conversa mantém uma seleção Git em memória. A identidade inclui diretório escolhido, raiz, commit, escopo normalizado, perfil e regras de envio. O provedor, modelo, programa, foco e orçamento também vinculam o histórico e a autorização. A cada turno com fontes, o harness confere novamente o commit e a política dentro do bloqueio do perfil antes do envio.
- O prompt usa instruções estáveis, seguidas das fontes e das mensagens em ordem cronológica. No Codex, cada execução é efêmera e omite o bloco de ambiente que incluiria o diretório temporário. A CLI gera a chave de roteamento de cada execução. O reaproveitamento entre turnos depende do serviço. O Claude Code recebe texto em stdin e controla o cache no cliente e no serviço. Os adaptadores preservam os contadores que cada serviço devolve.
- O GitHub Actions só roda quando alguém o inicia manualmente. Ele constrói um wheel por revisão e registra seu SHA-256 em `wheel.json`. Linux, Windows e macOS 15 conferem esse hash e instalam o mesmo arquivo nas versões 3.12, 3.13 e 3.14 do Python. A suíte e os três comandos públicos rodam fora do checkout. A execução manual não guarda o wheel aprovado por 90 dias, porque o job `guardar` continua limitado às execuções automáticas.

## Fluxo atual de revisão estática

1. **Captura:** ler arquivos elegíveis do `HEAD` Git dentro do escopo informado. O registro identifica o commit e as omissões. Alterações não incluídas no commit ficam fora da captura.
2. O planejamento percorre a árvore de diretórios em largura e pontua cada grupo. A seleção considera primeiro conteúdo novo ou alterado, depois a pontuação e a ordem do diretório. Dentro do diretório, considera o número de outros arquivos do lote que importam cada módulo Python, depois o caminho. O mapa de `/arquitetura` usa o mesmo resolvedor estático de imports. Quando só uma parte do escopo cabe no pedido, `review_order.py` lê até 24 MiB localmente e define a ordem: conteúdo novo ou alterado, código com operações sensíveis (comandos, consultas, arquivos, rede, credenciais, memória), o restante do código, exemplos e terceiros, arquivos de build e marcação, testes e, por fim, arquivos quase vazios. Essas marcas são palavras do texto: indicam por onde começar, sem afirmar que há um defeito. Em um escopo maior que uma captura, um arquivo com possível segredo fica fora do lote automático e aparece nas omissões.
3. **Orçamento local:** `--budget-tokens` usa uma unidade para cada byte UTF-8 do prompt renderizado, incluindo instruções e JSON. Esse limite não mede tokens reais nem reserva resposta, janela adicional ou custo externo.
4. Cada observação recebida precisa citar um caminho, uma linha e um trecho presente nessa linha da captura. Até oito referências adicionais identificam o papel de outros trechos do mesmo commit. O verificador confere cada citação antes de gravar o relatório. Quando o trecho existe no arquivo e só o número da linha está errado, o ANACONDA corrige o número pelo texto, e as limitações do relatório dizem quantos mudaram. Uma citação de um trecho ausente do commit recusa o relatório inteiro.
5. **Comparação diferencial textual:** comparar citações registradas com uma nova captura do mesmo repositório e escopo. O resultado distingue `same_line`, `moved_line`, `evidence_changed`, `ambiguous` e `out_of_coverage`. A comparação não executa o código, não mede comportamento e não altera o estado do achado.
6. **Registro:** guardar auditoria, cobertura e observações no Ledger. O operador pode consultar o histórico e registrar transições com justificativa.

O inventário de metadados antecede a seleção de até 32 arquivos. O modo de configurações exige um arquivo literal ou o escopo `.github/workflows`. A revisão de contrato usa o corpo completo da função. O alvo, as linhas omitidas e os nomes externos acompanham o contexto experimental. O histórico de objetos Git ajuda a priorizar fontes ainda não submetidas. A inspeção de privacidade examina o texto selecionado e bloqueia o envio diante de indicadores reconhecidos. Formatos desconhecidos continuam dependendo da revisão do operador.

## Ciclo de evidências implementado

O operador pode selecionar alvos e configurações adicionais da investigação. `hypothesis.py` segue imports locais estáticos e registra dependências omitidas. O Ledger vincula a seleção ao commit e à política. Ao retomar um caso que mudou de revisão, o operador identifica a divergência e pode registrar uma nova base. O dossiê conserva o histórico, as citações, os recibos importados e as decisões sobre cada achado. [Operações do caso](investigacao.md)

Cada transição exige uma nota e fica no histórico com data e hora. O estado registra a declaração do operador e não verifica independentemente seu conteúdo:

- `HYPOTHESIS`: observação inicial, ainda sem conclusão.
- `UNDER_REVIEW`: hipótese em análise, com escopo e evidências identificados.
- `SUPPORTED`: operador registra que há suporte para a hipótese.
- `REJECTED`: operador registra a rejeição e seu motivo.
- `HUMAN_VERIFIED`: operador registra a verificação humana.
- `REPORTED`: operador registra que houve comunicação autorizada.
- `PATCHED`: operador registra que houve correção.

Transições permitidas:

| Estado | Próximo estado |
| --- | --- |
| `HYPOTHESIS` | `UNDER_REVIEW` |
| `UNDER_REVIEW` | `SUPPORTED` ou `REJECTED` |
| `SUPPORTED` | `HUMAN_VERIFIED` ou `UNDER_REVIEW` |
| `REJECTED` | `UNDER_REVIEW` |
| `HUMAN_VERIFIED` | `REPORTED` ou `PATCHED` |
| `REPORTED` | `PATCHED` |
| `PATCHED` | `UNDER_REVIEW` |

Uma correção pode ser registrada diretamente após `HUMAN_VERIFIED`. Para reabrir um achado em `PATCHED`, use `UNDER_REVIEW`. Não há transição direta de `PATCHED` para `REPORTED`.

## Focos de revisão

O operador seleciona um foco com `/skill NOME` ou `--skill NOME`. Cada foco acrescenta uma instrução fixa ao prompt e entra na reserva de bytes. O perfil registra a escolha no checkpoint e cada auditoria registra o foco que usou. A revisão geral é o padrão.

| Skill | Foco da instrução |
| --- | --- |
| `context-builder` | Organizar contexto autorizado, referências e omissões dentro do orçamento. |
| `threat-modeling` | Formular hipóteses defensivas sobre ativos, fronteiras e pressupostos. |
| `security-invariants` | Explicitar propriedades de segurança esperadas e suas evidências. |
| `code-review` | Examinar estaticamente o código selecionado e citar fontes. |
| `permission-audit` | Revisar decisões de autorização e escopo no código disponível. |
| `data-isolation` | Vincular identidade, decisão e recurso. Conferir o titular e um controle com outra identidade. |
| `path-validation` | Conferir representação do caminho, limite permitido, links e operação final na plataforma indicada. |
| `redirect-credentials` | Conferir a política de origem e os controles de encaminhamento com marcadores sintéticos. |
| `evidence-review` | Verificar vínculo, procedência e limites das evidências. |
| `false-positive-check` | Procurar explicações alternativas e informações que contrariem a hipótese. |
| `regression-review` | Comparar revisões e referências entre commits autorizados. |
| `responsible-disclosure` | Apoiar a preparação de comunicação sujeita à decisão humana. |

## Técnicas implementadas e candidatas

O motor AST da versão 1.2 compartilha a captura, política e identidades de achado com as auditorias assistidas. O armazenamento usa a implementação de `Store` e as transações do Hermes. As referências nativas do fluxo de revisão de PR do Hermes exigem `run_id`, escopo de PR e ator. Os vínculos do ANACONDA usam os IDs já existentes de auditoria local e preservam as decisões históricas. [Pipeline e contratos](investigacao.md) · [Classificação individual e ablações](tecnicas.md)

## Roadmap

| Versão | Situação e objetivo |
| --- | --- |
| **0.1** | Captura estática delimitada e gateway oficial Codex implementados. |
| **0.2** | Persistência e recuperação local de revisões implementadas. |
| **0.3** | Planejamento com orçamento em bytes, histórico de conteúdo, imports locais do lote e contagem de cobertura. |
| **0.4** | Revisão de evidências, comparação literal entre commits e decisões com histórico por achado. |
| **0.5** | Dez focos selecionáveis na CLI e no console, incluídos no planejamento e no registro da auditoria. |
| **0.6** | Adaptadores para a CLI do Codex e a API de mensagens do Claude, com destino explícito e validação comum. |
| **0.7** | Pontuação offline, corpus sintético versionado, exportação das entradas e conferência da identidade da referência. |
| **1.0** | Ciclo completo pelo console, da prévia do lote à decisão e exportação, com retomada de sessão e testes dos pacotes instaláveis. |
| **1.1** | Perguntas no console e na CLI, histórico com orçamento, reutilização de contexto Git, contadores de cache dos provedores e testes do wheel em seis ambientes. |
| **1.2** | Analisador AST local, cobertura ponderada, grafos de dependência e de evidências, fatias, espectros de teste, oráculo registrado e exportação SARIF. |
| **1.3** | Experimentos pareados por modelo, inventário OpenAI, corpora de desenvolvimento e avaliação, ablações e medição dos limites de captura. |
| **1.4** | Investigações persistentes, contexto entre módulos e configurações, citações múltiplas, recibos antes/depois, dossiê completo e avaliação pelo caminho normal de auditoria. Inclui `anaconda update`, busca local com referências, complexidade por função, controle de falhas repetidas e calibração offline. |

Os marcos agrupam as funcionalidades disponíveis na distribuição 1.4. A avaliação de desempenho em repositórios reais depende do corpus, dos modelos, das contas e dos critérios do estudo.

## Benchmark

O avaliador offline compara IDs de achados com referências rotuladas, calcula contagens, precisão e recall e exige os mesmos casos em todos os grupos. `anaconda --benchmark-cases` exporta os contratos e as fontes do corpus versionado. `anaconda --benchmark RESULTADOS_JSON` aceita respostas julgadas para esse corpus ou o formato independente com rótulos. O exemplo histórico em `benchmarks/synthetic.json` contém resultados inventados.

O protocolo pareia as duas condições por caso, modelo e repetição. O Claude Code pode fornecer identidade por resposta. O transporte Codex atual falha na verificação de capacidade antes de uma avaliação formal. [Desenho e resultados experimentais](experimentos.md)

O conjunto deve usar dados sintéticos ou repositórios explicitamente autorizados e incluir casos positivos e negativos com referência conhecida. Antes da avaliação, é preciso congelar o corpus e os critérios. Registrar possível contaminação por dados de treinamento, cobertura, recusas e avaliações incompletas. Avaliadores independentes e cegos para o grupo devem resolver discordâncias. Casos inconclusivos ficam fora do conjunto pontuado e são relatados à parte.

Para casos avaliáveis, **VP** são achados corretos, **FP** são achados incorretos e **FN** são problemas de referência não encontrados. Os IDs devem ser únicos por caso e os critérios de correspondência devem ser divulgados:

- **Precisão = VP / (VP + FP)**. Com `VP + FP = 0`, o avaliador retorna `null` para indicar valor não definido.
- **Recall = VP / (VP + FN)**. Com `VP + FN = 0`, o avaliador retorna `null` para indicar valor não definido.

Um relatório de comparação deve incluir contagens, cobertura, incerteza e custos por grupo, além das métricas agregadas.
