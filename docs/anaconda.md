# ANACONDA

The interface defaults to English. Use **`/effort`** to choose a Codex model and reasoning level, **`/skill`** to choose a focus, or **`/help skills`** to compare the available skills. See the [skills and context guide](skills.md). The model answers in the language of the question. Use **`/language pt`** for Portuguese or **`/language auto`** to follow the system language.

O ANACONDA ajuda a desenvolver software e revisar código defensivamente em repositórios Git autorizados. O operador escolhe o escopo, o provedor e o foco. O programa permite planejar mudanças, pedir patches com testes e revisar um commit. O Hermes Review Ledger guarda o commit, o modelo solicitado, as citações, as decisões humanas e a cobertura.

Para investigar com regras locais, fatias Python, cobertura de testes e evidências contraditórias, consulte o guia da versão 1.2. [Investigação estática](investigacao.md)

## Começar pelo plano offline

Para instalar o comando a partir deste checkout, execute `python -m pip install .`
no ambiente Python que deseja usar. O projeto instala `prompt-toolkit` para o
console e o Hermes Review Ledger para a persistência. Com a pasta de scripts desse
ambiente no PATH, digite `anaconda` em qualquer diretório para abrir a sessão.
Também é possível iniciá-la com `python harness.py` na raiz do checkout.

```text
/repo C:\lab\meu-projeto
/escopo src
/indexar
/plano
/privacidade
/sair
```

Use `/ajuda` para listar os comandos e `/ajuda investigação` para ver apenas os comandos de casos; a grafia `investigacao` também funciona. `/plano` faz a seleção local. `/auditar`
mostra o destino e pede confirmação antes de enviar código ao modelo.
`anaconda --help` lista as opções para uso em scripts.

## Atualizar a instalação

`anaconda update` consulta a branch `stable` em `github.com/JoaoMarcos44/anaconda` e usa o Python que instalou o comando. Você pode executá-lo a partir de outro projeto. Instalações comuns recebem o pacote da revisão oficial. Instalações editáveis avançam a `main` do checkout de origem quando o histórico permite. Se o checkout já contém a revisão pública e tem commits locais à frente, o comando informa essa condição. Se as histórias divergiram ou há edições que impedem a atualização, ele preserva o checkout e devolve um erro. Em caso de sucesso, a saída mostra o SHA completo da revisão oficial verificada. Quando há commits locais à frente ou alterações não commitadas, ela também identifica separadamente a revisão do checkout.

No PowerShell, com a venv desativada, use `.\.venv\Scripts\anaconda.exe update` a partir da raiz desta instalação. No Linux ou macOS, o equivalente é `.venv/bin/anaconda update`. O comando requer Git e acesso ao repositório oficial. Uma correção pode manter o número de versão. Compare o SHA mostrado por `anaconda update` com o commit publicado na branch indicada em "Canal de atualização".

A `stable` aponta para a última revisão da `main` que passou na matriz de testes. Enquanto essa branch não existir, o comando segue a `main`. Para receber a `main` sem esperar pela matriz, use `anaconda update main` no terminal ou `/update main` no console. Um `anaconda update` posterior volta para a `stable`, mesmo que ela seja mais antiga.

Quem mantém o projeto avança a `stable` ao iniciar o workflow **Testes** na `main` pelo GitHub Actions, com **`promote_stable`** marcado. A branch só se move se todos os sistemas passarem. Se o GitHub recusar a mudança automática, use `git push origin SHA:refs/heads/stable` com o SHA testado.

No console, digite `anaconda update` ou `/update` em uma linha separada. A sessão termina quando a operação é bem-sucedida. Abra `anaconda` novamente para usar a revisão atualizada. O comando atualiza o programa sem consultar um modelo de IA. Para perguntar sobre ele, escreva `/perguntar anaconda update`.

Se o console não abrir por falta de uma dependência, execute `anaconda update` no terminal. Mesmo quando a revisão já é a atual, o comando verifica os lançadores e as versões exigidas para as dependências diretas obrigatórias do seu ambiente. Os extras opcionais continuam opcionais. Se o checkout editável tiver mudanças locais, o comando preserva essas mudanças e avisa quando um reparo está pendente.

Quando é preciso instalar e o ambiente virtual não tem `pip`, o atualizador usa o `ensurepip` fornecido pelo próprio Python. Se o lançador estiver ausente, ative o ambiente virtual e use `python -I -m anaconda_harness update`.

Ctrl+C durante o download cancela a atualização. Enquanto os arquivos são trocados, o comando avisa e vai até o fim, porque parar ali deixaria você sem o `anaconda`. Fechar a janela nesse instante também não interrompe a troca. Se a energia cair e o comando sumir, instale de novo com o Python da instalação: `python -m pip install --force-reinstall git+https://github.com/JoaoMarcos44/anaconda.git`.

Em instalações Windows do piloto anteriores à correção do `WinError 32`, use `.\.venv\Scripts\python.exe -I -m anaconda_harness update` para a primeira atualização. Se uma tentativa anterior já avançou o checkout editável e o pip parou ao substituir `anaconda.exe`, execute `.\.venv\Scripts\python.exe -I -m pip install -e .` na raiz desse checkout para restaurar o comando.

## Console interativo

O console abre com `🐦‍⬛ ANACONDA`. Em terminais coloridos com Unicode e pelo
menos 40 colunas, uma cobrinha desenha a linha abaixo do título. Ctrl+C pula a abertura.

Digite junto de `◢•▼•◣ ›`. O corvo dá lugar a uma cobrinha em blocos que persegue
um ponto dourado. Ao pegar o ponto, um brilho percorre o corpo da cabeça à cauda.
Ela continua em movimento enquanto você aguarda uma resposta. Ao apagar a linha, o corvo volta.
Em janelas estreitas, o desenho fica mais compacto para dar espaço às dicas.
A caixa cresce com a pergunta ou com as opções do Tab. Depois do Enter, só a
linha digitada fica na tela junto da resposta. A abertura encurta caminhos longos
pela esquerda. Na confirmação de envio, confira o caminho completo e o commit.
A barra inferior indica o destino da pergunta e se as fontes Git estão ativas, ou mostra
como usar o comando local. Um `!` ao lado da seta indica que o último comando falhou.
Em janelas estreitas, `Git on` e `Git off` mostram se a conversa usa as fontes do
repositório. A abertura se ajusta à altura disponível. Ao passar um comando inicial
com `--console`, o cabeçalho fica compacto para manter o resultado à vista.

Nas demais operações demoradas, a cobrinha percorre o espaço livre entre o
estado da tarefa e `Ctrl+C cancela`. Quando falta espaço, só o corvo bate as asas.
“Preparando fontes Git” e “Preparando prévia local” indicam trabalho local.
O indicador fica oculto durante a confirmação de envio. Use Ctrl+C para cancelar a operação.

Para desativar as animações, defina `ANACONDA_REDUCED_MOTION=1` antes de iniciar o
programa. Em terminais sem suporte a Unicode, o corvo aparece como `('v')` e a
cobrinha como `##o *`.
Com entrada ou saída redirecionada ou com `TERM=dumb`, o console usa o prompt
simples `anaconda>`.
Na confirmação de envio do console interativo, Enter ou Ctrl+C cancela o pedido
e devolve o prompt, inclusive na primeira pergunta de `anaconda --console`.
Se o comando inicial falhar, você pode corrigi-lo na mesma sessão. Quando a entrada
ou a saída está redirecionada, a falha do comando inicial encerra o processo com erro.

No console, use `/orcamento prever Como total() calcula o frete?` para conferir o tamanho do prompt
sem chamar o provedor. No terminal do sistema, use `anaconda orcamento prever "Como total() calcula o frete?"`.
Se colar esse comando de terminal no console, o ANACONDA indica onde executá-lo. Para conversar sobre
uma linha de comando, escreva `/perguntar` antes dela e omita os valores privados.

Use Tab para completar comandos e caminhos disponíveis no índice. Por exemplo,
digitar `acha` e pressionar Tab completa `/achados`. Acrescente o ID para consultar
a análise local. As setas percorrem até 64 comandos recentes de uma linha com até
120 caracteres. Alguns comandos, como `/ler` e `/escopo`, mantêm os argumentos.
Perguntas, buscas e justificativas de decisões ficam fora desse histórico. A exceção é
a pergunta cancelada ou que falhou: logo depois dela, a seta para cima traz o texto de volta uma vez.
Para repetir sem editar, digite `tente de novo`, `repita a pergunta` ou `try again`.

Se abrir o console em uma subpasta Git, o escopo inicial é essa subpasta e as fontes
da conversa continuam desativadas. Escreva os caminhos a partir da raiz Git ou da própria
subpasta: `.` é a subpasta, e um nome que a raiz não tem é procurado nela. Se os dois existirem, vale o da raiz.
Tab sugere arquivos e pastas do commit, também em `/escopo`, `/fatiar` e dentro de uma pergunta. O primeiro
Tab lê os caminhos, sem enviar nada. Basta o começo do nome: `/ler Logg` encontra `src/loja/Logger.py`.
No Windows, Tab também aceita `src\loja\Log` e completa depois de `--alvo ` com espaço.
Se o commit ou a política de acesso mudar com o menu aberto, o console confere a lista na
próxima tecla. Ao cancelar uma sugestão desatualizada, ele limpa as opções de desfazer e
refazer da linha atual. O histórico de comandos continua disponível. Pressione Tab novamente
para ver a lista atual.
Depois de `/ler src/a.py:`, Tab mostra as funções e os tipos do arquivo. Para escolher um método,
digite parte do nome, por exemplo `/ler src/a.py:Pedido::to` ou `/ler src/a.py:Pedido.to`.
Em `/fatiar web/form.js:`, Tab também oferece funções. Para uma fatia em Python, informe uma
linha dentro da função, por exemplo `/fatiar src/a.py:17`.
Um caminho copiado do Explorer ou do editor também serve: `C:\loja\src\a.py`, `/c/loja/src/a.py` e
`file:///C:/loja/src/a.py` viram `src/a.py`, sem enviar o nome das suas pastas.
`/ler Logger.py` abre o arquivo mesmo sem a pasta, quando só um tem esse nome. `/ler Pedido.salvar` e `/ler src/a.py:salvar`
vão direto à função. Um nome com erro de digitação recebe a sugestão do arquivo mais parecido.
Em um repositório grande, `/indexar` mostra as pastas e quantos arquivos cada uma tem.
Para limitar essas sugestões ao primeiro lote Java e Rust, use
`/indexar --linguagem=Java,Rust --lote=1`. Digite `/indexar --linguagem=` e
pressione Tab para ver as opções. Use `/indexar` sem filtros para voltar à lista completa.
Repita os filtros em `/buscar` e `/forense` para examinar o mesmo lote.
As aspas preservam os espaços do nome. Por exemplo, `/ler "src/total mensal.py":12`
abre a linha 12. Para um nome que começa com aspas ou apóstrofo, use o prefixo
`./`, como em `/ler ./'vendas.py`. Depois de um commit, o próximo Tab já mostra os arquivos novos. Use `/orcamento prever TEXTO` para conferir a próxima pergunta
sem enviá-la.

Em um terminal remoto, use `/login dispositivo` ou `anaconda login dispositivo`.
Habilite o login por código nas configurações de segurança do ChatGPT ou nas
permissões do workspace. Abra em outro dispositivo o endereço exibido pelo
cliente oficial, entre na sua conta e digite o código. Mantenha a saída do
terminal visível para receber o código. Se redirecionar a saída padrão,
mantenha a saída de erros no terminal. [Autenticação do Codex em terminais sem navegador](https://developers.openai.com/codex/auth/#login-on-headless-devices)

As boas-vindas acompanham o provedor selecionado: `/login entrar` inicia o login ChatGPT do Codex; `/login claude-code` consulta o status do Claude Code. Para entrar pelo Codex no shell, use
`anaconda codex login`. O cliente oficial reutiliza uma sessão já confirmada ou
abre o navegador para você entrar. Consulte a sessão com `anaconda codex login status`.
No Windows, o ANACONDA reconhece os executáveis oficiais do Codex
[0.174.0](https://github.com/openai/codex/releases/tag/rust-v0.174.0),
[0.177.4](https://github.com/openai/codex/releases/tag/rust-v0.177.4),
[0.179.0](https://github.com/openai/codex/releases/tag/rust-v0.179.0) e
[0.180.0](https://github.com/openai/codex/releases/tag/rust-v0.180.0) para x86-64 e ARM64,
instalados pelo pacote oficial ou com `npm install -g @openai/codex`.
Para outras versões ou plataformas, configure `ANACONDA_CODEX_SHA256` após verificar
o executável. Um checksum configurado explicitamente tem prioridade.

Em um computador novo, `/doctor` mostra o que falta e o comando para instalar. No Windows, o Git vem com `winget install Git.Git` e o npm, usado para instalar os clientes, com `winget install OpenJS.NodeJS.LTS`. Abra outro terminal depois de instalar, para o PATH novo valer.

| Comando | Ação |
| --- | --- |
| `/ajuda [COMANDO\|GRUPO]` e `/sair` | Mostrar ajuda ou encerrar a sessão. `/ajuda investigação` reúne os comandos de casos; no console, `/ajuda` mostra um índice e `/ajuda tudo`, o catálogo completo. |
| `/idioma [pt\|en\|auto]` | Consultar ou trocar o idioma da interface. O modelo responde no idioma da pergunta. |
| `/update` | Atualizar o pacote no ambiente Python desta instalação. |
| Texto livre ou `/perguntar TEXTO` | Perguntar ao modelo e continuar a conversa. Quando a pergunta trata do código e as fontes estão desligadas, o console oferece as fontes para você conferir antes do envio. Use a forma explícita para perguntar algo que começa com o nome de um comando ou com uma barra. |
| `/privado` ou `/private` | Fazer uma [pergunta privada](#pergunta-privada) com entrada oculta, sem fontes Git e sem acrescentar a pergunta ou a resposta à conversa. |
| `/contexto [on\|off]` | Consultar ou alternar o uso das fontes Git nas perguntas. `/repo` e `/escopo` ativam essas fontes. |
| `/config [on\|off]` | Habilitar configurações apontadas por nome no escopo e na leitura. Mesmo desligado, um arquivo de dados citado por caminho na pergunta pode ir; arquivos citados só por literal no código e caminhos ocultos exigem `/config on`. |
| `/analisar [CAMINHO ou BYTES]` ou `/forense` | Examinar o código de `HEAD` no escopo atual e executar as regras locais nos arquivos Python. `/forense --linguagem=Java,Rust src` restringe a leitura às linguagens e à pasta indicadas. |
| `/fatiar CAMINHO:LINHA` | Selecionar o arquivo e mostrar a declaração ou a janela de texto em torno da linha. Fora do Python, aceita o nome da função, como em `/fatiar gin.go:Default`. `/fatiar off` encerra o recorte. |
| `/cache` | Mostrar os bytes do último prompt, do contexto e do histórico, as reutilizações locais e os tokens informados pelo provedor na última resposta. |
| `/limpar [manter N]` | Sem argumentos, descartar a conversa, o histórico da barra de entrada e as fontes aprovadas. Com `manter N`, conservar as fontes e os N turnos mais recentes. |
| `/login [codex\|claude-code]` | Consultar a autenticação do provedor selecionado ou do provedor indicado. `codex login status` sempre consulta o Codex. |
| `/login entrar` ou `/login codex entrar` | Iniciar o login ChatGPT do Codex pelo cliente oficial, mesmo com Claude Code selecionado. `codex login` no console faz o mesmo. |
| `/login dispositivo` ou `/login codex dispositivo` | Iniciar o login ChatGPT do Codex por código, útil quando o terminal e o navegador estão em máquinas diferentes. |
| **`/models`** or **`/model`** | Browse the Codex catalog for your ChatGPT login, including reported reasoning levels and defaults. The catalog may be cached. A listing does not guarantee account access. |
| **`/model N [LEVEL]`** or **`/model ID [LEVEL]`** | Select a model by number from the current list or by ID. Tab completes known IDs and levels. Changing the model starts a new chat. From a shell, use `anaconda --console models` or `anaconda --console --model ID`. |
| **`/effort`** or **`/esforco`** | Choose a Codex model and reasoning level. **`/effort high`** changes only the level. **`/effort auto`** uses Codex settings. Both keep the current chat. [Model selection and limits](skills.md#choose-a-codex-model) |
| `/repo CAMINHO` e `/escopo CAMINHO` | Selecionar repositório e escopo relativo à raiz Git. O escopo deve permanecer dentro do diretório escolhido em `/repo`. Ao repetir o escopo de um caso selecionado, você preserva a página e a auditoria. Em uma sessão sem caso, esse comando reinicia a navegação e limpa a seleção de auditoria. Sem um caminho, `/repo` e `/escopo` mostram o repositório, o escopo e o commit atuais. |
| **`/provider [codex\|claude-code]`** or **`/provedor`** | Check support locally or switch providers. Switching starts a new chat, clears source approval and turns off Daybreak. On the first switch, the interactive console loads saved choices for that provider or its defaults. Switching back restores the choices last used in this session, including any active startup options. |
| **`/skill`** or **`/skills`** | Choose a focus by number or name. Use **`/help skills all`** for the tutorial. Try **`/help code-review`** for an example or **`/help code-review all`** for the full instructions. |
| **`/skill NAME`** or **`/code-review`** | Select one review focus. Changing it or using **`/skill off`** starts a new chat. |
| **`/compact [preview] [keep N]`** | Replace older turns with bounded excerpts while retaining N full turns. The default is one. [Managing history](skills.md#manage-chat-history) |
| **`/context-window`** or **`/window`** | Show local bytes and estimated tokens. Use **`/models`** to load any reported capacity. [Reading the window](skills.md#read-the-context-window) |
| `/daybreak on` | Solicitar o programa Daybreak Blue para as próximas perguntas e auditorias com Codex. Use `/modelo NOME` para escolher um modelo autorizado na sua conta. |
| `/daybreak` (ou `/daybreak status`) e `/daybreak off` | Consultar o programa solicitado ou voltar ao programa padrão. |
| `/orcamento [N]` | Consultar ou definir o limite do prompt local em bytes UTF-8. |
| `/orcamento prever TEXTO` | Medir o prompt e conferir as fontes que caberiam na próxima pergunta, sem envio. |
| `/indexar [--linguagem=NOME] [--lote=N]` | Listar os arquivos elegíveis e atualizar os caminhos sugeridos pelo Tab. |
| `/arquitetura [CAMINHO]` | Mapear diretórios e dependências entre os arquivos por análise estática. Com um arquivo, mostrar quem o importa e o que ele importa. Com uma pasta, mostrar o que a usa, o que ela usa de fora e os arquivos dela mais importados. O mapa cobre o escopo atual e avisa quando ele não é o projeto inteiro. Se `auth` é um arquivo e também uma pasta, `auth/` escolhe a pasta. |
| `/buscar CONSULTA` | Buscar texto ou localizar declarações com `defs:NOME`. Um nome mostra a declaração antes dos usos. Use `/buscar --linguagem=Rust defs:calcular` para focar em uma linguagem. |
| `/search defs:NAME` · `/search calls:NAME` · `/search callers:NAME` | Find named declarations across languages or follow Python module calls. Use `*` for a prefix and `@src/price.py` to pick a file. |
| `/ler CAMINHO`, `/ler CAMINHO:LINHA`, `/ler CAMINHO:10-20`, `/ler FUNÇÃO` e `/mais` | Ler uma página de um arquivo em `HEAD`, começar em uma linha específica, ver só um intervalo, abrir uma função pelo nome ou continuar a leitura. O caminho é relativo à raiz Git e precisa estar no escopo ativo. |
| `/plano`, `/politica` e `/privacidade` | Ver a seleção, a política e os sinais de privacidade sem enviar código. |
| `/auditar` | Conferir destino, commit e arquivos e confirmar o envio ao provedor escolhido. |
| `/tentativas [ID]` | Listar as tentativas de auditoria e de conversa do perfil, uma por linha, ou abrir o recibo de um ID, aceito também no formato abreviado da lista. Na CLI, use `--attempts [ID]`. |
| `/cobertura` e `/historico` | Consultar envios anteriores, arquivos alterados e auditorias do repositório. |
| `/findings AUDIT_ID` e `/evidencias AUDIT_ID` | Consultar achados, estados e citações de uma auditoria salva. |
| `/estado FINDING_ID` | Ver o histórico do achado e os próximos estados permitidos. Aceita o ID curto (8+ caracteres hexadecimais, com ou sem `finding_`), como `/decidir` e `anaconda estado PREFIXO`; um prefixo ambíguo lista os candidatos. |
| `/decidir FINDING_ID ESTADO NOTA` | Registrar uma decisão e sua justificativa no repositório selecionado. |
| `/critico AUDIT_ID` | Examinar dados e limitações registrados, com perguntas de revisão. Não chama outro modelo. |
| `/tokens AUDIT_ID` | Mostrar os contadores registrados pelo provedor. Valores ausentes são indicados como indisponíveis. |
| `/relatorio AUDIT_ID` | Consultar o relatório salvo. |
| `/copiar [N] [ARQUIVO]` | Copiar a última resposta, ou só o código de número N dela, para a área de transferência. Com um nome de arquivo, gravar em um arquivo novo. O número aparece acima de cada código. |
| `/copiar patch [PATCH_ID] [ARQUIVO]` | Copiar ou gravar o diff de um patch. Sem ID, usa o mais recente. |
| `/copiar conversa [ARQUIVO]` | Copiar ou gravar as perguntas e respostas desta janela em Markdown. Sem esse comando, a conversa fica só na memória e some quando a janela fecha. |
| `/exportar [AUDIT_ID [ARQUIVO]]` | Salvar o Markdown como `anaconda-AUDIT_ID.md` ou no caminho escolhido. Para exportar de novo após novas decisões, informe outro nome. |
| `/comparar [AUDIT_ID]` | Conferir as citações e os hashes das fontes examinadas em relação ao `HEAD` atual. |
| `/checkpoint` e `/retomar` | Salvar e restaurar o contexto da sessão para o repositório atual no perfil da sessão. |
| `/benchmark [CAMINHO_JSON]` | Mostrar os casos do corpus ou avaliar os resultados e [comparar limiares de confiança](#calibração-de-probabilidades). |
| `/minimizar ARQUIVO_JSON` | Encontrar a [menor reprodução observada](investigacao.md#testes-observados-e-oráculo) e mostrar os testes que faltam. |
| `/doctor` | Verificar o ambiente local e a disponibilidade dos executáveis. |
| `/criar NOME [PEDIDO]` | Criar um projeto Python independente com Git e testes. `/criar --previa NOME` mostra os arquivos sem gravar nada. |
| `/implementar TEXTO` e `/patches [PATCH_ID]` | Pedir e validar estaticamente uma proposta, listar os patches ou abrir um diff salvo com seus resultados. |
| `/testar PATCH_ID`, `/aplicar PATCH_ID` e `/descartar PATCH_ID` | Revisar e testar um patch em cópias descartáveis, aplicar após nova verificação ou descartar. No console, `/testar` e `/aplicar` sem ID usam o patch mais recente que aguarda revisão no commit atual e mostram qual é; a confirmação continua a mesma. O commit da implementação é manual. [Guia do auto-RSI](auto-rsi.md) |

Você pode omitir `AUDIT_ID` para usar a auditoria ativa após um envio ou uma retomada.
Sem análise ativa nem caso selecionado, o console usa a análise mais recente do escopo
atual em `/achados`, `/relatorio`, `/evidencias`, `/critico`, `/tokens`, `/comparar`,
`/vinculos`, `/integridade` e `/exportar`, e informa qual foi.
No terminal, `/evidencias`, `/critico`, `/comparar`, `/tokens` e `/vinculos` mostram a citação primeiro, com IDs curtos, e deixam os
selos SHA-256 para `/integridade` e `/exportar`. Em um pipe ou arquivo, a saída continua com todos os campos.
Para escolher outra, copie o ID exibido em `/historico` e use `/achados AUDIT_ID`.
O console aceita o formato abreviado, como `audit_1a2b3c4d…`, com ou sem reticências,
quando ele identifica uma única análise no diretório autorizado.
Depois de `/analisar src/total.py`, use `/comparar` para conferir as citações desse
arquivo no commit atual. A comparação respeita o escopo da sessão e independe das
lentes selecionadas para a próxima revisão.

`/lentes auto` procura os sinais das lentes em todos os arquivos do escopo e mostra o arquivo e a linha de cada um. Só ficam ativas as lentes com sinal nos arquivos que a próxima revisão lê. Quando um sinal está fora desse lote, o console avisa: use `/escopo CAMINHO` para revisar a pasta. A busca lê primeiro o código e depois os testes, para em cerca de 20 segundos e informa quantos arquivos leu. Um sinal é uma pista para conferir, e não um defeito confirmado.

`/investigar` e `--lente` aceitam o nome comum da falha, em português ou inglês, como `/investigar sql injection`,
`/investigar injeção` ou `--lente ssrf`. Também valem `CWE-89`, `89`, `CAPEC-66` e as famílias do catálogo.

Para localizar [importações declaradas](context-search.md#importações-declaradas), use `/buscar imports:java.util.*` ou `/buscar --linguagem=Rust imports:std::*`. A consulta não carrega dependências.

No console visual, `/historico` destaca as seleções parciais. A saída em texto simples
também distingue “escopo selecionado” de “não informada”. A seleção do escopo não
garante uma revisão integral. Auditorias antigas ou com dados ausentes ou inválidos
podem não informar a cobertura.

Ao abrir uma subpasta, o console limita o histórico, as decisões e a exportação às auditorias cujas fontes e vínculos cabem nesse diretório. Um caso iniciado em `src/` pode ser exportado a partir de `src/` ou da raiz Git. Se a auditoria abrange outra pasta, abra o diretório que contém as fontes autorizadas.

O checkpoint registra provedor, modelo, programa solicitado, foco, escopo, orçamento, commit, caso selecionado e o último ID de auditoria,
sem copiar o código-fonte. Se houver uma página seguinte, registra também o caminho relativo
e a posição de leitura. Ao retomar, o console verifica se o `HEAD` mudou e se o escopo
ainda existe. Para abrir o console no checkpoint salvo, execute `anaconda --console retomar`.
Se o checkpoint usava a antiga API do Claude, selecione `/provedor claude-code` ou
`/provedor codex` antes de preparar uma revisão ou pedir um patch. Use `/checkpoint`
para guardar a escolha.

Use `/checkpoint objetivo Conferir as parcelas` para guardar uma nota local de até 240 caracteres
em uma linha. `/retomar` mostra a nota como foi escrita. `/checkpoint sem-objetivo` a remove.
O checkpoint também guarda a recusa explícita de fontes Git em `/contexto off`.
Para voltar a receber sugestões de fontes, use `/limpar`. Para ativá-las, use `/contexto on`.

Se o caminho for uma pasta, `/ler` mostra os arquivos dela. Se o arquivo está na pasta e ainda não tem commit, a mensagem diz isso.
Se a próxima página estiver autorizada, a sessão mostra a linha e o comando `/mais` para continuar.
Uma nova busca substitui a leitura anterior para `/mais`. A consulta e as páginas de outro repositório ficam fora do checkpoint.
Se o commit mudar, use `/ler CAMINHO` para recomeçar, mesmo que o arquivo tenha mudado
de nome. Após uma falha temporária do Git, repita `/mais` para tentar a mesma página.

Na mesma sessão, `/buscar`, `/ler` e `/mais` podem reutilizar até 32 arquivos e 96 KiB de texto do mesmo commit. O console confere o inventário, a política, o escopo e a privacidade em cada comando. Cada arquivo reutilizado continua contando para os limites do lote. Outra consulta no mesmo conjunto de arquivos pode aproveitar a análise de funções e imports. Os resultados são calculados para a pergunta atual.

Quando aparecer “Busca parcial”, confira o motivo. Se a estrutura estiver indisponível,
use a busca textual ou confira as [gramáticas instaladas](investigacao.md#fontes-em-várias-linguagens).
Se o lote atingir o limite de leitura, use `/escopo CAMINHO` e repita `/buscar` na pasta ou no arquivo de
interesse. O comando `/escopo` também ativa as fontes Git para a conversa.
Use `/contexto off` para mantê-las desativadas ou faça a busca no terminal com
`anaconda buscar CONSULTA --scope CAMINHO`.

Use `/cache` para conferir os bytes guardados e as leituras evitadas. `/limpar` descarta esse cache. A troca de repositório, perfil, escopo, política, configuração de arquivos ou commit invalida o reaproveitamento. O checkpoint continua guardando apenas a posição da página. A preparação de uma pergunta tem seu próprio cache temporário, descartado ao fim da seleção.

A sessão usa o perfil `.anaconda` do diretório em que foi aberta,
mesmo após `/repo`. Use `anaconda --console --ledger-dir CAMINHO` para abrir o console com outro perfil. Checkpoints de versões anteriores conservam os campos existentes e usam Codex e revisão geral quando esses campos estão ausentes. Auditorias, decisões, políticas e checkpoints ficam no SQLite desse
perfil. A CLI também consulta relatórios em JSON e o console pode exportá-los em Markdown.
O diário de tentativas cobre a auditoria com provedor iniciada por `/auditar` ou pela CLI. Cada tentativa registra um ID, seleção por SHA-256, commit, provedor, modelo, horário e estado. Uma auditoria concluída referencia o relatório na mesma transação. Uma recusa aparece como `refused`, um cancelamento como `interrupted` e outra falha como `failed`. Se o processo terminar sem registrar o resultado, a linha fica em `started`. O recebimento do prompt e a cobrança dependem dos registros do provedor. Perguntas de conversa continuam em memória.

Para localizar uma declaração, use `/buscar defs:total`. Para escolher um arquivo,
use `/buscar defs:total@src/Conta.java`. Se houver várias funções Python,
use `/buscar callers:total@src/preco.py` para ver quem chama a definição
desse arquivo. O guia de [busca e contexto](context-search.md)
explica a ordem dos resultados, a saída compacta para scripts e as linhas que
justificam uma chamada na prévia.

Em linhas longas, o trecho de até 240 caracteres se desloca para mostrar
a ocorrência. A coluna informada em `snippet_start_column` começa em 1 e
conta caracteres da linha original antes de escapar os controles.
A tela identifica o recorte e mostra como abrir a linha inteira.

A leitura respeita a política e o escopo ativos. Arquivos com sinais de privacidade
detectados são retidos da visualização. Os filtros são heurísticos e não identificam
todos os dados sensíveis. Se o `HEAD` mudar durante a leitura, use `/ler` novamente.

`/ler` abre arquivos de até 1 MiB em páginas, sem enviar nada. `/fatiar` aceita até 768 KiB. A captura de pastas e lotes admite até 48 KiB por arquivo. Para analisar localmente um arquivo de até 768 KiB, indique o caminho em `/analisar src/total.py`. O console ajusta o orçamento padrão ao tamanho do arquivo e respeita qualquer limite explícito ou saldo da investigação. `/comparar` confere o arquivo inteiro no commit.

Arquivos Markdown ficam fora do inventário de código, independentemente do tamanho. Na conversa, um arquivo excluído pelo tamanho continua contando para distinguir caminhos de mesmo nome. Quando a referência identifica esse arquivo, a pergunta usa um recorte ou uma visão geral dele. Aumentar o orçamento do prompt não altera o limite. Para análises de dependências em arquivos maiores, veja as condições de Python e Java abaixo.

Quando o escopo passa de uma captura (32 arquivos ou 96 KiB), a pergunta procura antes os arquivos de que ela trata. A procura lê localmente os arquivos permitidos pela política, até 20.000 arquivos e 64 MiB, e guarda só caminhos e contagens. Os limites do que é enviado não mudam, e a confirmação mostra a seleção como sempre.

- Um nome como `total()` ou `Conta.total` leva ao arquivo que o declara. Se até seis definições têm o mesmo nome, cada uma vai com o seu caminho.
- Uma pergunta sem nome de código, como `como as chaves expiram?`, vai com as funções dos arquivos que tratam do assunto, mesmo quando o arquivo passa do orçamento. As terminações das palavras não importam, e os termos comuns de programação em português e espanhol também procuram o nome em inglês: `senha` acha `check_password`.
- A pergunta seguinte continua com as mesmas fontes. Quando ela é outra pergunta completa e outro arquivo trata bem mais do assunto, a seleção muda e a confirmação volta a aparecer. Uma função que você citou pelo nome continua sendo o assunto até você citar outra ou usar `/limpar`.
- Perguntas sobre as ligações, como `quem importa src/loja.py?`, `o que src/loja.py importa?` e `existe dependência circular?`, levam só as linhas dos imports e a contagem do escopo inteiro. Para ver o mesmo sem enviar nada, use `/arquitetura src/loja.py`.
- O nome de uma função não precisa de parênteses nem de crases quando o projeto declara a função: `o que faz Default?`, `parse pode falhar?`, `qual a complexidade de route?`, `alguém usa New?` e `posso apagar Default?` levam a definição ou os usos dela. Se a palavra não for o nome de uma função, a pergunta segue como antes.
- Uma comparação, como `compare abrir e fechar` ou `abrir ou fechar: qual usar?`, leva as duas funções.
- Uma pergunta sobre linhas, como `o que fazem as linhas 20 a 60 de src/a.py?` ou `explique src/a.py:20-60`, leva as linhas citadas. Se elas ficam dentro de uma função, vai a função inteira.
- Na conversa, `e o que faz New?` ou `agora explique parse` troca as fontes para a função citada, com uma nova confirmação. `por que erro é nil?` e `explique melhor` continuam com as fontes que já estão lá.
- Uma pergunta curta continua o assunto: depois de `o que faz New?`, `quem chama?`, `tem testes?`, `quando ela mudou?`, `compare com Default` e `mostre um exemplo de uso` buscam as fontes de `New`. A confirmação diz qual é o assunto.
- Quando o assunto continua e só as fontes mudam, as mensagens anteriores vão junto, e a confirmação diz quantas são.
- Com um escopo menor que o projeto, a resposta sobre quem usa ou importa algo recebe o aviso de que o resto não foi lido. Use `/escopo .` para incluir tudo.
- Perguntas que citam uma pasta, como `o que faz a pasta src/web?`, só veem os arquivos dela: a lista, com o esqueleto dos principais, ou as funções de que a pergunta trata.
- Perguntas de uso, como `como eu rodo os testes?`, `quais variáveis de ambiente existem?` e `quais são as dependências?`, levam as partes do README sobre isso, os arquivos de build e as linhas do código que respondem. Um arquivo de dados, como `package.json`, só vai quando a pergunta cita o nome dele, e um aviso diz quais existem.
- Uma pergunta que cita o `README.md` ou um `.md` da pasta `docs` leva o documento. Se ele não couber, vão as partes sobre o assunto e o começo.
- Quando nenhuma palavra da pergunta aparece no escopo, vão o README e o esqueleto do projeto, com um aviso.
- Se nenhum arquivo do escopo escreve o nome, só esse aviso segue para o modelo.
- Um pedido de `/implementar` sem `--alvo` usa a mesma ordem e envia só os arquivos de que o pedido trata.

Um arquivo maior que o limite de leitura ou que o orçamento também pode responder:

- A pergunta sobre uma função envia só o recorte dela, em arquivos de até 768 KiB. O arquivo inteiro é analisado localmente e continua fora do prompt.
- `revise o projeto` lê primeiro as funções dos arquivos com mais de 48 KiB quando os outros deixam espaço para eles. Em um projeto com muitos arquivos, a confirmação lista os grandes que ficaram de fora, e cada um pede uma pergunta própria.
- As funções são reconhecidas em Python, JavaScript, TypeScript, Java, Go, Rust, C, C++, C#, PHP, Kotlin, Swift, Dart e Ruby. Em C, C++, C#, PHP, Kotlin, Swift, Dart e Ruby vão a definição inteira, as sobrecargas e as funções curtas do mesmo arquivo que ela chama, achadas pelo nome. Um nome com mais de seis definições envia as primeiras e a assinatura de outras, e a fonte diz quantas são. Nas demais linguagens, a pergunta usa os arquivos inteiros que couberem.
- Um método de um arquivo citado também vai sem o resto do arquivo, mesmo quando a pergunta não usa parênteses, como em `o que faz vender em loja.ts?`. Se a pergunta escreve `vender()` e o arquivo não declara esse nome, o console avisa em vez de enviar outra coisa.
- Quando o nome existe no projeto e nos testes, a definição do projeto vem primeiro.
- Quando duas a seis definições têm o mesmo nome e não cabem com o que a primeira usa, vão as definições, sem esse apoio. Uma que não couber aparece no aviso, com o arquivo.
- A pergunta sobre uma função declarada dentro de outra envia a função que a contém e avisa disso.
- A pergunta sobre o arquivo, como `Explique src/loja.py`, envia uma visão geral: imports, constantes, cabeçalhos de classe e todas as assinaturas. As funções ligadas à pergunta e as mais curtas entram inteiras enquanto couberem.
- Um arquivo escolhido em `/escopo` usa o orçamento inteiro, como um arquivo citado na pergunta.

Perguntas como `Quem chama total()?`, `Onde TAXA é usada?` ou `Se eu mudar total(), o que quebra?` enviam a definição e os lugares que usam o nome, com testes por último. Em Python, JavaScript e TypeScript, a chamada é comprovada pelos imports, incluindo `require`. Os outros usos são achados pelo nome no código, sem contar comentários e textos, e o aviso lista os que não têm prova do destino.

`Quais testes cobrem total()?` mostra só os usos em arquivos de teste, ou avisa que nenhum chama a função diretamente. Também mostra os testes que chegam a ela por quem a chama, em até três passos, com o nome da função que cada teste usa.

As fontes vêm sempre do último commit. Se um arquivo escolhido foi editado depois, a confirmação avisa que essas alterações não vão na pergunta. O console compara os bytes por conta própria e não executa filtros configurados no repositório.

A confirmação e `/orcamento prever` mostram o que ficou de fora com as mesmas palavras que o modelo lê: definições com o mesmo nome, funções cortadas, arquivos com possível segredo e usos que não couberam. Na CLI, o JSON traz essa lista em `source_notes`.

Uma referência exibida por `/buscar`, como `src/total mensal.py:61`, pode ser usada
diretamente em `/ler`. Na CLI, use `anaconda ler "src/total mensal.py:61" --repo . --scope src`.
No console, você também pode completar o caminho com Tab e acrescentar a linha depois das aspas, como em `/ler "src/total mensal.py":61`.
Informe uma linha positiva que exista no arquivo. Ao indicar apenas o caminho, a leitura começa na linha 1.
`/arquitetura` lê os arquivos do escopo, de até 1 MiB cada, em Python, JavaScript, TypeScript, Go, Rust, Java, Kotlin, C, C++, C#, PHP,
Ruby, Swift e Dart. Em um projeto grande, a tela mostra os totais, os arquivos mais importados e os que mais importam. Use `/escopo PASTA` para ver as ligações uma por uma, ou envie a saída para um arquivo.
Os ciclos que acontecem no carregamento aparecem com o caminho mais curto, separados dos que só existem por causa de um import
dentro de uma função, de `if TYPE_CHECKING` ou de `import type`. Go liga o arquivo à pasta que ele importa. Em Java, Kotlin, C#, PHP e
Swift, um tipo escrito no código liga ao arquivo que o declara. O nome dos módulos vem de `go.mod`, `package.json` e `pubspec.yaml`, lidos só nesta
máquina. `Imports sem arquivo` lista os caminhos que não existem no commit. Imports dinâmicos ou externos podem ficar de fora. `/cobertura` mostra submissões anteriores,
não uma garantia de que todos os problemas foram encontrados.

Dois consoles podem ficar abertos no mesmo projeto. Enquanto um consulta o modelo ou grava, o outro mostra que está esperando a vez e continua sozinho, em até 20 minutos. Ctrl+C desiste da espera. Um comando digitado no terminal também espera. Um script, com a saída de erros em um arquivo ou pipe, recebe na hora o aviso de que o projeto está em uso.

`/doctor` consulta versões locais e executáveis no PATH sem testar autenticação. Para
exercitar o benchmark sem modelo, abra a sessão na raiz do checkout e use
`/benchmark benchmarks/synthetic.json`.

Abra o PowerShell na pasta `ANACONDA`. O uso direto pelo checkout requer Python 3.12 a 3.14 e Git. Para revisar com Codex, a CLI oficial precisa estar no PATH com o login feito pelo operador. No Windows o adaptador usa `codex.exe`, também quando ele foi instalado pelo npm. Se o Git disser que a pasta pertence a outro usuário do computador, o ANACONDA mostra o comando para confiar nela. O provedor opcional `claude-code` usa a CLI nativa instalada pelo operador. [Claude Code e sua autenticação](claude-code.md)

```powershell
python harness.py --help
python harness.py --repo C:\lab\meu-projeto --scope src --plan --budget-bytes 32000 --authorized
```

Substitua o caminho pelo de um repositório autorizado com pelo menos um commit. O escopo é um arquivo ou diretório relativo à raiz. No Windows, `src\web` e `src/web` são o mesmo caminho, e a diferença entre maiúsculas e minúsculas só importa quando dois arquivos têm o mesmo nome. Use `.` para a raiz. O JSON do plano mostra o commit, os módulos, a prioridade, a seleção e as omissões. Essa operação pode ser feita sem conta de modelo.

O índice enumera o escopo autorizado em um commit de `HEAD` e consulta caminho, identificador Git e tamanho dos candidatos. A enumeração é limitada a 50.000 entradas e 16 MiB de listagem. Exceder esses limites interrompe a operação. O índice pode ter mais de 32 entradas. A leitura de uma pasta aceita até 32 arquivos, 48 KiB por arquivo e 96 KiB por lote. Edições sem commit ficam fora da revisão.

Para revisar por partes um arquivo de até 768 KiB, escolha o arquivo com `/escopo src/total.py` e confira `/plano`. Em um arquivo grande, a prévia indica as linhas que cabem no prompt e como continuar. Por exemplo, se o trecho termina na linha 800, use `/plano --da-linha=801`, `/privacidade --da-linha=801` e, para solicitar a revisão depois de conferir a seleção, `/auditar --da-linha=801`. Em inglês, use `--from-line=801`. Na CLI, a opção vale para `--plan`, `--privacy` e o envio. Cada trecho exige a própria autorização.

Se a linha inicial não couber, a prévia explica se o limite é o tamanho do prompt ou o teto de 48 KiB por trecho. Também avisa quando só há linhas em branco na seleção. O comando sugerido permite começar outra prévia na próxima linha com texto. As linhas deixadas de fora continuam sem revisão. Na saída JSON, `excerpt_blocked` indica o motivo e a próxima linha disponível. O console não pula linhas nem envia um trecho por conta própria.

O filtro de privacidade examina localmente o arquivo inteiro. O modelo recebe apenas linhas completas dentro do orçamento do prompt e do limite de 48 KiB. O relatório devolve as citações às linhas do commit e registra o intervalo revisado. Um trecho nunca marca o arquivo inteiro como revisado em `/cobertura`. O recorte por linha exige um único arquivo, sem seleção adicional de alvos e configurações.

A formação do lote prioriza objetos Git novos ou alterados em todo o índice. No lote, o planejamento tenta primeiro o conteúdo ainda não submetido ou alterado, em ordem de pontuação do diretório. Dentro de cada diretório, o número de importadores Python detectados no lote desempata a prioridade. O histórico de submissões é atualizado depois de uma auditoria válida. Para planejar, `--budget-bytes` (alias de `--budget-tokens`) reserva uma unidade por byte UTF-8 do prompt, incluindo o foco escolhido. O plano informa quantos arquivos eram elegíveis, quantos foram lidos e quais couberam no orçamento. [Simulador dos pesos](simulador-anaconda.html)

## Desenvolver com patches

### Criar um projeto Python

Use uma pasta pai existente. Ela pode estar fora do Git. O nome do projeto deve ser um identificador Python em letras minúsculas ASCII, dígitos ou `_`, com até 48 caracteres, sem começar por dígito. Evite nomes reservados e módulos da biblioteca padrão.

Para começar apenas com a estrutura local, execute `anaconda criar soma`. O comando cria a pasta `soma`, inicializa um Git independente e faz um commit local com seis arquivos. O pacote contém `__init__.py`, `__main__.py` e `app.py`. Também são criados `tests/test_app.py`, `README.md` e `.gitignore`. Dentro da pasta, execute `python -m soma` e `python -m unittest discover -s tests`. A estrutura inicial já funciona e não chama o provedor. O diretório de destino deve estar livre.

Para pedir um programa completo desde o início, use a sequência abaixo em outra pasta onde `soma` ainda não exista. A prévia mostra o tamanho do pedido em bytes UTF-8 e os arquivos previstos, sem criar o projeto nem consultar o modelo.

```shell
anaconda criar --previa soma --novo soma/calculo.py "Some inteiros, inclusive negativos. Uma lista vazia deve retornar 0."
anaconda criar soma --novo soma/calculo.py "Some inteiros, inclusive negativos. Uma lista vazia deve retornar 0." --authorized --model gpt-6.3-astra --effort persistent
```

O segundo comando cria a estrutura inicial e solicita uma proposta para `soma/app.py`. O ANACONDA envia o pedido, o módulo inicial e os caminhos novos autorizados. Os arquivos da pasta pai ficam fora desse contexto. A proposta precisa alterar `app.py`, incluir os módulos solicitados e criar um teste de comportamento em `tests/`. Repita `--novo` para até quatro módulos adicionais diretamente em `soma/`. O limite do patch é de seis arquivos, contando `app.py` e o teste.

No console, use `/criar --previa --novo=soma/calculo.py soma Some inteiros`. Retire `--previa` para criar a estrutura e selecionar o projeto na sessão. O console pede confirmação antes do envio. Cancelar o envio ou receber uma proposta rejeitada mantém a estrutura local. Continue com `/implementar --alvo=soma/app.py --novo=soma/calculo.py Some inteiros`.

No terminal, `--repo` em `criar` indica a pasta pai. Para testar e aplicar, indique a pasta **do projeto** e mantenha o mesmo diretório de histórico. No exemplo, continue na pasta pai e substitua `PATCH_ID` pelo ID exibido.

```shell
anaconda patches PATCH_ID
anaconda testar PATCH_ID --repo soma
anaconda aplicar PATCH_ID --repo soma
```

Depois da aplicação, entre em `soma` e rode `python -m soma 3 -2`. O resultado esperado é `1`. Verifique todos os testes com `python -m pytest -q`. Confira os arquivos novos e modificados com `git status --short` antes de fazer um commit.

### Alterar um projeto existente

Escolha um repositório Git com um commit. Os caminhos são relativos à raiz. As opções de implementação também aceitam caminhos do PowerShell, como `.\src\loja.py`. O exemplo considera uma loja com `src/loja.py` e `tests/test_loja.py` já versionados.

```text
/repo C:\projetos\loja
/escopo .
/indexar
/implementar --previa --alvo=src/loja.py --novo=src/desconto.py Aplique 10% a partir de cinco unidades. Teste quatro e cinco unidades.
```

Confira os alvos, as assinaturas de apoio, os testes sugeridos e a estimativa do pedido. A prévia usa `HEAD` e não envia o pedido, não executa o candidato e não cria um registro de patch. Ela também funciona com envio bloqueado pela política do repositório. No shell, a forma equivalente é

```shell
anaconda implementar --previa --repo . --scope . --alvo src/loja.py --novo src/desconto.py "Aplique 10% a partir de cinco unidades. Teste quatro e cinco unidades."
```

| Opção | Efeito |
| --- | --- |
| `--previa` ou `--preview` | Mostrar a seleção local mesmo se `--authorized` estiver presente. |
| `--alvo` ou `--target` | Enviar o conteúdo de um arquivo existente para edição. Repita para vários arquivos. As dependências identificadas por importações Python contribuem apenas com assinaturas públicas. |
| `--novo` ou `--new-file` | Autorizar um módulo Python novo em um diretório existente no escopo. Repita para outros módulos. Com apenas `--novo`, nenhum conteúdo de arquivo existente integra o pedido. |
| `--testes` ou `--tests` | Incluir um alvo pytest adicional após a revisão. Por exemplo, `--testes=tests/test_loja.py`. |
| `--corrigir` ou `--repair` | Partir de uma proposta reprovada nos testes. A seleção vem da proposta anterior. Use sem `--alvo`, `--novo` e `--testes`. |

No console, separe a opção do caminho com `=` ou espaço e coloque as opções antes do texto do pedido. No Windows, o patch segue os fins de linha de cada arquivo: quem está em CRLF continua em CRLF, no commit ou só na pasta. Pressione Tab em `/implementar --alvo=src/` ou `/implementar --testes=tests/` para completar caminhos. Use aspas em um alvo com espaços, como `--alvo="src/loja antiga.py"`. Os alvos adicionais de pytest aceitam caminhos relativos em ASCII sem espaços e seletores como `tests/test_loja.py::test_total`.

Depois de uma pergunta sobre uma função, `corrija isso`, `refatore ela` ou `adicione testes` preparam o patch dessa função. A última resposta vai junto, para o modelo saber qual problema a conversa achou, e a tela mostra o assunto e o tamanho antes de pedir a confirmação. Para receber só uma resposta, use `/perguntar corrija isso`.

A verificação dos testes novos depende do tipo de pedido.

| Pedido | Testes novos |
| --- | --- |
| Corrigir ou mudar o comportamento | Falham no commit atual e passam com o patch |
| Só testes, como `adicione testes para total()` | Passam no código atual |
| Refatorar, simplificar, otimizar ou documentar o código | Passam antes e depois do patch |
| Só documentos, como `atualize o README.md` | Nenhum. O patch vai direto para `/aplicar` |

O patch é testado com pytest. Em um projeto sem arquivos Python, um pedido como `corrija o erro em gin.go` vai como pergunta, e a resposta traz o código para você aplicar. O mesmo vale para um projeto com Python e outra linguagem, quando nenhum teste em Python usa os arquivos do pedido, como em `corrija o desconto em web/preco.ts`. Depois da resposta, `aplique isso` troca a função ou insere uma nova no arquivo. Com `/implementar`, o pedido segue como patch, depois de um aviso.

Um arquivo com mais de 48 KiB, até 768 KiB, também pode receber um patch. Vai só uma parte dele: a função do pedido com as linhas ao redor, o que ela chama, quem a chama no arquivo, os imports e as assinaturas. A confirmação mostra quantas linhas vão. O diff é conferido, testado e aplicado no arquivo inteiro. Uma função longa demais para caber no pedido é recusada, com o que fazer.

As dependências de leitura são limitadas a oito arquivos e a 8 KiB de assinaturas, sem corpos nem valores de parâmetros. A sugestão de até oito testes usa os nomes dos módulos no inventário do escopo. Ela não seleciona testes automaticamente. Sem `--alvo` ou `--novo`, o ANACONDA escolhe os arquivos de que o pedido trata e, se nada no pedido indicar um arquivo, usa a seleção habitual do escopo. Um arquivo com possível segredo fica fora, e a prévia diz qual. Se o pedido trata de um arquivo com mais de 768 KiB, o console diz o nome dele em vez de enviar outros.

Para gerar a proposta, retire `--previa` e confirme o envio no console. No shell, inclua `--repo`, `--scope` e `--authorized` para autorizar a geração. Se você pediu módulos novos, o patch deve criar todos eles e pelo menos um arquivo novo de teste Python. O validador recusa módulos não solicitados, edições em testes existentes e mudanças fora dos alvos. O resultado `VALIDADO` indica que o diff passou pelas verificações estáticas.

### Testar e aplicar uma proposta

Use `/patches` para listar as 100 propostas mais recentes do perfil. Com `/patches PATCH_ID`, consulte o diff, o commit base, o modelo e o esforço solicitados quando disponíveis, além dos resultados já registrados. A consulta abrange o histórico inteiro, funciona fora do Git e não executa o candidato. Os oito primeiros caracteres hexadecimais bastam quando identificam um único patch. Se houver mais de um, use o ID completo com o prefixo `patch_`.

No console, `teste o patch` e `aplique o patch` selecionam a proposta mais recente que aguarda revisão no commit atual, assim como `/testar` e `/aplicar` sem ID. Para escolher outra proposta, inclua o ID em `mostre o patch PATCH_ID`, `teste o patch PATCH_ID` ou `aplique o patch PATCH_ID`. Um pedido no plural mostra a lista. Como o descarte é definitivo, `descarte o patch` com ou sem ID e `/descartar` sem ID mostram o comando para você conferir. Só `/descartar PATCH_ID` efetiva o descarte.

Com `/testar PATCH_ID`, revise o diff completo e confirme com `sim` e o ID solicitado. Se houver mais de um patch com o mesmo ID curto, o console pede o ID completo, inclusive o prefixo `patch_`. O teste novo deve falhar na base e passar com a mudança, ou passar nas duas se o pedido mantém o comportamento. Cada versão roda em uma árvore de trabalho descartável. Os testes adicionais também precisam passar. A execução usa sua autoridade local. Revise o código antes de autorizá-la.

O resultado só conta quando o próprio pytest termina e informa seu código. Um processo encerrado antes disso é recusado, mesmo com código 0. Uma interrupção na base também invalida o resultado. Para demonstrar a falha de uma correção, a base precisa apresentar uma falha de teste ou de coleta nos alvos solicitados.

No candidato, todos os testes novos e os alvos adicionais escolhidos precisam ser coletados, executados e aprovados. Uma seleção vazia, um teste obrigatório pulado, excluído da seleção ou marcado como falha esperada invalida a verificação. Quando a base consegue coletar os casos de um arquivo novo, o candidato precisa executar os mesmos casos, inclusive os parâmetros. A comparação usa resumos temporários na árvore descartável. Os identificadores dos casos não são gravados no recibo. Candidato e pytest compartilham o processo, por isso a revisão do diff continua necessária.

Se a verificação passar, `/testar` mantém o patch `VALIDADO` e os arquivos do projeto intactos. O histórico guarda a hora e os códigos de saída da última verificação bem-sucedida. Por exemplo, `base 1 · candidato 0` indica que o teste detectou o problema na base e passou após a mudança. Uma reprovação muda o estado para `REJEITADO`. Para gravar a mudança, use `/aplicar PATCH_ID` e reveja o diff. O ANACONDA repete os testes antes de alterar a árvore de trabalho, sem fazer commit. Nenhum dos dois comandos pede outra resposta ao modelo.

Propostas antigas podem ter um resultado salvo sem o plano de testes. Nesse caso, `/testar` recusa a execução e `/aplicar` avisa que a aplicação será feita sem rodar testes. A confirmação com o ID continua obrigatória, inclusive com `--yes-i-reviewed` no shell. Para verificar a mudança antes de aplicá-la, gere uma nova proposta com `/implementar` e indique os testes com `--testes=CAMINHO`.

Se algo interromper a gravação dos arquivos antes da decisão final, o ANACONDA tenta restaurar os originais e avisa se algum deles precisar de revisão. Se a aplicação já estiver confirmada no histórico, os arquivos aplicados ficam no projeto.

Depois de uma interrupção, confira `git diff`, `git status` e `/patches PATCH_ID`. Se o histórico estiver indisponível, o ANACONDA preserva os arquivos até você poder conferir a decisão. Para um patch ainda `VALIDADO`, repita `/aplicar PATCH_ID`. O programa reconhece alterações já concluídas, inclusive exclusões, e completa as restantes após nova revisão. Ele recusa mudanças locais incompatíveis, inclusive diferenças na permissão de execução registrada pelo Git. Um arquivo salvo manualmente com o mesmo resultado esperado pode ser indistinguível de uma gravação do patch.

Sem terminal interativo, `testar` e `aplicar` exigem `--yes-i-reviewed PATCH_ID` com o ID completo da proposta revisada. Em uma sessão iniciada com `--console`, a confirmação vale somente para o comando inicial. Enter ou Ctrl+C na confirmação do ID cancela a operação.

Para medir mudanças no próprio ANACONDA, use a [prévia do ciclo de autoevolução](auto-rsi.md#planejar-sem-enviar).

### Corrigir uma proposta reprovada

Se o teste novo falhar no commit base e a suíte também falhar no candidato, ou se uma refatoração quebrar um teste que passava na base, consulte o diagnóstico com `anaconda patches PATCH_ID`. Para tentar novamente no projeto `soma` do exemplo, use a mesma pasta pai e substitua `PATCH_ID` pelo ID rejeitado.

```shell
anaconda implementar --previa --repo soma --scope . --corrigir PATCH_ID "Some os valores dos argumentos, inclusive os negativos, em vez de contar os itens."
anaconda implementar --repo soma --scope . --corrigir PATCH_ID "Some os valores dos argumentos, inclusive os negativos, em vez de contar os itens." --authorized
```

No console, use `/implementar --previa --corrigir=PATCH_ID PEDIDO`. O ANACONDA confere o registro, o commit base, o escopo, a política atual e a privacidade do diff. O escopo precisa incluir os arquivos de produção e os testes do diff anterior. Falhas de infraestrutura, tempo esgotado e propostas que falharam apenas na validação estática exigem um pedido novo.

Ao autorizar, você envia a nova orientação, o contexto de produção selecionado e o diff reprovado, incluindo o teste. O ID local e a saída bruta do pytest ficam no histórico local. O modelo deve devolver uma correção para os mesmos arquivos de produção. O ANACONDA recoloca os blocos de teste originais, valida o diff completo e registra uma nova proposta com ID próprio. O registro anterior é preservado. Revise e teste o novo ID antes de aplicar.

Em uso direto pelo shell, `criar` com pedido e `implementar` devolvem código `1` para uma proposta rejeitada. Quando `criar` já tiver criado a estrutura inicial, ela continua disponível para o próximo pedido.

## Perguntas, contexto e cache

Ao abrir `anaconda`, você pode conversar usando somente o que digitar. Para incluir código, selecione o repositório e o escopo ou use `/contexto on` no diretório atual. A confirmação vale para as perguntas seguintes com aquela seleção e configuração. Alterar o commit, escopo, política, modelo, provedor, foco, programa ou orçamento, assim como trocar ou desvincular o caso, inicia uma nova conversa. Selecionar o mesmo caso mantém a conversa. Após `/retomar`, a próxima pergunta volta a mostrar as fontes para confirmação. Só as respostas de uma auditoria passam pela validação de citações e entram no Ledger.

Para obter uma resposta em um script, use `anaconda perguntar "texto" --format json`, uma pergunta entre aspas ou a opção `--prompt`. A opção `--authorized` de um comando inicial autoriza somente aquela ação. O texto vai para a saída padrão. Com `--format json`, a saída inclui `answer`, `selected`, `commit`, `prompt_bytes` e `provider_usage`.

```shell
anaconda "Como funciona /plano?"
anaconda --repo . --scope src --authorized --prompt "O que estes módulos fazem?" --format json
```

O console prepara a seleção de fontes em memória e verifica o commit e a política a cada envio. Cada pergunta admite até 256 KiB e precisa caber no orçamento. A seleção geral de fontes ocupa até metade dos bytes disponíveis após as instruções. Ao citar um arquivo ou uma função como `nome()`, a seleção pode usar o espaço que sobra após as instruções e a pergunta. A busca por nome em um diretório exige uma declaração no lote autorizado.

Para selecionar a função de uma linha específica, defina `/escopo src/loja.py`
e use `/fatiar 12`. Veja como indicar [caminhos e linhas em uma pergunta](context-search.md#caminhos-e-linhas).

O histórico comporta até oito pares completos e até 1 MiB em UTF-8. Esse limite inclui o texto dos trechos compactados. Os trechos também têm um limite conjunto de 4.096 bytes após a serialização em JSON. Alterar a seleção de fontes exige nova confirmação. Quando a próxima pergunta precisa de espaço, o harness descarta os pares mais antigos. Se a própria pergunta com as fontes obrigatórias exceder o limite, o console informa o erro.

Para conferir o tamanho antes de enviar, use `/orcamento prever Como funciona total() em src/loja.py?`. A prévia usa a mesma seleção e o mesmo ajuste ao limite da pergunta real. Mostra o commit, os arquivos e as linhas que cabem, além dos bytes UTF-8 das instruções com a pergunta, das fontes e do histórico. A prévia é local, dispensa o cliente do provedor e preserva a conversa. O envio seguinte verifica de novo o commit, a política e a autorização. Para uma prévia avulsa no terminal, execute `anaconda orcamento prever "Como funciona total() em src/loja.py?" --repo . --scope src`.

Para incluir uma contagem local, use `/orcamento tokens TEXTO` ou `anaconda budget tokens "TEXTO"`. O cálculo considera a prévia completa, já ajustada ao orçamento. Se a biblioteca opcional `tiktoken` e o vocabulário `cl100k_base` estiverem disponíveis localmente, o resultado mostra esse método. Caso contrário, a estimativa divide os bytes UTF-8 por quatro e arredonda para cima. A prévia não baixa o vocabulário. O provedor pode usar outro método. Use `/tokens` para consultar o consumo informado.

No console, `/limpar manter 0` remove os turnos e os trechos compactados, inclusive a última resposta disponível para `/copiar`, e preserva as fontes aprovadas. Use `/limpar manter 2` para conservar apenas os dois turnos mais recentes. O valor pode ir de 0 a 8. As medidas da última resposta continuam disponíveis em `/cache`.

Confira [como ler as linhas selecionadas](context-search.md#linhas-do-prompt) e identificar o que ficou de fora do recorte.

`/cache` mostra o limite em bytes UTF-8 e o tamanho do último prompt com resposta aceita, incluindo sua serialização após o ajuste ao orçamento. Também mostra os bytes do texto do contexto Git e do histórico em memória, as reutilizações locais e os tokens de entrada, saída e cache informados pelo provedor na última resposta. Os bytes de contexto e histórico medem cada texto em memória. Se uma pergunta falhar na mesma conversa, a medida anterior continua disponível até que você use `/limpar` ou mude o contexto. A troca de provedor descarta imediatamente os turnos e a aprovação das fontes, mesmo que você volte ao provedor anterior. As métricas da última resposta continuam disponíveis. O Codex decide o reaproveitamento do prefixo. O Claude Code controla o cache na CLI nativa. A elegibilidade depende do modelo e do tamanho do prefixo. Um zero é um valor informado pelo provedor. A indicação “não informado” significa que a medida ainda não existe ou que o contador está ausente ou inválido.

`/tokens` e o Markdown exportado mostram o uso informado pelo provedor. As contagens de leitura, criação e gravação do cache aparecem separadamente. Quando o provedor informa `reasoning_output_tokens`, a contagem de raciocínio aparece junto à de saída. O valor zero é preservado. No Markdown, um campo ausente ou inválido aparece como “não informado”.

### Pedidos que não vão ao modelo

O modelo só lê e escreve texto. Uma linha que pede apenas uma destas coisas recebe a resposta na hora, sem envio:

- `rode os testes`, `faça um commit`, `git status`, `apague src/velho.py` ou `renomeie a.py para b.py`: o ANACONDA não executa isso e mostra o comando para outro terminal.
- `mostre src/loja.py`, `procure por desconto`, `quais arquivos existem?`, `use a pasta src`, `mostre o patch`, `copie a resposta` ou `nova conversa`: o console faz o mesmo que `/ler`, `/buscar`, `/escopo`, `/patches`, `/copiar` e `/limpar`.
- `desfaça a última mudança`: mostra os arquivos do último patch aplicado e o comando do Git que os devolve ao commit.
- `aplique isso` troca uma função pelo nome ou insere uma nova em um arquivo existente. Para inserir, o console usa o arquivo da conversa indicado junto ao bloco de código ou o único compatível. Se houver dúvida, escolha o bloco e o caminho com `aplique o código 2 em src/preco.ts`. Para inserir um método, inclua a classe na resposta quando houver mais de uma. Se a resposta trouxer duas versões da mesma função, escolha uma pelo número do bloco. O console mostra o diff e pede `sim`. Mudar de repositório ou de commit entre a prévia e a confirmação cancela a gravação. Nenhum teste roda. Use `desfaça` no mesmo repositório para restaurar os arquivos enquanto estiverem como o console os deixou. Código abreviado com `...`, nomes repetidos e funções alteradas depois do commit são recusados. Em Python, a mudança continua sendo um patch com teste.
  Em JavaScript, TypeScript, Go, Rust e Java, antes de propor uma inserção, o console confere a sintaxe do arquivo resultante e procura conflitos de nomes no próprio arquivo. Uma variável local de outra função pode ter o mesmo nome. Em Rust, inclua o bloco `impl` para indicar o destino de uma função associada sem `self`. Se o parser estiver indisponível, use `/copiar` para revisar o bloco à mão. A verificação não executa o código. Ainda é preciso compilar e testar o projeto.
- `troque o modelo`, `use o claude`, `mude o idioma para inglês`, `quantos tokens usei?` ou `onde fica o histórico?`: indica o comando ou responde.

`crie o arquivo loja/datas.py com uma função hoje` prepara um patch com o módulo novo. Para outro tipo de arquivo, como `web/util.ts`, o pedido vai como pergunta, e `/copiar 1 web/util.ts` grava o código da resposta e cria a pasta quando ela falta. Uma frase com mais do que isso, como `por que os testes falham?`, continua indo ao modelo. Use `/perguntar TEXTO` para enviar qualquer texto.

### Incluir o código em uma pergunta

O console abre com as fontes Git desligadas. Ao perguntar por uma função, um arquivo ou uma mudança deste repositório, como em `explique total()` ou `revise o último commit`, ou por um assunto que o código trata, como em `onde a senha é validada?`, o console mostra as fontes e pede confirmação. Digite `sim` para enviar. Com Enter, nada vai: repita a pergunta para enviar só o texto, sem o código. Depois de um `/contexto off`, o console não oferece as fontes até `/contexto on` ou `/limpar`.

Quando a pergunta cita outro repositório, como em `explique total() no repositório loja`, o console procura uma cópia local com esse nome e oferece o código dela, com o caminho na confirmação. Se outras fontes já estão ligadas, ele indica o `/repo CAMINHO` em vez de responder com o código errado. Para só ver um arquivo, escreva `abra src/loja.py`: a leitura é local e nada é enviado.

Uma pergunta sobre o projeto inteiro, como `o que este projeto faz?` ou `como ele é organizado?`, leva o começo do `README.md`, as pastas com as linguagens de cada uma e o esqueleto dos arquivos de entrada e dos mais importados. Uma pergunta sobre defeitos ou riscos, como `tem algum bug?`, leva o código que uma revisão leria primeiro. Se o escopo é pequeno e cabe no pedido, os arquivos vão inteiros. Depois de uma pergunta sobre uma função, `tem algum bug?` continua sendo sobre ela: escreva `o projeto` para mudar de assunto.

Uma pergunta sobre uma classe ou outro tipo, como em `o que é a classe Caixa?`, leva a declaração, os campos e os métodos curtos, em vez de arquivos inteiros. Se o tipo for longo, os métodos longos vão só com a assinatura, e o console avisa. Quando vários arquivos declaram o mesmo nome, cite um deles para escolher: `o que é a classe Caixa em src/loja.py?`.

Uma pergunta sobre um valor, como `qual é a porta padrão?`, `quantas tentativas ele faz?` ou `o que acontece se o arquivo passar de 48 KB?`, leva primeiro as linhas que dão esse valor: constantes, opções, `#define` e variáveis de ambiente com um valor padrão. O aviso mostra o arquivo e a linha.

Respostas soltas, como `sim` sem nenhuma confirmação aberta, e IDs copiados da tela não viram perguntas. O console explica o que são e indica o comando.

Fora do console, `anaconda perguntar "explique total()"` envia só a pergunta e avisa quando ela trata do código. Para incluí-lo, use `anaconda --repo . --scope . --authorized perguntar "explique total()"`.

Se a pergunta diz para não enviar nada, ela não é enviada. Use `/buscar` ou `/ler` para ver o código localmente.

### Quando o provedor falha

Uma queda rápida da conexão não perde a resposta, e a linha de espera mostra `O Codex está reconectando (2 de 5)`. O Codex tenta de novo sozinho, e o ANACONDA espera o fim do pedido. Com o Claude Code, a conversa e os pedidos de patch aceitam duas novas tentativas. A revisão formal continua com um único pedido.

Quando a falha continua, o console diz o motivo e o próximo passo: limite de uso do plano com a hora em que ele volta, cota ou crédito no fim, login vencido, modelo sem acesso, pedido maior que a janela, serviço fora do ar, internet, erro no `config.toml` do Codex ou versão antiga do cliente. O texto original do provedor não aparece nem fica gravado. A seta para cima traz a pergunta de volta, e `tente de novo` repete o que falhou, também depois de um `/login`. Depois de três falhas seguidas do serviço, o console espera um minuto e mostra quanto falta.

Se o disco encher ou outro programa prender o histórico local durante a espera, a resposta aparece mesmo assim, com um aviso de que o recibo não foi gravado.

`/tentativas` mostra o motivo de cada falha. Uma tentativa `sem fim registrado` é de um console que foi fechado no meio da resposta.

### Colar um erro

Cole a mensagem inteira na pergunta, com ou sem um texto antes, como em `por que dá esse erro?`. O console encontra os lugares do projeto e envia a função em volta de cada um, com um aviso que lista os arquivos e as linhas. Ele lê os formatos do Python, pytest, mypy, Ruff, Node.js, ESLint, TypeScript, Vite, Java, Maven, .NET, C e C++, Go, Rust, Ruby e PHP. O caminho pode ser o de outra pasta ou de outro computador, como `C:\Users\ana\loja\src\a.py`: basta que o fim dele aponte para um único arquivo do commit. As linhas que o PowerShell acrescenta, como `No linha:1 caractere:1` e `CategoryInfo`, não atrapalham a busca.

- Se o programa rodou com edições sem commit, o número da linha pode ser outro. O console procura no commit o código e a função que o erro mostra, usa a linha certa e avisa qual era o número. Quando o commit não tem aquele código, o aviso diz isso.
- Uma mensagem longa vai sem as repetições: o começo, o fim e cada tipo de erro. O corte acontece quando ela passa de metade de `/orcamento`, e o console mostra quantas linhas vão.
- Escreva `corrija esse erro:` antes da mensagem para pedir um patch. Os arquivos do erro viram o alvo. Se só um teste aparece, o alvo é o código que ele importa.
- Se a mensagem fala de um programa ou pacote que falta, como `No module named 'flask'` ou `não é reconhecido como nome de cmdlet`, a resposta usa as instruções de instalação do projeto, quando as fontes estão ligadas. Um pedido de correção também vai como pergunta, porque um patch não instala nada.
- Um arquivo novo só entra depois do commit. O console avisa quando o arquivo citado está na pasta e ainda não tem commit.

### Perguntar sobre o que mudou

Uma pergunta sobre mudanças envia só as linhas mudadas, com as removidas e o trecho em volta delas:

| Pergunta | O que vai |
| --- | --- |
| `revise o último commit` | A diferença entre o commit atual e o anterior |
| `revise os últimos 3 commits` | Uma única diferença com os três |
| `revise o commit HEAD~2` ou `revise o commit 1b228dc` | A diferença daquele commit |
| `revise minha branch` ou `o que mudou em relação à main?` | Tudo desde o ponto em que a branch saiu da `main` |
| `o que mudou desde v1.2?` | Tudo desde a tag, a branch ou o commit citado |
| `o que mudou hoje?`, `nesta semana` ou `nos últimos 3 dias` | Tudo desde o começo do dia, pelo relógio deste computador |
| `o último commit quebra algo?` | As mudanças e os lugares fora delas que usam as funções alteradas ou removidas |
| `o que mudou em src/loja.py no último commit?` | Só as mudanças do arquivo, da pasta ou do nome citado |
| `quando total mudou?` ou `histórico de src/loja.py` | Até seis commits que mudaram a função, a classe ou o arquivo, e as linhas do mais novo deles |
| `quem mudou total?` | O mesmo, com o nome do autor de cada commit |

Nas fontes, `+12|` marca a linha 12 nova, `-|` uma linha removida e `12|` uma linha sem mudança. Uma mesclagem é comparada com o primeiro pai. A confirmação mostra a mensagem do commit, que também é enviada, e diz o que ficou fora por tamanho, política ou tipo de arquivo. De arquivos removidos, movidos sem mudança ou sem texto vai só o nome.

As duas versões de cada arquivo passam pela política e pela verificação de privacidade. Um possível segredo na versão atual ou na anterior deixa o arquivo inteiro fora, mesmo quando o commit só removeu o segredo.

Um pedido de alteração, como `corrija o bug do último commit`, usa os arquivos que mudaram como alvos do patch e informa ao modelo as linhas novas.

Alterações sem commit não são enviadas. Ao pedir `revise minhas mudanças` com arquivos alterados ou novos, o console informa quais são e o próximo passo.

### Investigar código Java

Use `/perguntar Confira calcular() em src/contas/Total.java` no console com o repositório e o escopo selecionados, ou passe a mesma pergunta em `--prompt`. O contexto vem do commit Git autorizado. As propostas de código para esse arquivo são pedidas em Java.

Com JDK 17 ou superior no PATH, o ANACONDA encontra declarações por nome. Se o nome aparecer em arquivos diferentes, cite o caminho. Em um único arquivo, o contexto inclui as sobrecargas do nome escolhido. Quando o arquivo completo exceder o orçamento, o recorte inclui o pacote, os imports e os métodos por linhas originais se couberem.

Se o executável `java` estiver ausente, a conversa pode localizar métodos com a gramática Java instalada com o console. Por exemplo, pergunte `O que faz total()?` ou cite `Loja.total`. Nesse modo, a seleção de auxiliares do mesmo arquivo é por nome. O JDK continua necessário para o rastreamento de dependências Java, nomes qualificados de classes aninhadas e identificadores escritos com escapes Unicode. Quando o recorte não estiver disponível, indique um arquivo Java que caiba inteiro no orçamento.

Em instalações a partir do código-fonte, o ANACONDA tenta compilar o próprio analisador uma vez por processo e reutiliza as classes em memória. Isso também funciona em distribuições modulares do Java 17 ou superior que incluem `jdk.compiler` sem o executável `javac` ou o arquivo `lib/ct.sym`. O par `java` e `javac` de atalhos do sistema, como o `javapath` do Windows, também pode compilar o analisador sem expor a pasta do JDK. Se a compilação não estiver disponível, o ANACONDA tenta executar o analisador pelo fonte. Os arquivos do repositório entram como texto para análise. As operações que exigem o JAR verificado continuam a exigir esse arquivo.

Para pedir uma proposta de método ainda inexistente, use um único arquivo Java e marque o nome diretamente. Por exemplo, use ``/perguntar Implemente um novo método normalizar() em src/contas/Total.java`` ou ``/perguntar Implemente um novo método `normalizar` em src/contas/Total.java``. Se `/escopo` já aponta para o arquivo Java existente no commit, basta ``/perguntar Implemente um novo método normalizar()``. Também são aceitas as formas `novo metodo` e `new method`. Os demais métodos citados continuam sendo procurados no commit. Sem outro método existente para orientar um recorte, o arquivo precisa caber inteiro no orçamento e respeitar os limites de captura.

Para uma classe em um novo arquivo, use o nome da classe no pedido e cite as fontes existentes de referência. Por exemplo, use `/perguntar Proponha uma classe Java chamada Validador. Mostre o código.` com o escopo de referência selecionado.

Ao citar um único arquivo e um método pelo nome simples, a conversa pode reutilizar um recorte das linhas já autorizadas se, numa pergunta posterior, o arquivo inteiro exceder o orçamento mesmo depois de descartar o histórico.

Use ``/perguntar Confira o método `Total.Interno.calcular` em src/contas/Total.java`` para selecionar as sobrecargas declaradas em uma classe específica. Escreva a cadeia de classes sem o pacote. Essa forma exige o JDK e recorta a declaração por linhas originais. Se o nome ou a classe for ambíguo, a CLI pede um alvo mais específico antes de enviar. Perguntas com `calcular()` continuam buscando pelo nome simples.

Ao citar um método qualificado e seu arquivo `.java`, você também pode citar um único arquivo `.py` de referência do mesmo escopo autorizado. A prévia identifica o arquivo de referência, que entra inteiro no orçamento junto com o recorte numerado em Java.

Para investigar um arquivo Java entre 48 e 96 KiB, selecione o próprio arquivo com `/escopo` e cite o mesmo caminho junto de um método qualificado. O JDK analisa o blob inteiro localmente. A confirmação mostra o recorte numerado sujeito ao orçamento da conversa e ao limite de 48 KiB.

Em um único arquivo Java, o recorte de um método estático pode incluir declarações auxiliares privadas estáticas da mesma classe quando houver espaço. A linha `linhas candidatas auxiliares:` do bloco marca os intervalos encontrados por nome e aridade. Confira a compatibilidade dos tipos ao analisar essas chamadas.

Quando o método consiste em retornar diretamente um campo privado, estático e final da mesma classe, o recorte pode incluir a declaração do campo se ela estiver isolada em uma linha e tiver valor literal. O campo `field_candidate_lines` marca a linha da declaração candidata.

As propostas são devolvidas como texto. Inspecione a alteração e use as ferramentas do projeto para compilar e testar.

### Recortar uma função Python

Ao citar uma função com assinaturas contíguas de `typing.overload` e uma única implementação concreta, o recorte mantém as linhas da implementação. Dependendo do orçamento, o recorte ampliado inclui imports e atribuições simples de módulo lidas pela função, como uma tupla de valores padrão ou uma sentinela criada com `object()`. O seletor reconhece referências escritas entre aspas nas anotações de parâmetros e retorno e pode incluir imports em guardas `typing.TYPE_CHECKING` inequívocas.

Uma declaração simples como `V = typing.TypeVar("V")` pode entrar junto do import que identifica `typing`, quando a função usa `V` e há espaço para o grupo inteiro.

Uma tabela literal criada por `types.MappingProxyType` pode entrar junto do import da fábrica. A seleção exige vínculos inequívocos e verifica se o grupo cabe no contexto serializado.

Se o arquivo exceder o orçamento, a conversa verifica se as inicializações usadas pela função ou por um auxiliar direto cabem junto com o recorte. Uma cadeia local como `total() → subtotal() → preco()` também pode incluir a definição de `preco` e o estado que ela lê. A seleção exige chamadas diretas em retornos simples, sem ambiguidade de nomes. Uma definição com o mesmo nome de um parâmetro continua de fora.

O grupo adicional precisa caber inteiro no pedido. Um chamador citado na pergunta ou uma dependência já selecionada em outro arquivo mantém a prioridade. Para conferir as linhas antes da confirmação, use `/orcamento prever Como funciona total() em src/loja.py?`. O ajuste é local e dispensa outra chamada ao provedor.

Em uma leitura como `sum(fees["today"]["tax"])`, o recorte acompanha até duas posições de listas e dicionários literais. Isso permite mostrar a inicialização feita por um apelido, por um método guardado ou por uma função que repassa o argumento a outro auxiliar. O mecanismo também reconhece índices negativos quando o tamanho da lista é conhecido.

Uma cópia rasa com `.copy()` pode compartilhar uma lista interna com a coleção de origem. Por isso o recorte procura escritas nessa lista até o momento do cálculo. Se a pergunta usa um total já calculado, uma escrita posterior na lista pode ficar de fora da prévia.

A seleção é estática. Se uma coleção for substituída, uma chave for dinâmica ou o destino da chamada for ambíguo, o recorte pode omitir uma escrita ou trazer outras posições. Confira a prévia e consulte as linhas do commit antes de decidir.

Para investigar um arquivo Python de até 64 KiB, selecione o próprio arquivo com `/escopo` e pergunte por uma única função. Se o arquivo passar de 48 KiB, o contexto é enviado como um recorte numerado da função, limitado a 48 KiB e sujeito à confirmação e ao orçamento da conversa.

### Recortar uma função TypeScript ou JavaScript

A instalação padrão inclui o parser. Use um ambiente virtual fora do repositório analisado. Cite um arquivo `.ts`, `.tsx`, `.js`, `.jsx`, `.mjs` ou `.cjs` e uma função com `nome()`, como em `/perguntar Confira formatar() em src/formatar.ts`. Quando `/escopo` já aponta para o arquivo, basta mencionar a função.

Se o arquivo exceder o orçamento, o recorte mantém as sobrecargas e a declaração do commit com as linhas originais. Os imports entram quando há espaço e podem ser reduzidos em perguntas seguintes, conforme o orçamento. A seleção abrange funções de nível superior e funções atribuídas a uma única constante ou a `exports.nome`. Um `require` com texto literal vale como import. Se o parser estiver indisponível, indique um arquivo que caiba inteiro ou aumente o orçamento.

### Recortar uma função Go

Cite um arquivo `.go` e uma função de nível superior, como em `/perguntar Confira grupos() em src/grupos.go`. Se o arquivo não couber inteiro, o console recorta a função e orienta o provedor a propor código em Go.

O recorte inclui imports vinculados ou um auxiliar direto e inequívoco do mesmo arquivo quando há espaço. Com um orçamento menor, pode enviar só a função alvo. Métodos com receiver, nomes ambíguos e arquivos com sintaxe inválida requerem uma seleção de arquivo que caiba inteira.

### Recortar uma função Rust

Cite explicitamente um arquivo `.rs` e uma função livre de nível superior, como em `/perguntar Confira copiar() em src/copiar.rs`. Se o arquivo exceder o orçamento, o recorte mantém a função e seus atributos nas linhas originais. Para métodos, funções em módulos internos, alvos ambíguos, sintaxe inválida ou parser indisponível, selecione um arquivo que caiba inteiro ou aumente o orçamento.

## Configurações versionadas

```shell
anaconda ler pyproject.toml --repo . --include-config
anaconda --repo . --scope .github/workflows --include-config --authorized --privacy
anaconda --repo . --scope anaconda_harness/schema.json --include-config --authorized --index
```

`--include-config` e `/config on` habilitam arquivos JSON, TOML ou YAML escolhidos por caminho. O escopo literal `.github/workflows` inclui seus arquivos YAML diretos. Um escopo amplo como `.` conserva o inventário padrão de código.

Na conversa, citar o caminho de um JSON, TOML, YAML, `.properties` ou `go.mod` na pergunta seleciona as linhas não vazias do arquivo, numeradas e sujeitas à confirmação. Isso também funciona com `/config off`, que exclui caminhos ocultos. O contexto inclui cada arquivo uma vez e avisa quando um dado citado não foi localizado. Ao reduzir o contexto, o harness preserva os dados pedidos e os avisos de ausência. Se o obrigatório ultrapassar o orçamento, o envio para e você pode conferir o tamanho com `/orcamento prever TEXTO`.

Arquivos de dados nomeados apenas por um literal de caminho no código, como `open("config/limites.json")`, só entram com `--include-config` ou `/config on` e se houver espaço. Para um alvo Go, a inclusão automática do `go.mod` mais próximo se limita à linha `go X.Y`. O pedido explícito do arquivo na pergunta tem prioridade.

Continuam ativos os filtros de nomes sensíveis, política, objetos Git, links, tamanho, codificação e privacidade. A leitura local passa pelo filtro de conteúdo. Regras AST trabalham com Python. A análise de uma configuração depende de leitura textual ou da revisão autorizada do lote.

## Política e privacidade

As regras pertencem ao perfil de dados escolhido em `--ledger-dir` e à raiz canônica do repositório. O operador deve usar o mesmo perfil ao planejar e executar. Este exemplo autoriza a leitura de `src`, exclui `src/privado` e bloqueia todo envio. A gravação substitui a política anterior.

```powershell
anaconda --repo C:\lab\meu-projeto --set-policy --allow-path src --deny-path src/privado --send-mode deny --authorized
anaconda --repo C:\lab\meu-projeto --policy --authorized
anaconda --repo C:\lab\meu-projeto --scope src --privacy --authorized
```

Os caminhos são literais, relativos à raiz e comparados por componentes. Repita `--allow-path` ou `--deny-path` para informar várias regras. A negação tem precedência. Para permitir envio, substitua a política informando seus caminhos e `--send-mode allow`. Cada auditoria continua exigindo autorização do operador. O perfil inicial admite o escopo explícito da chamada. Um perfil separado tem regras próprias.

Um caminho permitido é exato. A CLI preserva a grafia das regras mesmo quando só existe uma pasta parecida no commit atual. Por exemplo, `--allow-path SRC` permite `SRC`, mas não `src`. Uma exclusão também cobre as outras grafias do mesmo nome, incluindo maiúsculas, minúsculas e acentos gravados de forma composta ou decomposta, como ocorre em commits feitos no macOS. Arquivos como `senhas.py` e `credenciais.json` ficam fora da seleção, assim como `passwords.py`.

Se a raiz ou uma regra contiver dados que a verificação considera sensíveis, a tabela de políticas guarda um resumo SHA-256 desse caminho. Nas regras, guarda também o número de componentes para comparar somente o prefixo correto. A prévia mostra `[caminho oculto]` no lugar da regra. Duas regras ocultas diferentes continuam exigindo confirmações distintas. Os relatórios e as investigações guardam também o resumo do conjunto de regras. Se uma regra oculta mudar, a investigação pede uma nova autorização e cada relatório permanece vinculado às regras vigentes na revisão.

O resumo permite comparar caminhos, reconhecer repetições e testar nomes previsíveis. Evite incluir segredos em nomes de arquivos e opções do shell. A leitura de uma política antiga preserva o banco. Ao substituí-la com `--set-policy`, a nova gravação usa o formato protegido. Isso não apaga dados antigos de cópias, páginas livres ou históricos externos. Use a versão atual do harness para reabrir perfis com regras ocultas.

A análise local e a auditoria precisam registrar a raiz e o escopo. Se a verificação detectar um dado sensível em um desses caminhos, a operação para antes de gravar o relatório ou chamar o provedor. Para prosseguir, retire o dado do caminho e confira a seleção com `--privacy`.

Quando um nome sensível aparece em um arquivo dentro de um escopo maior, `--analyze` omite o arquivo e conta a omissão em `privacy`. Uma auditoria que incluir esse arquivo é bloqueada. Se o arquivo ficar fora do limite de bytes, o plano salvo oculta seu nome e conserva a contagem. A verificação alcança também os nomes usados como chaves nos mapas de cobertura.

Se o banco do histórico local estiver danificado, interrompa o uso do perfil. Em um perfil criptografado, restaure a pasta inteira a partir de uma cópia protegida. Em um perfil comum, restaure uma cópia ou mova o banco para começar outro histórico. O histórico novo não contém a política anterior. Defina a política de novo antes de permitir envios.

### Criptografia do perfil

A proteção é opcional. O mesmo comando cria um perfil criptografado ou converte o banco e o diário do RSI de um perfil já existente. Antes de converter, feche as outras janelas que usam o perfil e faça uma cópia protegida de toda a pasta. Reserve espaço para a cópia criptografada. Na pasta do projeto, execute o comando abaixo.

```sh
anaconda --encrypt-profile
```

1. Confira a pasta mostrada na tela. O padrão é `.anaconda` no diretório atual. Para escolher outra, use `anaconda --encrypt-profile --ledger-dir CAMINHO` e repita `--ledger-dir CAMINHO` nos próximos comandos.
2. Confirme com `sim` em português ou `yes` em inglês. Digite duas vezes uma senha exclusiva, de pelo menos 15 caracteres. O terminal oculta a digitação e preserva espaços. Evite o prefixo reservado `x'`. Guarde a senha num gerenciador de senhas. **Não há recuperação de senha nem chave de emergência.**
3. Execute `anaconda rsi status` para conferir a cadeia do diário. O console pede a senha uma vez por sessão. Cada processo que precisa do perfil pede a senha pelo terminal. A ajuda e a versão continuam disponíveis. Jamais inclua a senha em argumentos, arquivos, variáveis de ambiente ou perguntas ao modelo. A entrada por pipe é recusada.

O SQLCipher 4 usa AES-256-CBC e autentica cada página com HMAC-SHA512. A derivação da chave usa PBKDF2-HMAC-SHA512 com 256.000 iterações e um valor aleatório por banco. O driver nativo recebe a senha diretamente na memória, sem inseri-la em comandos SQL. Um perfil protegido exige o driver `sqlcipher3` incluído na instalação.

O banco `review-ledger.sqlite3` guarda histórico, políticas, propostas, recibos e o diário do RSI. A conversão confere o esquema e a integridade do banco, preserva a cadeia de registros e verifica a cópia criptografada antes de substituir o original. O arquivo `rsi/diario.jsonl` é removido depois da troca se continuar inalterado. Use `anaconda rsi status --format json` para consultar o resumo. Perfis sem criptografia continuam usando o arquivo JSONL.

A segunda camada cifra o texto do cofre, o conteúdo do diário e campos selecionados de relatórios, achados, propostas, políticas, recibos e sessões. O PyNaCl usa XChaCha20-Poly1305 com um valor aleatório de 24 bytes por gravação. A autenticação vincula o conteúdo ao campo. No cofre, inclui também o identificador do registro. No diário, inclui a posição na cadeia. Um texto idêntico guardado duas vezes produz duas cifras diferentes. Identificadores e datas do cofre ficam sob a proteção do SQLCipher.

Cada perfil gera uma chave aleatória de 256 bits para os campos. Uma segunda chave, derivada da mesma senha pelo Argon2id com sal independente, três passagens e 64 MiB de memória, protege essa chave dentro do banco. Quem conhece a senha pode abrir as duas camadas. A proteção não inclui um segundo fator de autenticação.

Para atualizar um perfil que já usava a primeira camada, faça uma cópia protegida, feche outras sessões e execute `anaconda --encrypt-profile`. Confirme e digite a senha atual uma vez. A atualização confere a cópia antes da troca. Use a versão nova com o perfil convertido. Um perfil antigo continua fechado até que você peça a atualização.

#### Cópia, mudança de pasta e interrupção

- Feche o console e copie a pasta inteira, inclusive o arquivo marcador `.anaconda-sqlcipher`. Depois de mover o projeto, abra o console, digite a senha e confira a origem antes de aceitar a mudança.
- Se o programa indicar que a conversão foi interrompida antes da troca, feche os demais processos e repita `--encrypt-profile` na mesma pasta. Se ainda houver um diário externo depois da troca, preserve esse arquivo em local seguro fora do perfil antes de continuar. Confira a cadeia no banco e guarde a cópia externa para comparar eventuais registros mais recentes.
- Se a senha falhar, confira o perfil escolhido e a digitação. Se o banco ou o marcador estiver ausente ou danificado, restaure a pasta inteira de uma cópia protegida. Não apague arquivos para tentar liberar o acesso.

A proteção da entrada privada continua ativa. A criptografia cobre os dados locais em repouso. Proteja separadamente os arquivos exportados, o repositório Git, o histórico do shell, as cópias antigas, os registros dos provedores e as cópias automáticas do sistema. A substituição do arquivo não garante o apagamento físico de blocos antigos. Use criptografia de disco para proteger também esses vestígios e a memória virtual.

### Cofre local

**Só o cofre guarda o texto confidencial que você selecionar.** Uma pergunta comum ou `/privado` nunca cria registros no cofre. Marque as informações livres que só você sabe serem confidenciais. O filtro automático tem limites.

Abra um [perfil protegido](#criptografia-do-perfil) em um terminal interativo. Rode `anaconda cofre` ou digite `/cofre` no console. Em inglês, use `anaconda vault` ou `/vault`. Para escolher outro perfil no terminal, use `anaconda --ledger-dir CAMINHO cofre`. Deixe o texto fora do comando, dos argumentos e dos arquivos de configuração. Aguarde a entrada oculta e digite uma linha por vez.

| Escolha | O que acontece |
| --- | --- |
| **1** | Confirme com `sim` e digite o texto. O programa guarda a linha inteira localmente, inclusive espaços. Nenhum modelo participa. |
| **2** | Confirme a gravação e digite uma pergunta com trechos marcados. Cada trecho vira um registro independente. A lista de identificadores confirma a gravação. Uma nova confirmação decide se a pergunta filtrada vai ao modelo. |
| **3** | Consulte os identificadores e horários em UTC, do registro mais recente para o mais antigo. |
| **4** | Escolha um número na lista e confirme a exibição. Pressione Enter para ocultar o texto ou aguarde 30 segundos. Use um terminal privado com tela alternativa. Gravações, capturas e compartilhamentos de tela podem mostrar o texto. |
| **5** | Selecione o registro e confirme a exclusão do perfil atual. Cópias de segurança permanecem inalteradas. |

Por exemplo, na opção **2**, depois da confirmação local, digite `Como organizar [confidencial]projeto de demonstração[/confidencial]?`. O cofre guarda somente `projeto de demonstração`. A pergunta disponível para envio é `Como organizar <redacted>?`. Pressionar Enter na segunda confirmação conserva o registro e cancela o envio. Digitar `sim` envia apenas a versão filtrada, sem fontes Git nem conversa anterior. A opção `--authorized` preserva as duas confirmações.

Os pares de marcações aceitam `confidencial`, `confidential`, `privado` e `private`. Use o mesmo nome para abrir e fechar. Não aninhe trechos, não deixe trechos vazios e mantenha todas as cópias do texto dentro das marcações. Uma pergunta inválida é recusada antes da gravação do conjunto. No Linux, use no máximo 4.094 bytes UTF-8 na linha inteira, incluindo as marcações. O armazenamento limita cada gravação a 64 KiB de texto em UTF-8. O limite menor do terminal prevalece.

### Pergunta privada

1. Digite `/privado` sem argumentos no console ou rode `anaconda privado`. Aguarde o aviso de entrada oculta em um terminal interativo. O harness descarta as teclas pendentes ao entrar e sair desse modo, inclusive após um cancelamento.
2. Faça a pergunta em uma linha. Por exemplo, `Como trocar a senha de [privado]conta de demonstração[/privado]?`. Você também pode usar `[private]…[/private]`. O terminal oculta a digitação. No Linux, o limite seguro é de 4.094 bytes em UTF-8 para a linha inteira, antes de remover os trechos marcados. Acima disso, o terminal pode cortar o fim da linha sem avisar. O harness recusa a linha nesse limite de truncamento. Pressione Enter para concluir ou Ctrl+C para cancelar. Aguarde o próximo aviso antes de digitar a confirmação. O terminal descarta a continuação imediata da colagem, mas pode interpretar uma linha atrasada como uma nova entrada.
3. O programa remove os trechos marcados antes de preparar a pergunta. Nesse exemplo o provedor recebe `Como trocar a senha de <redacted>?`. Confira o destino antes de confirmar. A opção `--authorized` dispensa a confirmação, mantendo a verificação local.

Uma marca incompleta, um par misturado ou uma credencial reconhecida no texto restante bloqueia o pedido. O filtro também procura cópias de trechos marcados fora dos delimitadores, mesmo com diferenças de caixa, acentos ou espaços. Uma letra marcada repetida como palavra isolada pode bloquear a pergunta. Confira o texto público e reformule a frase se preciso. A pergunta usa o modelo e o foco escolhidos, sem anexar as fontes Git ou as mensagens anteriores. Na pergunta privada ao Codex, o Anaconda lê a resposta em memória, sem solicitar um arquivo temporário. O console exibe a resposta permitida uma vez. A pergunta e a resposta ficam fora de `/copiar`, da compactação, das novas tentativas e do histórico. O recibo local contém metadados da execução, sem o texto da conversa. A conversa anterior continua disponível.

Se a pergunta privada ficar pendente após um cancelamento, digite `tente de novo`. O console reabre a entrada oculta e você digita uma nova pergunta. Só o comando fica disponível para essa repetição. Uma pergunta privada concluída à parte pode manter pendente uma pergunta pública anterior.

### Proteção automática de entradas

A verificação local também vale para perguntas comuns, prévias, pedidos de patch, objetivos de checkpoint e notas de investigação. Ela procura formatos conhecidos de tokens, chaves privadas, senhas, cabeçalhos de autenticação, endereços de e-mail e números de documento ou cartão. Reconhece também CNPJ alfanumérico com pontuação e senhas em comandos como `curl -u`, `redis-cli -a`, `docker login -p` e `net use`. Verifica o texto colado e as listas de argumentos em logs sem executar os comandos. O contexto importa. Por exemplo, `-p` em `docker run -p 8000:80` indica uma porta.

Campos como `senha atual`, `código de login`, `chave de recuperação`, `nome do titular`, `conta corrente` e `JSESSIONID` podem identificar um valor sensível. Uma pergunta como `Como trocar minha senha atual?` continua válida. Se o objetivo de um checkpoint contiver um valor reconhecido, o console recusa a gravação e mantém o objetivo anterior. O filtro também verifica códigos de acesso em texto de QR Code de Wi-Fi e valores de cookies na linha de comando.

O filtro reconhece também valores literais usados ao ler ou gravar configurações. Por exemplo, uma senha escrita como valor padrão em `settings.get` ou um CPF informado a `params.set` podem causar a recusa. A consulta `settings.get("api_key")` só usa o nome do campo e pode ser analisada.

Em arquivos JSON, YAML, INI e TOML, o filtro também relaciona campos separados no mesmo registro. Por exemplo, se `name` identificar `API_KEY` e `value` trouxer uma chave escrita diretamente, ele aponta a linha do valor, mesmo quando ela vem primeiro. A verificação inclui alguns atributos e conteúdos de XML e HTML. Em código, uma referência simples como `${ENV}` pode permanecer. Ao colar uma configuração na conversa, use `/privado` e marque o trecho confidencial. A identificação automática é parcial.

A gravação e a leitura de auditorias também verificam os textos dos achados, as limitações e os metadados. Uma citação de código pode referir-se a uma variável sem trazer o valor. Se a verificação bloquear uma auditoria antiga, o arquivo existente permanece intacto. O bloqueio não apaga dados registrados em versões anteriores.

Ao salvar um checkpoint ou uma investigação, o harness verifica a raiz, o escopo, os identificadores e os caminhos informados. Um campo obrigatório com possível dado sensível impede a gravação. Se o problema estiver só na página de leitura, o checkpoint guarda o restante sem a página. Ao renovar o checkpoint, o objetivo anterior só permanece quando ainda é válido para o mesmo commit, escopo e investigação.

A consulta e a exportação de uma investigação verificam também os campos do operador nas revisões anteriores. Se encontrar um dado protegido, o programa recusa a operação antes de gravar uma nova revisão. Essa verificação preserva o histórico existente. Ela não remove dados gravados por uma versão anterior.

As chamadas diretas aos clientes Python verificam o texto antes de abrir o cliente ou criar metadados de execução. O harness verifica separadamente os campos da pergunta e o código selecionado. Assim, uma referência como `os.getenv("API_KEY")` pode ser analisada. Se você acrescentar texto a um prompt já verificado e o enviar pela API, o programa verifica o texto completo de novo.

O programa procura campos como `senha`, `API_KEY` e `nome completo` em texto formatado, XML, HTML e tabelas. Na colagem de uma planilha, verifica as colunas identificadas pelo cabeçalho, inclusive depois de uma linha vazia. A verificação reconhece vírgulas, ponto e vírgula, tabulações e barras verticais de tabelas Markdown. Também verifica tabelas em mensagens JSON que representam tabulações e quebras de linha como `\t` e `\n`. Antes de colar, troque os valores reais por `<redacted>`. Por exemplo, para perguntar sobre a importação de um CSV, use dados fictícios como estes.

```csv
usuario,senha
exemplo,<redacted>
```

Ao reconhecer um possível dado sensível, o console visual mascara a linha e bloqueia o envio, o preenchimento automático, a recuperação por setas e a cópia interna. A busca com Ctrl+R ou Ctrl+S usa a mesma proteção. Depois de um rótulo completo como `token`, a tecla Tab separa as células da planilha, mesmo quando há arquivos com esse prefixo. Para completar um caminho nesse caso, use parte do nome, como `/ler tok`, e pressione Tab. O editor descarta gravações de atalhos que possam repetir o valor. Em uma confirmação, cancela a operação e descarta as teclas pendentes.

**Pressione Ctrl+C para limpar a linha** e digite novamente com o valor omitido. Apagar apenas o rótulo, como `senha=`, mantém o restante protegido. Para deixar a pergunta inteira fora do histórico, use [uma pergunta privada](#pergunta-privada). Esse modo aceita uma linha por vez e não guarda uma cópia recuperável dos trechos removidos.

### Respostas, propostas e relatórios

Ao receber uma proposta de código, o harness verifica a justificativa, os riscos, os nomes de arquivos e o diff antes de mostrar ou salvar a proposta. Se detectar dados sensíveis, registra a rejeição sem incluir esses textos. A leitura de uma variável como `os.environ["API_KEY"]` continua permitida. Antes de exibir, copiar, corrigir ou aplicar um diff salvo, o programa repete a verificação com as regras atuais, sem alterar o registro anterior.

Na revisão formal, o programa também verifica os textos do relatório, incluindo as citações. Se detectar dados sensíveis, recusa o relatório e registra apenas a tentativa com as métricas disponíveis. O identificador de modelo informado pelo cliente passa pela mesma verificação que o identificador pedido.

O filtro pode deixar passar um valor sem formato conhecido ou sinalizar um exemplo inocente. Prefira omitir dados reais desde o início. A linha de comando, o histórico do shell, gravações da tela, a área de transferência e os registros do provedor têm controles próprios. O recurso não apaga arquivos anteriores nem garante limpeza física da memória. Se uma credencial real já tiver sido exposta, revogue ou substitua a credencial.

### Verificação de fontes

Quando uma fonte Git selecionada contém um valor literal marcado com `[privado]…[/privado]` ou `[private]…[/private]`, o filtro sinaliza a linha inicial com a regra `private_span` e impede o envio desse conteúdo. O arquivo local permanece intacto. Isso pode excluir da análise até um teste que use um valor fictício. Exemplos com reticências, o marcador `<redacted>` e modelos ainda vazios continuam disponíveis. Confira os arquivos selecionados na prévia antes de autorizar.

A verificação das fontes inclui listas aninhadas em JSON e TOML, sequências e registros usuais em YAML, propriedades e colunas identificadas em CSV, TSV e tabelas Markdown. Ao preparar exemplos, confira também os itens seguintes da lista, os valores padrão e as células de outras linhas. Uma referência como `${DB_PASS}` pode permanecer no exemplo. Substitua os valores literais por `<redacted>`.

Nos campos comuns de credencial em JSON e TOML, a regra de números inteiros sem aspas considera códigos a partir de quatro dígitos. Textos entre aspas e campos pessoais, como PIN, passam por verificações próprias. Remova também os códigos curtos. Se o filtro só reconhecer o campo depois de interpretar o arquivo, o alerta pode omitir o número da linha.

A prévia de privacidade e a auditoria verificam o texto e os caminhos selecionados para o prompt. Um formato de credencial reconhecido no nome de arquivo ou de diretório também bloqueia o envio. A prévia oculta esse caminho. Para identificadores específicos da organização, configure exclusões no escopo. Cabeçalhos de chave privada, alguns formatos conhecidos de token e atribuições literais suspeitas bloqueiam o lote inteiro. Também bloqueiam o envio credenciais embutidas em URLs e DSNs (como `postgres://usuario:senha@host` ou `usuario:senha@tcp(host)`), senhas em strings de conexão (`;Password=…`) e chaves cujo último segmento é `pwd`, `pass` ou `passphrase`, inclusive em atribuições sem aspas de arquivos `.properties`, `.env`, `.ini`, `.cfg` e `.conf`. Marcadores, referências como `${DB_PASS}` ou `<senha>` e credenciais padrão em que a senha repete o usuário não bloqueiam. Os alertas mostram caminho, linha e regra. A operação online repete a verificação sobre o próprio lote antes de chamar o Codex. Os detectores são heurísticos e podem omitir formatos desconhecidos ou sinalizar exemplos sintéticos.

O harness verifica senhas escritas em comandos nos arquivos selecionados e nas propostas de edição. Isso inclui comandos em comentários, scripts de implantação e listas de argumentos. Ele também verifica valores padrão em expressões de shell. Por exemplo, `${DB_PASSWORD:-$OUTRA_SENHA}` usa uma referência. Uma senha escrita diretamente no lugar de `$OUTRA_SENHA` pode bloquear o envio.

Em um diff, o programa examina os dois lados da alteração, inclusive as linhas de contexto, de acordo com a linguagem de cada arquivo. A verificação inclui listas de chaves em trechos de configuração JSON e TOML. Quando detecta uma credencial, o programa omite o diff do recibo e de qualquer pedido de correção.

Em comentários e documentos, a verificação procura declarações de senha, identificadores de sessão, códigos de login e dados pessoais em português e inglês. Valores curtos ou repetidos também podem bloquear o envio. Em exemplos, substitua o valor completo por `<redacted>`. Uma pergunta sobre o funcionamento do login pode ser feita sem incluir o código recebido.

A verificação acompanha a sintaxe das linguagens elegíveis, como `ENV` em Dockerfile, `set` em Batch e atribuições em Makefile, Zsh e Fish. Ela reconhece nomes em português, como `senha`, `segredo` e `chave_api`, e formatos publicados de token. Referências como `$DB_PASSWORD`, valores de exemplo e rótulos como `"senha": "Digite sua senha"` são ignorados.

Um texto sobre uma credencial não é uma credencial. Estes também passam, para que um projeto com tela de login não tenha arquivos fora das perguntas: frases de interface em qualquer idioma (`forgotPassword: "Forgot your password?"`), endereços e rotas (`token: "https://api.exemplo.com/oauth/token"`), nomes (`copyToken: "didCopyApiToken"`), versões (`"jsonwebtoken": "^9.0.2"`) e `credentials: "include"`. Em arquivos de teste, uma palavra simples com até três dígitos, como `password="password123"`, também passa. Qualquer valor com símbolos, maiúsculas misturadas ou dígitos no meio continua bloqueado. A verificação é heurística e pode deixar passar uma credencial em formato desconhecido.

### Mover, renomear ou copiar o projeto

O histórico em `.anaconda` pertence à pasta em que foi criado. Quando o projeto muda de lugar, o console mostra a pasta anterior, se o nome estiver disponível e for público, e pergunta se você quer continuar com o histórico, a política e os patches ali. Só `sim` muda algo. Os relatórios já salvos continuam com o caminho antigo, porque são selados, e aparecem em `/historico` da pasta nova. Aceite apenas se foi você que moveu o projeto. Um histórico que veio pronto com o código de outra pessoa não é confiável. Um comando fora do console nunca faz essa mudança e explica o que fazer.

Se o novo caminho contiver dados sensíveis, o histórico usa o resumo SHA-256 para identificar a pasta. O console mantém o perfil intacto se já houver outra política para o destino ou se não for possível localizar uma raiz oculta entre vários projetos. Confira as regras no perfil original antes de tentar outra vez.

Para uma raiz oculta, o perfil também registra um resumo que confirma sua posição dentro do projeto. Se o perfil estiver fora do projeto ou for antigo e não contiver essa confirmação, o console recusa a transferência para outra raiz. Para atualizar um perfil antigo que fica dentro do projeto, devolva ambos à posição original e grave novamente as regras com `--set-policy`.

Um projeto pode voltar ao nome anterior. Para abrir outro projeto que reutilize esse nome, escolha um perfil separado. Depois de uma mudança confirmada, `/comparar` e `--compare` consultam o commit da pasta atual e respeitam a política vigente. Os relatórios originais conservam seus selos e caminhos.

No Windows, ao gravar um histórico, o ANACONDA registra também um resumo da identidade da pasta com a mesma normalização de maiúsculas e minúsculas das políticas. O registro preserva a identificação original do histórico. Se vários projetos compartilharem o perfil e o console não conseguir confirmar a pasta de origem, a mudança será recusada.

Ao abrir no Linux um perfil vindo do Windows, o console procura uma única pasta para cada projeto dentro da pasta movida. Se o Windows registrou `loja` e houver tanto `Loja` quanto `loja` no destino, o console cancela a mudança. Projetos criados no Linux continuam distintos pela grafia original.

Em um perfil compartilhado, os projetos dentro da pasta movida mantêm a posição relativa. Os projetos externos conservam seus caminhos. Se outro projeto já tiver registros no destino, o console cancela a mudança e preserva os checkpoints, as políticas e os relatórios de ambos. O console também cancela a mudança se o mapa de pastas estiver danificado ou se outro terminal já tiver aceitado a mudança.

Mover apenas o perfil externo para dentro de outro projeto não transfere as regras do projeto original. Se você reutilizar a pasta antiga para um projeto novo, escolha outro perfil com `--ledger-dir`. Os relatórios anteriores continuam associados à pasta adotada, mesmo que o caminho antigo se torne um link para outro repositório.

## Executar uma auditoria

No mesmo processo, três falhas transitórias consecutivas nos envios suspendem novas tentativas àquele provedor por 60 segundos. Após esse intervalo, somente a próxima solicitação autorizada testa a recuperação. Um sucesso libera o tráfego e outra falha transitória inicia novo intervalo. Cada provedor tem sua própria contagem. O bloqueio local aparece como `circuit_open`, com zero chamadas de envio, inclusive no diário experimental.

```powershell
anaconda login claude-code
anaconda --repo C:\lab\meu-projeto --scope src --provider claude-code --model ID_EXATO --authorized --privacy
anaconda auditar --repo C:\lab\meu-projeto --scope src --provider claude-code --model ID_EXATO
```

O Hermes só aceita um relatório quando o cliente informa a identidade do modelo. Para `codex exec --json`, o harness identifica a ausência desse campo antes de enviar a auditoria. A conversa com Codex continua disponível e mostra o estado de identidade da resposta. O modelo é escolhido pelo operador. Para solicitar o programa oficial em uma conta habilitada, acrescente `--blue` e informe o modelo autorizado. O adaptador traduz essa opção para `--cyber-access-program daybreak_blue`. A disponibilidade depende da conta e do servidor. O contrato de CLI foi conferido na versão 0.174.0. [Documentação oficial do Codex](https://developers.openai.com/codex/noninteractive)

Antes de uma auditoria formal, consulte `anaconda login claude-code`. O cliente precisa confirmar a modalidade de autenticação compatível e o acesso ao modelo escolhido. Para consultar o login da conversa com Codex, use `codex login status`.

O processo do provedor recebe o texto por stdin, começa em uma pasta temporária vazia e usa política de shell somente leitura, modo efêmero e opções que desabilitam shell, pesquisa, apps, plugins e multiagentes. A saída JSONL é examinada. Um erro, uma ação de ferramenta registrada, uma resposta inválida ou uma citação incompatível interrompe o registro do relatório. O limite é de 180 segundos e uma auditoria por diretório de Ledger. A CLI possui suas próprias camadas de configuração. Para isolamento de máquina e credenciais, use um ambiente dedicado. O ANACONDA não fornece uma VM nem executa scripts de build, testes ou instalação do alvo.

### Claude, focos e confirmação do lote

Para usar o executável local, selecione `/provedor claude-code`. O guia descreve a conferência do binário, o consentimento e os dados de execução registrados no Hermes. [Guia do Claude Code](claude-code.md)

`/provedor claude-code` seleciona a CLI oficial. O operador confirma o lote antes do envio, e o Hermes valida a identidade do modelo e as citações. Relatórios já gravados pelo transporte HTTP anterior continuam disponíveis por ID. [Critérios de identidade](identidade.md)

Cada chamada ao Claude Code roda isolada das instruções do próprio operador. O processo recebe `CLAUDE_CODE_DISABLE_CLAUDE_MDS`, `CLAUDE_CODE_DISABLE_AUTO_MEMORY`, `CLAUDE_CODE_DISABLE_ATTACHMENTS` e `CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS` iguais a `1`, e as configurações levam `includeGitInstructions: false`. Assim, CLAUDE.md, regras, memória automática, lista de skills e instruções de Git não entram no pedido, e o resultado não depende da máquina. O recibo registra as variáveis em `isolation_env`. Medido numa máquina em 2026-12-10, com o prompt "oi" e claude-sonnet-4-6: a entrada caiu de 19 745 para 3 865 tokens (−80%) e o custo de US$ 0,119 para US$ 0,023. O restante é o prompt de sistema padrão do Claude Code.

Os dois provedores usam o mesmo planejador, as mesmas regras de privacidade e a mesma conferência de citações. Use `anaconda --skills` ou `/skill` para consultar as instruções de cada foco. Em scripts, uma prévia pode vincular a autorização ao destino, ao commit e ao conteúdo exato do prompt.

```powershell
$opcoes = @('--repo', 'C:\lab\meu-projeto', '--scope', 'src', '--provider', 'claude-code', '--skill', 'code-review', '--authorized')
$previa = anaconda @opcoes --privacy | ConvertFrom-Json
$previa | Select-Object provider, model, skill, commit, selected, allowed_to_send
```

Depois de conferir a prévia, use `anaconda @opcoes --expect-selection $previa.selection_id` para enviar. Se a seleção ou o destino mudar, a operação pede uma nova prévia. No console, `/auditar` já faz essa conferência.

Para seguir uma hipótese entre módulos, acrescente `--target src/total.py`. A seleção acompanha imports locais e informa as dependências que ficaram fora do escopo ou do orçamento. Cada `--config-path CAMINHO` acrescenta uma configuração explícita sujeita ao diretório autorizado, ao commit e à política. Com `--case-id ID`, a prévia e a auditoria usam a hipótese, os alvos, as configurações e o orçamento acumulado do caso. O limite por prompt usa bytes UTF-8. Os contadores de tokens vêm do recibo do provedor. [Investigações e retomada](investigacao.md)

## Trabalhar com as evidências

O diretório de dados padrão é `.anaconda` no diretório atual. Para compartilhar o mesmo SQLite com um perfil existente, passe `--ledger-dir` com o diretório de dados do plugin que contém `review-ledger.sqlite3`. Use o mesmo caminho em todas as operações. As revisões locais ficam nas tabelas `anaconda_*`, identificadas pelo repositório local, sem criar PRs no histórico nativo do Hermes.

As consultas abrem o banco em modo somente leitura. Você pode consultar um perfil de uma versão anterior compatível sem atualizá-lo. Uma operação de gravação pode atualizar o esquema.

```powershell
python harness.py --report AUDIT_ID
python harness.py --report AUDIT_ID --format markdown | Out-File -Encoding utf8 revisao.md
python harness.py --status FINDING_ID
python harness.py --transition FINDING_ID --to UNDER_REVIEW --note "Conferindo a regra aplicada ao campo."
python harness.py --repo C:\lab\meu-projeto --compare AUDIT_ID --authorized
```

Substitua os IDs pelos impressos na auditoria. Cada achado nasce como `HYPOTHESIS`. O arquivo, a linha e a citação precisam coincidir com a fonte enviada. O operador decide se a interpretação procede, registra a justificativa de cada transição e decide se entrega o Markdown aos mantenedores. Antes de compartilhar, revise as citações e o caminho local presente nos metadados.

Também dá para falar dos achados na conversa. `explique o achado FINDING_ID` envia o que o relatório diz sobre ele com o código do lugar, e `corrija FINDING_ID` prepara o patch. Depois de abrir um relatório, `o primeiro achado` e `corrija os achados` usam os dele. O patch guarda para qual achado foi pedido: `/estado FINDING_ID` lista os patches do achado, e, depois de aplicar um deles, o console mostra o `/decidir` que registra a correção. A linha é procurada de novo no commit atual.

No console, use `/decidir FINDING_ID UNDER_REVIEW Conferindo o contrato da função` e depois `/estado FINDING_ID`. O Markdown reúne citações, decisões com suas justificativas, controles, recibos e limitações registrados até a exportação. O JSON de `--report` preserva a auditoria original. Para exportar todas as auditorias e tentativas de uma investigação, use `/caso-exportar dossie.md`.

Após um novo commit, `--compare` faz uma rechecagem local. No console, selecione o mesmo repositório e escopo da auditoria antes de usar `/comparar AUDIT_ID`. O resultado diferencia trecho na mesma linha, trecho movido, evidência alterada, ocorrência ambígua e arquivo fora da cobertura. A mudança de um trecho nunca promove o achado para `PATCHED` automaticamente.

Análises locais com inventário de fontes também permitem [comparar os hashes SHA-256](investigacao.md#comparar-duas-revisões) mesmo sem achados. O campo `source_comparison` distingue arquivos alterados, idênticos e indisponíveis.

## Avaliar o harness

### Controles pareados

Para conferir se uma revisão distingue um sinal de um caso parecido em que ele deve faltar, use dois registros já avaliados. A inspiração no [Atomic Red Team](https://github.com/redcanaryco/atomic-red-team) é organizar testes pequenos, identificáveis e reproduzíveis. Aqui a comparação é local e opera apenas sobre rótulos. Não há importação ou execução de testes externos.

Na raiz do checkout, experimente os [registros sintéticos de build e inventário](../benchmarks/controles-pareados.json).

```shell
anaconda --benchmark benchmarks/controles-pareados.json
```

O mesmo arquivo funciona com `/benchmark benchmarks/controles-pareados.json` no console. No exemplo, a referência registrou um recibo antes da conclusão do build e omitiu o registro do inventário salvo. A revisão fictícia acerta os dois pares. Esses valores ilustram o formato e não medem um modelo.

Para usar suas próprias observações, acrescente `paired_controls` ao formato de [precisão e recall](#precisão-e-recall). Em `pairs`, dê a cada par um ID de até 80 caracteres com letras e números ASCII, ponto, hífen ou sublinhado, começando por letra ou número. Cada par tem três campos.

| Campo | Significado |
|---|---|
| `positive` | ID de um caso em que o gabarito exige o sinal |
| `negative` | ID de um caso em que o gabarito exclui o mesmo sinal |
| `finding` | Rótulo exato do sinal nos dois casos |

Registre o que cada grupo observou em todos os casos. Use `[]` somente quando a avaliação foi concluída e nenhum sinal apareceu. Sem observação, mantenha o ensaio inconclusivo fora do cálculo. O avaliador rejeita grupos incompletos, pares incompatíveis com o gabarito e a repetição da mesma combinação de caso e sinal. O limite é de 100 mil comparações de par e grupo por arquivo.

O grupo mantém as métricas sobre todos os achados. Em `paired_controls`, cada par tem uma oportunidade positiva e uma negativa para o sinal escolhido. `passed` conta os pares com ambas corretas. `missed` lista omissões e `false_positives` lista alertas no controle negativo. Um par pode aparecer nas duas listas. Sem alertas, a precisão é `null`. Para comparar as listas, indique em `baseline` o nome de um grupo de referência de até 80 caracteres. Cada outro grupo mostrará em `regressions` e `recoveries` os erros novos e os resolvidos, inclusive quando a precisão total fica igual.

Na conversa ou revisão, o foco opcional `/skill paired-evidence` pede evidências dos dois casos e orienta o assistente a marcar a análise como inconclusiva quando faltarem registros. Use `/skill off` para remover o foco. O benchmark funciona sem essa habilidade, não envia os registros ao provedor e não os adiciona ao histórico da conversa.

### Calibração de probabilidades

`anaconda --benchmark resultados.json` também aceita probabilidades rotuladas. Defina as mesmas observações para todos os grupos antes da avaliação. Cada observação identifica um caso e um achado. O gabarito deve ser exaustivo para essas observações. A presença do achado em `expected_findings` vale 1 e a ausência vale 0. Cada grupo fornece a probabilidade de o achado ser verdadeiro, entre 0 e 1.

```json
{
  "cases": {"c1": {"expected_findings": ["contagem-duplicada"]}},
  "groups": {"A": {"c1": ["contagem-duplicada"]}},
  "calibration": {
    "observations": {
      "o1": {"case": "c1", "finding": "contagem-duplicada"},
      "o2": {"case": "c1", "finding": "alerta-sem-suporte"}
    },
    "groups": {"A": {"o1": 0.8, "o2": 0.2}},
    "thresholds": [0.2, 0.5, 0.9]
  }
}
```

O exemplo produz Brier score de 0,04 e erro de calibração esperado (ECE) de 0,20. O resultado informa contagem, confiança média e fração observada em dez faixas de mesma largura. A última inclui 1. Faixas vazias têm médias `null`. O formato do corpus versionado também aceita o bloco opcional `calibration`.

O campo opcional `calibration.thresholds` permite comparar limiares de confiança.
Com probabilidade **maior ou igual** ao limiar, a previsão conta como positiva.
O exemplo acima produz estes resultados para o grupo A.

| Limiar | Acertos positivos | Falsos positivos | Omissões | Acertos negativos | Precisão | Recall | F1 |
|---|---|---|---|---|---|---|---|
| 0,2 | 1 | 1 | 0 | 0 | 0,5 | 1 | 0,667 |
| 0,5 | 1 | 0 | 0 | 1 | 1 | 1 | 1 |
| 0,9 | 0 | 0 | 1 | 1 | `null` | 0 | 0 |

Em `groups.A.calibration.thresholds`, cada linha contém `threshold`, `tp`,
`fp`, `fn`, `tn`, `precision`, `recall` e `f1`. Uma divisão sem denominador
válido resulta em `null`. O cálculo usa apenas as observações da calibração
e mantém as métricas gerais do grupo. Aceitam-se de 1 a 20 limiares distintos
de 0 a 1, na ordem informada, com até 10 mil combinações de grupo e limiar.
Sem esse campo, o relatório mantém o formato anterior.

Para experimentar o [exemplo acima](../benchmarks/calibracao.json) na raiz
do projeto, use `anaconda benchmark benchmarks/calibracao.json` no terminal
ou `/benchmark benchmarks/calibracao.json` no console.
O resumo mostra as faixas com observações e abrevia as métricas longas.
`anaconda --benchmark benchmarks/calibracao.json --format json` preserva os valores
calculados e todas as faixas. Os metadados também precisam conter valores
JSON válidos, com números finitos.

Escolha um limiar em dados de desenvolvimento e verifique o resultado em
outros casos rotulados. Os dois registros fictícios acima ilustram a conta.

### Precisão e recall

```powershell
python benchmarks/score.py benchmarks/synthetic.json
```

O avaliador calcula precisão e recall sobre rótulos fornecidos. A demonstração contém dados fictícios. Para planejar uma comparação pareada entre revisão convencional e ANACONDA no mesmo modelo, use `anaconda-experiment plan --split evaluation`. [Protocolo e resultados da versão 1.3](experimentos.md)

O pacote inclui o corpus `anaconda-quality-v1`, com seis funções Python e seus contratos, três casos com defeitos e três controles. `anaconda --benchmark-cases` exporta somente as entradas e a identificação da referência. Mostre as mesmas entradas a cada grupo. Depois, um avaliador associa cada observação ao ID correspondente no gabarito por caso e dá um ID distinto a cada observação sem suporte.

Salve as decisões em um JSON UTF-8 e execute `anaconda --benchmark resultados.json`. Inclua todos os casos em cada grupo. Use uma lista vazia para um caso avaliado sem achados. Uma execução incompleta deve ser registrada à parte. O campo opcional `corpus_sha256` permite exigir a referência exata exibida em `--benchmark-cases`. O exemplo de formato abaixo representa uma avaliação fictícia. [Gabarito para o avaliador](../anaconda_harness/corpus-v1.json)

```json
{
  "corpus": "anaconda-quality-v1",
  "groups": {
    "grupo-A": {
      "intervalo": ["limite-final-excluido"],
      "saldo": [],
      "primeiro": [],
      "ultimo": [],
      "media": ["divisao-lista-vazia"],
      "unicos": []
    }
  }
}
```

Os testes locais do ANACONDA usam repositórios e respostas sintéticas. Para rodar a suíte em uma cópia de teste com pytest instalado, execute `python -m pytest -q tests`.

Para verificar o caminho completo com uma conta real, selecione `/provedor claude-code`, o modelo oficial habilitado e o repositório autorizado. Confira `/privacidade`, execute `/auditar` e recupere o ID em `/relatorio AUDIT_ID`. Para conferir o selo, use `anaconda --verify-evidence AUDIT_ID --expected-root RAIZ` no mesmo perfil. O envio pode consumir cota da conta. [Fixture de desconto e julgamento do relatório](experimentos.md)
