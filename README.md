# ANACONDA

ANACONDA is a terminal assistant for software engineering and defensive code review. Run `anaconda` in a Git checkout or start in your home directory and name the repository in your request. Use **`/effort`** to choose a Codex model and reasoning level, **`/skill`** to choose a review focus, or **`/help`** to browse commands.

To start from a checkout, use Python 3.12–3.14 and Git. Create a virtual environment outside the project you want to inspect. Run `python -m pip install .` for the console with TypeScript, JavaScript, Go, Rust and Java context selection. Use `python -m pip install ".[forensics]"` for additional language parsers.

Run **`anaconda effort`** to choose a model and reasoning level from your terminal. Run **`anaconda skill`** to open the skills menu, **`anaconda --format text skill`** to print the tutorial, or **`anaconda --console --skill code-review`** to start with code review selected.

## Skills and context

| Command | What it does |
| --- | --- |
| **`/skill`** | Choose from 13 review skills, each with a short explanation. |
| **`/help skills`** | Read the full tutorial, including examples and shortcuts. |
| **`/help code-review`** | Read the complete guidance before selecting a focus. |
| **`/code-review`** | Activate code review for subsequent questions. Equivalent to `/skill code-review`. |
| **`/skill off`** | Return to general assistance. Changing the focus starts a new chat. |
| **`/provider`** | Check chat and formal review support. See `/help audit` for model identity requirements. |
| **`/private`** | Ask a single hidden question, isolated from the chat and Git. |
| **`/models`** | List Codex models and reasoning levels. Type a number and press Enter to select a model. |
| **`/effort`** | Choose a model, then compare its available reasoning levels. |
| **`/help effort`** | Check the requirements for `persistent` and how to restore the default. |
| **`/context-window`** | Inspect the local byte budget, token estimate and any window sizes reported by `/models`. |
| **`/compact preview`** | Measure potential savings without changing history. |
| **`/compact`** | Keep the latest turn intact and replace older turns with short local excerpts. |

The status bar shows the share of the local byte budget in use. Its token estimate uses four UTF-8 bytes per token. Use `/compact keep 2` to preserve two full turns or `/compact keep 0` to include the latest turn in compaction. Excerpts can lose details. These local commands do not send the chat to a provider.

Use **`/help keys`** for keyboard shortcuts and accessibility settings. In the shell, **`anaconda --help`** lists flags and examples.

[Full skill tutorial and context guide](docs/skills.md)

## Encrypt a local profile

Encryption is opt-in. To create an encrypted profile or convert the current project's `.anaconda` folder, close the other windows using it and **back up the whole folder to protected storage**. Run this in the project directory.

```sh
anaconda --encrypt-profile
```

Check the displayed folder. Confirm and enter a unique passphrase of at least 15 characters twice. The terminal hides both entries. Store it in a password manager. **There is no password reset or recovery key.** For a different profile, add `--ledger-dir PATH` to this command and to subsequent commands. Use an interactive terminal. Never put the passphrase in a command, prompt, file, environment variable or pipe.

The next command that opens the profile asks for its passphrase. The console asks once per session. Commands such as `anaconda --help` stay available without it. Run `anaconda rsi status` to verify the journal.

SQLCipher 4 protects the Ledger database and RSI journal with AES-256-CBC, HMAC-SHA512 per page and PBKDF2-HMAC-SHA512 with 256,000 iterations and a random database salt. Conversion verifies the encrypted copy before replacing the original. The RSI chain moves from `rsi/diario.jsonl` into the database. Keep `.anaconda-sqlcipher` with the database when backing up or moving a profile.

A second layer encrypts confidential text and selected record fields separately with XChaCha20-Poly1305. A random 256-bit key is wrapped with a key derived by Argon2id from the same passphrase, with an independent salt. If the profile uses the earlier single layer, back it up, run `anaconda --encrypt-profile` again and enter its current passphrase once. Keep the upgraded profile with this version of ANACONDA.

Private input controls remain active. Encryption covers these files at rest. Keep exports, Git, shell history, provider records, older backups and filesystem snapshots secure separately. Replacing a file cannot guarantee physical erasure of its old contents. [Recovery and migration details in Portuguese](docs/anaconda.md#criptografia-do-perfil).

## Keep a confidential text locally

The vault requires both encryption layers. Use **`anaconda vault`** or **`/vault`** with no text after the command. Enter the text only at the hidden prompt. The vault never takes a text as an argument.

- **1** saves a line locally after confirmation. No model is involved.
- **2** saves just the passages inside `[confidential]…[/confidential]` in a one-line question. A separate confirmation lets you send the remaining question with each passage replaced by `<redacted>`. Enter leaves the entries saved and sends nothing. Even `--authorized` requires both decisions.
- **3** lists IDs and dates. **4** requires confirmation to display one text locally. Enter hides it, or it closes after 30 seconds. Terminal recording and screen sharing can capture it. **5** asks before deleting an entry from the active profile.

Ordinary questions and `/private` never create vault entries. Mark free-form confidential passages yourself. The four names `private`, `privado`, `confidential` and `confidencial` work in both languages. Use the same name in each opening and closing pair.

## Private questions

Start **`anaconda private`** in your shell or type **`/private`** alone in the console. Wait for the hidden input prompt. The console clears queued input when this prompt opens and closes, including on cancellation. Wrap confidential parts in `[private]…[/private]` on a single line. Press Enter to submit the line or Ctrl+C to cancel. On Linux, keep the entire line within 4,094 UTF-8 bytes, including the markers and their contents. Wait for the confirmation prompt before typing again. For example, `How do I change the account [private]demo[/private]?` becomes `How do I change the account <redacted>?`. Only the remaining question goes to the selected provider. The command requires an interactive terminal and never includes Git sources, prior messages or the private turn in `/copy`. With Codex, the harness reads the private reply from the event stream in memory, without requesting a temporary answer file. A local receipt records execution metadata.

Keep every occurrence of a confidential phrase inside the markers. The filter also looks for repeated phrases in public text, including variants with different capitalization, accents and spacing. A marked single letter can match a separate word such as an article. Rephrase the public question if needed.

If a private request is still pending after cancellation, `try again` reopens hidden input. Enter the question again. The console keeps only the command for that retry. A separate successful private question can leave an earlier public question pending.

All questions are checked locally, including when `--authorized` is set. Direct calls to the Python clients also check the prompt before starting the client. The harness checks operator messages and Git sources separately so that code can refer to an environment variable without exposing its value. ANACONDA rejects recognized credentials and common personal data before sending. Detection is heuristic. Keep real values out of shell arguments such as `--prompt`, which can be recorded before ANACONDA starts. Terminal scrollback, external logs and provider retention are outside this control.

When selected Git sources contain literal text inside a `[private]…[/private]` or `[privado]…[/privado]` pair, ANACONDA flags that source and blocks its submission. It leaves the file on disk unchanged. Empty templates and examples with ellipses remain available for review.

For selected files, the filter checks nested JSON and TOML lists, common YAML lists and records, and labelled columns in CSV, TSV and Markdown. A reference such as `${DB_PASS}` can stay in the example. Remove literal values from the entire example, including other cells and fallback values. In JSON and TOML, the numeric check for ordinary credential keys starts at four digits for bare integers. The filter checks quoted text and personal fields such as PIN separately. Treat even short codes as confidential.

The check also covers common field names in pasted CSV, spreadsheets and Markdown tables, including tables inside JSON logs. It checks common command arguments such as `docker login -p` and `redis-cli -a` without running the command. Replace values with `<redacted>` before pasting. If the visual console masks a line, press Ctrl+C to clear it. Removing just a label such as `password=` leaves the value protected. Use `/private` for one-line questions that should stay out of chat history.

## Language

The model answers in the language of your question, whatever it is. A formal review has no question, so it follows the interface language.

The console, error messages and `--help` default to English on every system. Use **`/language pt`** for Portuguese, **`/language en`** for English or **`/language auto`** to follow the system. Set `ANACONDA_LANG` to `pt`, `en` or `auto` to choose a startup language. Commands work in both languages. The model follows the language of your question. JSON output and exported files keep their existing format.

## English command shortcuts

Run `anaconda help english` for a local reference or `anaconda help budget` for a single command. Use a slash in the console. Press Tab to complete commands and indexed paths. The shell also accepts `--lens`, `--auto-lenses`, `--coverage` and `--tests` as equivalents of `--lente`, `--lentes-auto`, `--cobertura` and `--testes`.

Run the examples below in your system terminal. If you paste a shell preview into the console, ANACONDA tells you where to run it. To ask about the command itself, start with `/ask` and omit any private values.

```shell
anaconda analyze .
anaconda read src/shop.py:20
anaconda search callers:total
anaconda search defs:total
anaconda search callers:total@src/price.py
anaconda budget preview "How is total() calculated in src/shop.py?"
anaconda budget tokens "How is total() calculated in src/shop.py?"
```

In the console, `/budget preview TEXT` shows the serialized request size and selected locations without contacting a provider. Use `/budget tokens TEXT` to count the fitted prompt with a cached `cl100k_base` vocabulary. Without that vocabulary, the preview labels its estimate of one token per four UTF-8 bytes. The provider may use a different tokenizer. Use `/cache` for the last chat response and `/tokens` for a saved review.

Use `defs:total` to find named declarations in supported languages. Try `defs:total@src/lib.rs` to select just one file. The `calls:` and `callers:` selectors follow Python module functions across files. `callers:` reads every Python file in the scope and also finds calls in methods, nested functions and decorators. In the console, run `/index`, type `/search callers:total@src/` and press Tab to complete the path.

To get search locations in a script, use `anaconda --repo . --scope src --authorized --search calls:checkout --format compact` on an authorized scope. The single JSON line keeps the commit, paths, line numbers, visible links and coverage totals. Use `--format json` for source snippets and scores.

Use `/clear keep 2` to keep two complete turns and the current context. Use `/clear keep 0` to remove all turns while preserving the context. Use `/clear` to reset both.

Use `/ask TEXT` or `anaconda --prompt "TEXT"` for a question that starts with a command. These routes can contact the configured provider. Commands such as `/implement` and `/apply` keep the review and authorization requirements of their Portuguese equivalents.

## Choose an OpenAI model

Sign in to your ChatGPT account through the official Codex CLI with **`/login sign-in`** or **`/login device`**. In ANACONDA, type **`models`** or **`/models`** to see the available models and reasoning levels. From an interactive shell, open the same list with this command.

```shell
anaconda models
```

Open **`/effort`** to choose a model and its reasoning level. **`*`** marks your current choice. Use **↑** and **↓**, type a number, or complete a name with **Tab**. Press **Enter** to see the available levels and an example for each. Press **Backspace** on an empty level prompt to revisit models, or **Esc** to cancel. A model change starts a new chat only after you confirm the level.

Already know the model? **`/effort gpt-6.3-astra`** opens its levels directly. **`/effort 2 high`** selects the second model and requests high effort if supported. The console loads the catalog on first use. **`/effort high`** changes only the level and keeps the chat. To select a model alone, use **`/model 1`** after **`/models`** or type **`/model `** and press Tab to complete an ID.

The interactive terminal remembers your confirmed model, effort and skill in the local profile for each provider. Startup flags override saved choices for that session. One-shot commands leave them unchanged.

For scripts, `anaconda --models --format json` prints the catalog and exits. Redirecting `anaconda models` also prints the list and exits. Use `anaconda --console models` to keep the session open with redirected input. The catalog may be cached. Listing models does not send your repository or verify access to each model.

On Windows and in Git Bash, ANACONDA writes redirected output and errors in UTF-8. Set `PYTHONIOENCODING` to override this default. Interactive terminals keep their own encoding.

ANACONDA accepts the `persistent` reasoning level only for `gpt-6.3-astra` and checks the catalog before sending. If the catalog advertises this combination, use **`/model gpt-6.3-astra persistent`** or start a session with these options.

```shell
anaconda --console --model gpt-6.3-astra --effort persistent
```

This level can consume more tokens. Use **`/effort auto`** to restore the Codex default. The default model in ANACONDA is `gpt-6.2-astra`. [Model selection and limits](docs/skills.md#choose-a-codex-model)

## Develop software with tests

### Work on an existing project

Start in a checkout or in your home directory. You can name the project directly in English or Portuguese. For example, when ANACONDA is installed from a local checkout, try these lines in order.

```text
Find files related to model selection in the Anaconda repository
Where is show_models defined?
Read model_ui.py
Improve the design and documentation of model selection in the Anaconda repository
```

The first three requests stay local. Watch the terminal for the repository, commit, search coverage, matched files and related tests. You can follow up with **`/index`**, **`/search`**, **`/scope PATH`** or **`/read PATH`**. Use **`/more`** to continue a long file. To choose a project by number, type **`List local repositories`**, enter the number beside the checkout and press **Enter**.

The last request prepares a patch. Check the targets, read-only context, tests, model, effort and estimated input size before typing **`yes`**. Press Enter alone to cancel. A returned diff remains a proposal until you review it and run **`/apply PATCH_ID`**.

For a local preview, type **`Preview a fix for src/cart.py`** in your project. Use **`/ask TEXT`** to ask a question without starting a patch. See [how discovery and review work](docs/skills.md#find-a-project-and-request-a-change).

After you approve a patch request, the interactive terminal shows a short **Current code** excerpt when available. **Draft** shows proposed changes as the provider returns them. Some clients deliver the code only at the end. The final diff includes line numbers and additions and removals by file. You still review, test and apply the change separately. Private questions and redirected output have no live preview.

After an interrupted application, check `git status`, `git diff` and `/patches PATCH_ID`. If ANACONDA cannot confirm the saved decision, it leaves the files in place. Once you can read the record, retry `/apply PATCH_ID` only if the proposal is still validated. ANACONDA checks the existing edits and deletions before completing the remaining changes.

### Start a new Python project

Choose a new directory name in an existing workspace. The first command previews a Python project. The second creates it with a local Git repository and an initial test. Neither contacts a model.

```shell
anaconda create --preview shop
anaconda create shop
```

Follow the [step-by-step example](docs/skills.md#build-and-test-a-small-application) to request a change, inspect the diff with **`/patches PATCH_ID`**, and run reviewed tests with **`/test PATCH_ID`**. Use **`/apply PATCH_ID`** to repeat verification and apply the change. If a new test fails both on the original code and on the proposed patch, **`/implement --preview --repair=PATCH_ID TEXT`** previews a repair that preserves the test.

Try these local previews from the ANACONDA checkout to plan an edit, a new module, or a change to ANACONDA itself.

```shell
anaconda implement --preview --repo . --scope anaconda_harness --target anaconda_harness/retrieval.py "Simplify scoring without changing the ranking"
anaconda implement --preview --repo . --scope anaconda_harness --new-file anaconda_harness/units.py "Convert milliseconds to seconds and test zero and fractions"
anaconda rsi cycle --preview --repo . --scope anaconda_harness --target anaconda_harness/retrieval.py --provider codex
```

The previews show the selected sources and estimated request size without sending files, running tests or changing the project. The [self-improvement guide](docs/skills.md#preview-a-change-to-anaconda) explains the preview and review steps.

## Inspect source code across languages

Start ANACONDA in a trusted directory and select an authorized Git repository. Replace the paths, symbol and line number below with values from your project.

```text
/repo C:\projects\sample
/scope src
/index
/forensics --language=Java,Rust
/search defs:total
/search imports:std::*
/read src/lib.rs:18
/integrity
/report
/compare
/slice src/lib.rs:18
```

Use **`/forensics`** to inspect all supported source languages in scope. The report distinguishes structural parsing from text inspection and records locations, declared imports and SHA-256 hashes for selected files. Local inspection reads committed files without running the project or contacting a model. It skips compiled binaries. See [language coverage and limitations](docs/skills.md#inspect-a-source-repository).

In a scope larger than one capture, questions and **`/search`** read the files that declare or mention the term first. Ask **`Who calls total()?`** to send the callers with the definition. A file larger than the budget goes as an outline with the functions that fit. To cover a large repository completely, start with **`/index --batch=1`**. Use the reported batch count to step through the rest. Apply the same selection to **`/forensics --batch=1`** and **`/search --batch=1 defs:total`**.

## Guia em português

O ANACONDA ajuda a desenvolver software e revisar código defensivamente em repositórios Git. Você pode conversar com Codex ou Claude, navegar entre funções, pedir um patch com testes e revisar o diff antes de executá-lo. As auditorias e decisões ficam em SQLite, na pasta `.anaconda/` do diretório atual. Na primeira gravação, o ANACONDA cria um `.gitignore` nessa pasta se ainda não existir um. O histórico da conversa fica em memória durante a sessão.

A versão 1.4.0 está em piloto para revisão assistida de Python. O ensaio com Claude Code cobre um defeito de cálculo, a correção e um controle negativo. [Resultados do piloto](docs/experimentos.md#execução-real-na-fixture-de-desconto)

Com o pacote instalado, estes comandos partem de um projeto Git com um commit.

```shell
anaconda analisar .
anaconda ajuda analisar
```

O primeiro comando examina as fontes de `HEAD` localmente, aplica regras aos arquivos Python e imprime o ID da análise. Digite `anaconda` para abrir o [console interativo](docs/anaconda.md#console-interativo). No prompt `◢•▼•◣ ›`, escreva uma pergunta ou um comando. Use a barra inicial para deixar o comando explícito. Por exemplo, `/criar soma` cria um projeto e `criar uma calculadora` é uma mensagem de conversa. Os nomes em português aceitam acento, como `/orçamento` e `/histórico`. No shell, escreva o comando sem a barra.

Uma cobrinha desenha a linha de abertura. Enquanto você digita ou espera uma resposta, ela persegue um ponto dourado no prompt. Para usar o console sem animações, defina `ANACONDA_REDUCED_MOTION=1`.

Para guardar um texto no [cofre local](docs/anaconda.md#cofre-local), proteja o perfil com `anaconda --encrypt-profile`. Abra `anaconda cofre` ou `/cofre` sem argumentos. Escolha **1** para guardar só o texto ou **2** para guardar os trechos marcados de uma pergunta. Aguarde a entrada oculta antes de digitar. Só a pergunta filtrada pode ser enviada, após nova confirmação.

Para fazer uma [pergunta privada](docs/anaconda.md#pergunta-privada), digite **`/privado`** sozinho ou rode **`anaconda privado`** e aguarde a entrada oculta. O terminal não mostra a digitação. Digite uma linha e pressione Enter para concluir ou Ctrl+C para cancelar. No Linux, use até 4.094 bytes em UTF-8, incluindo os marcadores e o texto entre eles. Aguarde o aviso de confirmação antes de responder. O Anaconda substitui cada trecho `[privado]…[/privado]` por `<redacted>` antes do envio. O restante vai ao provedor sem histórico nem fontes Git. Com o Codex, o Anaconda lê a resposta privada em memória, sem solicitar um arquivo temporário. Evite colocar valores reais na linha de comando, que o shell pode gravar. Em fontes Git, o Anaconda bloqueia o envio de trechos com valores literais marcados como privados e mantém o arquivo original no disco.

Em um sistema em português, o console, os erros e o `--help` aparecem em português. Troque com `/idioma pt`, `/idioma en` ou `/idioma auto`, ou defina `ANACONDA_LANG`. O modelo responde no idioma da pergunta. `/ajuda` mostra um índice que cabe na tela, e `/ajuda tudo` traz a descrição de cada comando.

## Começar no PowerShell

Use Python 3.12 a 3.14 e Git. Na raiz deste repositório, instale o projeto em um ambiente virtual e abra a sessão. A instalação inclui `prompt-toolkit` para o console interativo e o Hermes Review Ledger para persistência local.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\anaconda.exe
```

No Linux ou macOS, use `python3 -m venv .venv`, `.venv/bin/python -m pip install .` e `.venv/bin/anaconda`. Para conferir a instalação em qualquer plataforma, execute `anaconda --version` e `anaconda --doctor` com o ambiente virtual ativo. O plano offline precisa apenas da instalação local e de um repositório Git com um commit.

Para instalar diretamente do GitHub em um ambiente virtual ativo, use `python -m pip install "git+https://github.com/JoaoMarcos44/anaconda.git@main"`. Para manter uma instalação vinculada ao seu checkout, use `python -m pip install -e .` na instalação inicial.

Use `anaconda update` no terminal ou no console do ANACONDA para receber a branch `stable`, a última revisão da `main` que passou na matriz de testes. Enquanto ela não existir, o comando segue a `main`. Use `anaconda update main` para receber a `main` sem esperar. Confira o SHA impresso pelo comando. O número da versão pode continuar em `1.4.0` mesmo depois de uma correção. [Detalhes da atualização](docs/anaconda.md#atualizar-a-instalação)

```shell
anaconda update
anaconda --version
```

Os comandos da sessão também funcionam diretamente no shell. Use `anaconda ajuda ler` para ver a sintaxe de leitura e `anaconda ler src/main.py --repo .` para ler as linhas do commit. `anaconda daybreak status` consulta a seleção local. Para manter um ajuste ao continuar conversando, abra a sessão com o comando inicial, por exemplo `anaconda --console daybreak on`. No Git Bash, escreva o comando sem a barra (o Git Bash converte `/ajuda` em um caminho). Quando a saída do Git Bash não é um terminal (pipe ou arquivo), o texto sai em UTF-8 para preservar os acentos; JSON e SARIF não mudam, pois já são ASCII. Se você definiu `PYTHONIOENCODING`, ela prevalece. Em scripts, cada invocação avulsa devolve seu próprio código de saída. Quando o leitor fecha a saída antes do fim, como em `anaconda historico | head`, o comando termina em silêncio com o código 141. As opções como `anaconda --doctor` continuam fornecendo JSON.

Com o ambiente virtual ativo, basta digitar `anaconda`. Em um terminal TTY, o console mostra o contexto e uma barra com dicas, completa comandos e caminhos do índice com Tab e oferece histórico da sessão pelas setas. Fora de TTY ou com `TERM=dumb`, usa entrada simples. As setas recuperam até 64 comandos recentes. Comandos de leitura e análise, como `/analisar`, `/escopo`, `/ler` e `/investigar`, voltam com seus argumentos (até 120 caracteres); perguntas, `/buscar`, `/perguntar`, `/implementar`, `/decidir` e `/login` ficam fora dessa lista. Veja os atalhos com `/ajuda teclas`.

## Fazer uma pergunta

Digite uma pergunta e pressione Enter. O próximo turno pode fazer referência à resposta anterior. Comandos com barra são tratados pelo console.

```text
Como escolho o escopo de uma revisão?
E como vejo quais arquivos foram selecionados?
/cache
/sair
```

Para perguntar sobre seu código, abra o console na pasta do projeto e cite uma função ou um arquivo, ou escolha outro com `/repo CAMINHO` e `/escopo CAMINHO`. A primeira pergunta mostra o commit, os arquivos selecionados e o destino para sua confirmação. Use `/contexto off` para voltar à conversa sem arquivos e `/limpar` para descartar o histórico e o cache local. Uma pergunta avulsa também funciona fora de um repositório. Para revisar só o que mudou, pergunte `revise o último commit` ou `revise minha branch`.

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

Na raiz do projeto, experimente dois exemplos sintéticos offline.

```powershell
anaconda benchmark benchmarks/calibracao.json
anaconda minimizar benchmarks/minimizacao.json
```

O primeiro [compara precisão, recall e F1 por limiar](docs/anaconda.md#calibração-de-probabilidades). O segundo [encontra a menor reprodução registrada de uma falha](docs/investigacao.md#testes-observados-e-oráculo) e mostra quais remoções ainda precisam de teste.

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

Para os testes que executam patches revisados e para o [auto-RSI](docs/auto-rsi.md), instale também o pacote de sistema `bubblewrap`. O executável `/usr/bin/bwrap` precisa de permissão para criar namespaces de usuário, rede, montagem e processos. Sem o pacote, esses testes são pulados, e `pytest -rs` mostra quais. Se a máquina bloquear essa operação, a execução do patch é interrompida. A leitura de código e a preparação de propostas continuam disponíveis.

Em um checkout confiável com as dependências já instaladas, o [executor opcional](tools/run_local_tests.py) roda de um a quatro módulos por vez em um único processo de teste. Ele usa `/proc` e a função de subreaper do Linux para recolher os descendentes que perderam o processo pai. A saída do pytest e o progresso vão para stderr. A saída padrão contém o relatório JSON.

```sh
python tools/run_local_tests.py --batch-size 2 test_sandbox_git.py test_anaconda_snapshot.py
python tools/run_local_tests.py --installed --batch-size 4 --timeout 900 > batches.json
```

Sem nomes de arquivos, o executor percorre `tests/test_*.py` em ordem. Use `--installed` com o Python que já contém a wheel para testar fora do checkout. Sem essa opção, ele verifica a origem do pacote na árvore local. A trava impede duas cópias deste executor no mesmo checkout. Uma chamada direta a pytest não participa da trava.

Use `--require-all-passed` quando todos os casos precisarem passar. Por exemplo, para testar as entradas privadas no checkout, rode o comando abaixo.

```sh
python tools/run_local_tests.py --require-all-passed --batch-size 2 test_private_prompt.py test_prompt_disclosures.py
```

No JSON, `batches[].pytest` separa aprovações, falhas, erros, pulos, falhas esperadas e resultados de subtestes. Um encerramento sem relatório deixa esse campo nulo. `batches[].accepted` indica se o lote satisfez a política escolhida. O modo estrito recusa até um único módulo, caso ou subteste pulado ou com falha esperada. Os dois modos recusam uma execução incompleta, um módulo sem casos, casos excluídos da seleção e aprovações inesperadas de testes marcados com `xfail`.

O campo `batches[].pytest.collection_warnings` conta os avisos `PytestCollectionWarning` emitidos durante a coleta. Uma classe de testes com `__init__` pode gerar esse aviso e ficar de fora da execução. O executor ativa o registro de avisos do pytest mesmo se o projeto configurar `-p no:warnings`. Durante a coleta, os filtros de omissão, como `-W ignore`, deixam esses avisos visíveis. O modo estrito recusa o lote nesses casos. O modo padrão registra a contagem e mantém o resultado do pytest. As regras que tratam esses avisos como erros, como `-W error`, continuam valendo nos dois modos.

O prazo padrão é de 900 segundos por lote, incluindo os descendentes. Um erro, cancelamento, prazo esgotado, descendente adotado ou novo zumbi observado sob o PID 1 interrompe a sequência e resulta em código 1. No cancelamento ou prazo esgotado, o executor sinaliza somente filhos diretos confirmados pelo sistema, incluindo os que ele próprio adotou. O relatório traz até 16 exemplos por lote com identidade do processo, grupo, sessão e estado de saída, sem os argumentos da linha de comando. Esses dados permitem correlacionar eventos. O pai original de um processo já adotado pode ser desconhecido.

Os picos de memória e tarefas dependem da disponibilidade das métricas do cgroup v2 e incluem outros processos do grupo. A contagem de zumbis sob o PID 1 também pode incluir outros programas. O executor deixa os registros preexistentes e o PID 1 intactos.

Em um Linux compartilhado, você pode limitar a contagem de zumbis aos processos da suíte. Se o sistema permitir, use `unshare` do util-linux para dar à suíte sua própria árvore de processos e sua própria visão de `/proc`. O executor continua recusando descendentes adotados e zumbis nesse ambiente. O comando abaixo verifica o próprio executor.

```sh
unshare --user --map-current-user --pid --fork --mount-proc -- python tools/run_local_tests.py --require-all-passed --batch-size 2 test_local_test_runner.py test_local_runner_edges.py
```

Esse comando usa o UID e o GID atuais. Ele não isola os arquivos do checkout nem as métricas do cgroup.

Consulte as [mudanças de nomes na API Python](docs/python-names.md) para atualizar scripts que importam módulos internos.
