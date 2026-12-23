# ANACONDA

O ANACONDA permite conversar com Codex ou Claude e revisar um commit Git. No console, você pode buscar e ler arquivos, ver a complexidade de funções Python e pedir uma auditoria com citações verificadas. As auditorias e decisões ficam em SQLite, na pasta `.anaconda/` do diretório atual (na primeira gravação nessa pasta, o ANACONDA cria nela um `.gitignore` para que o histórico local não entre no Git; um `.gitignore` existente é mantido). O histórico da conversa fica em memória durante a sessão.

A versão 1.4.0 está em piloto para revisão assistida de Python. O ensaio com Claude Code cobre um defeito de cálculo, a correção e um controle negativo. [Resultados do piloto](docs/experimentos.md#execução-real-na-fixture-de-desconto)

Com o pacote instalado, estes comandos partem de um projeto Git com um commit.

```shell
anaconda analisar .
anaconda ajuda analisar
```

O primeiro comando analisa localmente o Python de `HEAD` e imprime o ID da análise. Digite `anaconda` para abrir o [console interativo](docs/anaconda.md#console-interativo). No prompt `◢•▼•◣ ›`, escreva uma pergunta ou um comando. A barra inicial é opcional no console. No shell, escreva o comando sem a barra.

Uma cobrinha desenha a linha de abertura. Enquanto você digita ou espera uma resposta, ela persegue um ponto dourado no prompt. Para usar o console sem animações, defina `ANACONDA_REDUCED_MOTION=1`.

## English command shortcuts

Run `anaconda help english` for a local reference or `anaconda help budget` for a single command. Use a slash in the console. Press Tab to complete commands and indexed paths. The existing Portuguese commands and messages stay available. The shell also accepts `--lens`, `--auto-lenses`, `--coverage` and `--tests` as equivalents of `--lente`, `--lentes-auto`, `--cobertura` and `--testes`.

```shell
anaconda analyze .
anaconda read src/shop.py:20
anaconda search callers:total
anaconda budget preview "How is total() calculated in src/shop.py?"
anaconda budget tokens "How is total() calculated in src/shop.py?"
```

In the console, `/budget preview TEXT` shows the serialized request size and selected locations without contacting a provider. Use `/budget tokens TEXT` to count the fitted prompt with a cached `cl100k_base` vocabulary. Without that vocabulary, the preview labels its estimate of one token per four UTF-8 bytes. The provider may use a different tokenizer. Use `/tokens` to see reported usage.

For [search locations](docs/context-search.md#localizações-para-scripts) in a script, use `anaconda --repo . --scope src --authorized --search calls:checkout --format compact` on an authorized scope. The single JSON line keeps the commit, paths, line numbers, visible links and coverage totals. Use `--format json` for source snippets and scores.

Use `/clear keep 2` to keep two complete turns and the current context. Use `/clear keep 0` to remove all turns while preserving the context. Use `/clear` to reset both.

Use `/ask TEXT` or `anaconda --prompt "TEXT"` for a question that starts with a command. These routes can contact the configured provider. Commands such as `/implement` and `/apply` keep the review and authorization requirements of their Portuguese equivalents.

## Começar no PowerShell

Use Python 3.12 a 3.14 e Git. Na raiz deste repositório, instale o projeto em um ambiente virtual e abra a sessão. A instalação inclui `prompt-toolkit` para o console interativo e o Hermes Review Ledger para persistência local.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\anaconda.exe
```

No Linux ou macOS, use `python3 -m venv .venv`, `.venv/bin/python -m pip install .` e `.venv/bin/anaconda`. Para conferir a instalação em qualquer plataforma, execute `anaconda --version` e `anaconda --doctor` com o ambiente virtual ativo. O plano offline precisa apenas da instalação local e de um repositório Git com um commit.

Para instalar diretamente do GitHub em um ambiente virtual ativo, use `python -m pip install "git+https://github.com/JoaoMarcos44/anaconda.git@main"`. Para manter uma instalação vinculada ao seu checkout, use `python -m pip install -e .` na instalação inicial.

Use `anaconda update` no terminal ou no console do ANACONDA para receber a revisão atual da `main` oficial. Confira o SHA impresso pelo comando. O número da versão pode continuar em `1.4.0` mesmo depois de uma correção. [Detalhes da atualização](docs/anaconda.md#atualizar-a-instalação)

```shell
anaconda update
anaconda --version
```

Os comandos da sessão também funcionam diretamente no shell. Use `anaconda ajuda ler` para ver a sintaxe de leitura e `anaconda ler src/main.py --repo .` para ler as linhas do commit. `anaconda daybreak status` consulta a seleção local. Para manter um ajuste ao continuar conversando, abra a sessão com o comando inicial, por exemplo `anaconda --console daybreak on`. No Git Bash, escreva o comando sem a barra (o Git Bash converte `/ajuda` em um caminho). Quando a saída do Git Bash não é um terminal (pipe ou arquivo), o texto sai em UTF-8 para preservar os acentos; JSON e SARIF não mudam, pois já são ASCII. Se você definiu `PYTHONIOENCODING`, ela prevalece. Em scripts, cada invocação avulsa devolve seu próprio código de saída. As opções como `anaconda --doctor` continuam fornecendo JSON.

Com o ambiente virtual ativo, basta digitar `anaconda`. Em um terminal TTY, o console mostra o contexto e uma barra com dicas, completa comandos e caminhos do índice com Tab e oferece histórico da sessão pelas setas. Fora de TTY ou com `TERM=dumb`, usa entrada simples. As setas recuperam até 64 comandos recentes. Comandos de leitura e análise, como `/analisar`, `/escopo`, `/ler` e `/investigar`, voltam com seus argumentos (até 120 caracteres); perguntas, `/buscar`, `/perguntar`, `/implementar`, `/decidir` e `/login` ficam fora dessa lista. Veja os atalhos com `/ajuda teclas`.

## Fazer uma pergunta

Digite uma pergunta e pressione Enter. O próximo turno pode fazer referência à resposta anterior. Comandos com barra são tratados pelo console.

```text
Como escolho o escopo de uma revisão?
E como vejo quais arquivos foram selecionados?
/cache
/sair
```

Para perguntar sobre seu código, use `/repo CAMINHO` e `/escopo CAMINHO`. A primeira pergunta mostra o commit, os arquivos selecionados e o destino para sua confirmação. Use `/contexto off` para voltar à conversa sem arquivos e `/limpar` para descartar o histórico e o cache local. Uma pergunta avulsa também funciona fora de um repositório.

```shell
anaconda perguntar "Como uso o comando /ler?" --format json
```

## Investigar bugs com regras locais

Escolha um repositório Git e o escopo Python. O motor percorre a AST do commit, planeja por cobertura dentro do limite de tamanho e registra os achados no Hermes Review Ledger.

```text
/repo C:\projetos\meu-projeto
/escopo src
/regras
/analisar 32000
/vinculos
/integridade
```

Para investigar uma linha, selecione o arquivo com `/escopo src/total.py` e use `/fatiar 17`. A próxima pergunta pode usar o excerto com a numeração original. A CLI também analisa offline com `anaconda --repo . --scope src --authorized --analyze`. [Guia de investigação, formatos e exemplos](docs/investigacao.md) · [Medições e classificação das técnicas](docs/tecnicas.md)

## Primeira revisão

No console, substitua o caminho pelo repositório que você quer revisar. O escopo pode ser um arquivo, uma pasta ou `.` para a raiz.

```text
/repo C:\projetos\meu-projeto
/escopo .
/indexar
/skill code-review
/plano
/privacidade
```

O Codex é o provedor padrão da conversa. A auditoria formal e o benchmark verificam primeiro se o transporte pode informar o modelo efetivo. O formato atual de `codex exec --json` encerra essa verificação antes de consumir uma chamada. O Claude Code admite auditoria formal quando a identidade observada e as citações conferem. O ANACONDA verifica o cliente nativo oficial antes de executá-lo. No console, selecione `/provedor codex` ou `/provedor claude-code` e `/modelo ID`. Uma avaliação sem confirmação do modelo efetivo fica inconclusiva. [Identidade, recibos e instalação dos clientes](docs/identidade.md) · [Claude Code](docs/claude-code.md)

Em um terminal remoto, use `/login dispositivo` ou `anaconda login dispositivo` e informe no navegador o código mostrado pelo Codex. [Login por dispositivo e regras de OAuth](docs/identidade.md#oauth-do-chatgpt-no-anaconda)

Para entrar com o ChatGPT, digite `/login entrar` no console ou `anaconda codex login` no shell. O Codex oficial abre o navegador quando precisa autenticar e reutiliza uma sessão já confirmada. `/login codex` e `anaconda codex login status` consultam a sessão. O comando `/login entrar` abre o login do Codex mesmo com o Claude Code selecionado. Para entrar com o Claude, use `claude auth login`.

`/daybreak` registra o programa solicitado. A habilitação da conta depende de confirmação do provedor. Para enviar literalmente uma mensagem que começa com um comando, use `anaconda --prompt "/ajuda"`.

Com um transporte de auditoria compatível, `/auditar` mostra o destino, o commit e os caminhos antes de pedir confirmação. Ao receber o relatório, use `/achados` para copiar o ID de um achado, `/estado ID_DO_ACHADO` para consultar as decisões possíveis (basta o ID curto, os 8 primeiros caracteres hexadecimais exibidos em `/achados`, com ou sem `finding_`; no terminal, `anaconda estado PREFIXO` também funciona) e `/decidir ID_DO_ACHADO UNDER_REVIEW sua justificativa` para registrar a análise. `/exportar` salva o Markdown e `/checkpoint` guarda o contexto para a próxima sessão.

Consulte `/tentativas` ou `anaconda --attempts` para identificar a seleção, o destino e o desfecho das últimas 100 tentativas de auditoria do perfil. Uma tentativa que ficou em `started` tem desfecho desconhecido. Cada relatório novo inclui uma raiz Merkle que você pode guardar em outro local para conferência.

Para acompanhar uma hipótese em várias sessões, crie um caso com `/caso-criar caso.json`. Use `/casos` para localizar o ID e `/caso ID` para recuperar as fontes, as lacunas e a próxima ação. `/caso-exportar dossie.md` reúne o histórico e as evidências de todas as auditorias vinculadas. [Exemplos de criação e retomada](docs/investigacao.md)

## Documentação

- [Guia de uso](docs/anaconda.md)
- [Guia do operador do auto-RSI](docs/auto-rsi.md)
- [Arquitetura e roadmap](docs/arquitetura-anaconda.md)
- [Simulador local de prioridade](docs/simulador-anaconda.html)
- [Comparação das propostas 2.0 com a versão inicial](docs/diagnostico-anaconda-2.md)

O pacote Python do Hermes Review Ledger fornece a persistência em SQLite. A instalação busca a revisão declarada em `pyproject.toml`. O Ledger tem repositório e ciclo de desenvolvimento próprios. [Hermes Review Ledger](https://github.com/JoaoMarcos44/hermes-review-ledger)

## Testes do projeto

Para medir falsos positivos e omissões usando casos positivos e controles negativos, execute `anaconda --benchmark benchmarks/controles-pareados.json` na raiz do checkout. A comparação é offline e usa dados sintéticos. O foco opcional `/skill paired-evidence` ajuda a conferir as evidências na conversa. [Como definir e comparar os pares](docs/anaconda.md#controles-pareados)

Para investigar regressões de contexto, execute o [Purple Team local](docs/purple-team.md). O conjunto padrão tem oito pares. Use `--suite all` para incluir regressões históricas, aliases, retornos, reexportações e mudanças nos nomes importados. Os exemplos são sintéticos e dispensam provedores.

Para conferir [qual função foi chamada antes de uma mudança de nome](docs/purple-scenarios.md#chamadas-antes-do-corpo-de-um-bloco), use o par `header-match`.

```sh
anaconda-experiment purple-team --suite headers --scenario header-match --format text
```

- Veja o [custo de cada par](docs/purple-team.md#custo-de-cada-par) com `--breakdown`. Use [`--format compact`](docs/purple-team.md#comparar-orçamentos-em-pouco-espaço) para localizar o orçamento aprovado de menor custo.
- Use [`--format html`](docs/purple-team.md#ler-o-relatório-sem-rede) para consultar a medição e as linhas selecionadas em uma página local. Com [`--from-report`](docs/purple-team.md#reabrir-uma-medição-salva), consulte um JSON original sem executar a busca.
- Guarde as posições com [`--keep-evidence`](docs/purple-team.md#investigar-um-par-da-medição-original). Abra um par com `--from-report run.json --inspect alias-switch` sem refazer os testes.
- Para [isolar as falhas salvas](docs/purple-team.md#isolar-falhas-de-uma-medição-salva) sem refazer o experimento, use `--from-report run.json --failed-only` com uma medição que guardou as evidências.
- Para [medir de novo](docs/purple-team.md#medir-de-novo-os-mesmos-pares), use `--repeat run.json`. Acrescente `--failed-only` para repetir só os pares que falharam.

```sh
anaconda-experiment purple-team --list --format text
anaconda-experiment purple-team --baseline benchmarks/purple-team-5de9aa7.json --strict
anaconda-experiment purple-team --scenario two-callers --count-tokens --format text
anaconda-experiment purple-team --suite regressions --baseline benchmarks/purple-team-04f459c.json --strict
anaconda-experiment purple-team --suite aliases --baseline benchmarks/purple-team-1c4574c.json --strict
anaconda-experiment purple-team --suite imports --baseline benchmarks/purple-team-65c2652.json --breakdown --strict
anaconda-experiment purple-team --repeat benchmarks/purple-team-448ae0f.json --baseline benchmarks/purple-team-448ae0f.json --strict --format text
anaconda-experiment purple-team --suite branches --scenario branch-copy --format text
anaconda-experiment purple-team --suite chains --baseline benchmarks/purple-team-7d1de9a.json --breakdown --strict
anaconda-experiment purple-team --suite labels --baseline benchmarks/purple-team-498584c.json --strict
anaconda-experiment purple-team --suite exports --baseline benchmarks/purple-team-84dbee7.json --strict
anaconda-experiment purple-team --suite facades --scenario facade-load --format text
anaconda-experiment purple-team --suite lifetime --baseline benchmarks/purple-team-2e0db54.json --breakdown --strict
anaconda-experiment purple-team --suite locals --baseline benchmarks/purple-team-6cd5721.json --breakdown --strict
anaconda-experiment purple-team --suite spacing --baseline benchmarks/purple-team-cec3587.json --breakdown --strict
anaconda-experiment purple-team --repeat benchmarks/purple-team-17e5348.json --failed-only --strict
anaconda-experiment purple-team --suite all --strict --count-tokens --format text
```

A versão 1.3 inclui um experimento reproduzível com seis casos de desenvolvimento e dez casos de avaliação. Para consultar todos os modelos inventariados, ver o tamanho da comparação e medir os componentes localmente, use os comandos abaixo.

```shell
anaconda-experiment catalog
anaconda-experiment plan --split evaluation --repetitions 3
anaconda-experiment plan --split controls --claude-model ID_EXATO --model ID_EXATO --repetitions 1
anaconda-experiment offline
anaconda-experiment context-check
anaconda-experiment context-check --suite bindings --count-tokens
anaconda-experiment context-check --suite order --summary
anaconda-experiment context-check --suite order --pair reassignment
```

Para investigar uma omissão, [repita o par com o mesmo orçamento](docs/experimentos.md#como-repetir-um-par-e-localizar-uma-omissão) e compare as relações encontradas com as linhas da prévia.

A execução com modelos é explícita e registra cada tentativa em um diário local. A primeira chamada real ao Sol recebeu uma recusa de autenticação. A comparação de qualidade entre modelos continua sem resultados. [Protocolo e resultados da versão 1.3](docs/experimentos.md)

```powershell
.\.venv\Scripts\python.exe -m pip install ".[test]"
.\.venv\Scripts\python.exe -m pytest -q
```

### Lotes locais em Linux

Para os testes que executam patches revisados e para o [auto-RSI](docs/auto-rsi.md), instale também o pacote de sistema `bubblewrap`. O executável `/usr/bin/bwrap` precisa de permissão para criar namespaces de usuário, rede, montagem e processos. Se a máquina bloquear essa operação, a execução do patch é interrompida. A leitura de código e a preparação de propostas continuam disponíveis.

Em um checkout confiável com as dependências já instaladas, o [executor opcional](tools/run_local_tests.py) roda de um a quatro módulos por vez em um único processo de teste. Ele usa `/proc` e a função de subreaper do Linux para recolher os descendentes que perderam o processo pai. A saída do pytest e o progresso vão para stderr. A saída padrão contém o relatório JSON.

```sh
python tools/run_local_tests.py --batch-size 2 test_sandbox_git.py test_anaconda_snapshot.py
python tools/run_local_tests.py --installed --batch-size 4 --timeout 900 > batches.json
```

Sem nomes de arquivos, o executor percorre `tests/test_*.py` em ordem. Use `--installed` com o Python que já contém a wheel para testar fora do checkout. Sem essa opção, ele verifica a origem do pacote na árvore local. A trava impede duas cópias deste executor no mesmo checkout. Uma chamada direta a pytest não participa da trava.

O prazo padrão é de 900 segundos por lote, incluindo os descendentes. Um erro, cancelamento, prazo esgotado, descendente adotado ou novo zumbi observado sob o PID 1 interrompe a sequência e resulta em código 1. No cancelamento ou prazo esgotado, o executor sinaliza somente filhos diretos confirmados pelo sistema, incluindo os que ele próprio adotou. O relatório traz até 16 exemplos por lote com identidade do processo, grupo, sessão e estado de saída, sem os argumentos da linha de comando. Esses dados permitem correlacionar eventos. O pai original de um processo já adotado pode ser desconhecido.

Os picos de memória e tarefas dependem da disponibilidade das métricas do cgroup v2 e incluem outros processos do grupo. A contagem de zumbis sob o PID 1 também pode incluir outros programas. O executor deixa os registros preexistentes e o PID 1 intactos.

Consulte as [mudanças de nomes na API Python](docs/python-names.md) para atualizar scripts que importam módulos internos.
