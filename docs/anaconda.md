# ANACONDA

Harness de revisão defensiva para repositórios Git autorizados. O operador escolhe o escopo, o provedor e o foco. O ANACONDA planeja a revisão estática e inclui os arquivos selecionados no prompt. O Hermes Review Ledger guarda o commit, o modelo solicitado, as citações, as decisões humanas e a cobertura.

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

`anaconda update` consulta a revisão atual de `main` em `github.com/JoaoMarcos44/anaconda` e usa o Python que instalou o comando. Você pode executá-lo a partir de outro projeto. Instalações comuns recebem o pacote da revisão oficial. Instalações editáveis avançam a `main` do checkout de origem quando o histórico permite. Se o checkout já contém a revisão pública e tem commits locais à frente, o comando informa essa condição. Se as histórias divergiram ou há edições que impedem a atualização, ele preserva o checkout e devolve um erro. Em caso de sucesso, a saída mostra o SHA completo da revisão oficial verificada. Quando há commits locais à frente ou alterações não commitadas, ela também identifica separadamente a revisão do checkout.

No PowerShell, com a venv desativada, use `.\.venv\Scripts\anaconda.exe update` a partir da raiz desta instalação. A partir de uma sessão interativa, `/update` encerra a sessão quando a operação termina com sucesso. Abra `anaconda` novamente para usar o código atualizado.

Em instalações Windows do piloto anteriores à correção do `WinError 32`, use `.\.venv\Scripts\python.exe -I -m anaconda_harness update` para a primeira atualização. Se uma tentativa anterior já avançou o checkout editável e o pip parou ao substituir `anaconda.exe`, execute `.\.venv\Scripts\python.exe -I -m pip install -e .` na raiz desse checkout para restaurar o comando.

## Console interativo

Em um terminal TTY, o console mostra o contexto e uma barra com dicas. Use Tab para
completar comandos, com ou sem a barra inicial, e caminhos disponíveis no índice. As setas
percorrem até 64 comandos sem argumentos. Perguntas e caminhos ficam fora do histórico de navegação. Quando a
entrada ou saída não é TTY, ou quando `TERM=dumb`, o console usa entrada simples.

Depois de `/indexar`, Tab também sugere pastas em `/escopo`. A lista é derivada dos
arquivos elegíveis do índice do commit.

Em um terminal remoto, use `/login dispositivo` ou `anaconda login dispositivo`.
Habilite o login por código nas configurações de segurança do ChatGPT ou nas
permissões do workspace. Abra em outro dispositivo o endereço exibido pelo
cliente oficial, entre na sua conta e digite o código. Mantenha a saída do
terminal visível para receber o código. Se redirecionar a saída padrão,
mantenha a saída de erros no terminal. [Autenticação do Codex em terminais sem navegador](https://developers.openai.com/codex/auth/#login-on-headless-devices)

As boas-vindas acompanham o provedor selecionado: `/login entrar` inicia o login ChatGPT do Codex; `/login claude-code` consulta o status do Claude Code. Para entrar pelo Codex no shell, use
`anaconda codex login`. O cliente oficial reutiliza uma sessão já confirmada ou
abre o navegador para você entrar. Consulte a sessão com `anaconda codex login status`.
No Windows, o ANACONDA reconhece os checksums dos binários oficiais do Codex 0.174.0.
Para outras versões ou plataformas, configure `ANACONDA_CODEX_SHA256` após verificar
o executável. Um checksum configurado explicitamente tem prioridade.

| Comando | Ação |
| --- | --- |
| `/ajuda [COMANDO\|GRUPO]` e `/sair` | Mostrar ajuda ou encerrar a sessão. `/ajuda investigação` reúne os comandos de casos; `/ajuda` mantém o catálogo completo. |
| `/update` | Atualizar o pacote no ambiente Python desta instalação. |
| Texto livre ou `/perguntar TEXTO` | Perguntar ao modelo e continuar a conversa. Use a forma explícita para perguntar algo que começa com o nome de um comando ou com uma barra. |
| `/contexto [on\|off]` | Consultar ou alternar o uso das fontes Git nas perguntas. `/repo` e `/escopo` ativam essas fontes. |
| `/config [on\|off]` | Habilitar configurações apontadas por nome no escopo e na leitura. Mesmo desligado, um arquivo de dados citado por caminho na pergunta pode ir; arquivos citados só por literal no código e caminhos ocultos exigem `/config on`. |
| `/analisar [CAMINHO ou BYTES]` | Executar regras Python em um caminho do escopo atual ou ajustar o orçamento dessa análise. |
| `/cache` | Mostrar os bytes do último prompt, do contexto e do histórico, as reutilizações locais e os tokens informados pelo provedor na última resposta. |
| `/limpar [manter N]` | Sem argumentos, descartar a conversa, o histórico da barra de entrada e as fontes aprovadas. Com `manter N`, conservar as fontes e os N turnos mais recentes. |
| `/login [codex\|claude-code]` | Consultar a autenticação do provedor selecionado ou do provedor indicado. `codex login status` sempre consulta o Codex. |
| `/login entrar` ou `/login codex entrar` | Iniciar o login ChatGPT do Codex pelo cliente oficial, mesmo com Claude Code selecionado. `codex login` no console faz o mesmo. |
| `/login dispositivo` ou `/login codex dispositivo` | Iniciar o login ChatGPT do Codex por código, útil quando o terminal e o navegador estão em máquinas diferentes. |
| `/repo CAMINHO`, `/escopo CAMINHO` e `/modelo NOME` | Selecionar repositório, escopo relativo à raiz Git e modelo. O escopo deve permanecer dentro do diretório escolhido em `/repo`. Ao repetir o escopo de um caso selecionado, você preserva a página e a auditoria. Em uma sessão sem caso, esse comando reinicia a navegação e limpa a seleção de auditoria. |
| `/provedor [codex\|claude-code]` | Consultar o destino ou trocar de provedor. A troca seleciona o modelo padrão do novo provedor e desativa o Daybreak. |
| `/skill [NOME\|off]` | Listar os focos disponíveis, aplicar um à revisão ou voltar à revisão geral. |
| `/daybreak on` | Solicitar o programa Daybreak Blue para as próximas perguntas e auditorias com Codex. Use `/modelo NOME` para escolher um modelo autorizado na sua conta. |
| `/daybreak` (ou `/daybreak status`) e `/daybreak off` | Consultar o programa solicitado ou voltar ao programa padrão. |
| `/orcamento [N]` | Consultar ou definir o limite do prompt local em bytes UTF-8. |
| `/orcamento prever TEXTO` | Medir o prompt e conferir as fontes que caberiam na próxima pergunta, sem envio. |
| `/indexar` e `/arquitetura` | Consultar arquivos elegíveis e mapear diretórios e importações locais de Python por análise estática. |
| `/buscar CONSULTA` | Buscar termos e definições de funções chamadas no lote autorizado; mostrar até duas origens por destino, relações omitidas e chamadas sem resolução. |
| `/search calls:NAME` · `/search callers:NAME` | Show the definitions called by a Python function or the lines that call it. Append `*` to match a prefix. |
| `/ler CAMINHO`, `/ler CAMINHO:LINHA` e `/mais` | Ler uma página de um arquivo em `HEAD`, começar em uma linha específica ou continuar a leitura. O caminho é relativo à raiz Git e precisa estar no escopo ativo. |
| `/plano`, `/politica` e `/privacidade` | Ver a seleção, a política e os sinais de privacidade sem enviar código. |
| `/auditar` | Conferir destino, commit e arquivos e confirmar o envio ao provedor escolhido. |
| `/tentativas [ID]` | Ver as últimas 100 tentativas de auditoria do perfil ou consultar um ID. Na CLI, use `--attempts [ID]`. |
| `/cobertura` e `/historico` | Consultar envios anteriores, arquivos alterados e auditorias do repositório. |
| `/findings AUDIT_ID` e `/evidencias AUDIT_ID` | Consultar achados, estados e citações de uma auditoria salva. |
| `/estado FINDING_ID` | Ver o histórico do achado e os próximos estados permitidos. Aceita o ID curto (8+ caracteres hexadecimais, com ou sem `finding_`), como `/decidir` e `anaconda estado PREFIXO`; um prefixo ambíguo lista os candidatos. |
| `/decidir FINDING_ID ESTADO NOTA` | Registrar uma decisão e sua justificativa no repositório selecionado. |
| `/critico AUDIT_ID` | Examinar dados e limitações registrados, com perguntas de revisão. Não chama outro modelo. |
| `/tokens AUDIT_ID` | Mostrar os contadores registrados pelo provedor. Valores ausentes são indicados como indisponíveis. |
| `/relatorio AUDIT_ID` | Consultar o relatório salvo. |
| `/exportar [AUDIT_ID [ARQUIVO]]` | Salvar o Markdown como `anaconda-AUDIT_ID.md` ou no caminho escolhido. Para exportar de novo após novas decisões, informe outro nome. |
| `/comparar AUDIT_ID` | Reexaminar localmente as citações registradas contra o `HEAD` atual. |
| `/checkpoint` e `/retomar` | Salvar e restaurar o contexto da sessão para o repositório atual no perfil da sessão. |
| `/benchmark [CAMINHO_JSON]` | Mostrar os casos do corpus ou pontuar o arquivo de resultados informado. |
| `/doctor` | Verificar o ambiente local e a disponibilidade dos executáveis. |
| `/implementar TEXTO`, `/patches`, `/aplicar PATCH_ID` e `/descartar PATCH_ID` | Pedir e validar estaticamente um patch sem executá-lo, listar os patches, revisar e testar um patch `VALIDADO` antes de aplicá-lo na árvore de trabalho com dupla confirmação e sem commit, ou descartá-lo. [Guia do auto-RSI](auto-rsi.md) |

Você pode omitir `AUDIT_ID` para usar a auditoria ativa após um envio ou uma retomada. Para selecionar outra auditoria do repositório, use `/historico` e `/findings AUDIT_ID`.

Cada linha de `/historico` mostra o estado de seleção registrado: parcial, escopo selecionado ou não informado. Escopo selecionado não garante uma revisão integral. O estado não informado inclui auditorias antigas e valores ausentes ou inválidos; ele não permite concluir qual foi a cobertura.

Ao abrir uma subpasta, o console limita o histórico, as decisões e a exportação às auditorias cujas fontes e vínculos cabem nesse diretório. Um caso iniciado em `src/` pode ser exportado a partir de `src/` ou da raiz Git. Se a auditoria abrange outra pasta, abra o diretório que contém as fontes autorizadas.

O checkpoint registra provedor, modelo, programa solicitado, foco, escopo, orçamento, commit, caso selecionado e o último ID de auditoria,
sem copiar o código-fonte. Se houver uma página seguinte, registra também o caminho relativo
e a posição de leitura. Ao retomar, o console verifica se o `HEAD` mudou e se o escopo
ainda existe. Para abrir o console no checkpoint salvo, execute `anaconda --console retomar`.
Se a próxima página estiver autorizada, a sessão mostra a linha e o comando `/mais` para continuar.
A sessão usa o perfil `.anaconda` do diretório em que foi aberta,
mesmo após `/repo`. Use `anaconda --console --ledger-dir CAMINHO` para abrir o console com outro perfil. Checkpoints de versões anteriores conservam os campos existentes e usam Codex e revisão geral quando esses campos estão ausentes. Auditorias, decisões, políticas e checkpoints ficam no SQLite desse
perfil. A CLI também consulta relatórios em JSON e o console pode exportá-los em Markdown.
O diário de tentativas cobre a auditoria com provedor iniciada por `/auditar` ou pela CLI. Cada tentativa registra um ID, seleção por SHA-256, commit, provedor, modelo, horário e estado. Uma auditoria concluída referencia o relatório na mesma transação. Uma recusa aparece como `refused`, um cancelamento como `interrupted` e outra falha como `failed`. Se o processo terminar sem registrar o resultado, a linha fica em `started`. O recebimento do prompt e a cobrança dependem dos registros do provedor. Perguntas de conversa continuam em memória.

Ao buscar uma palavra, como em `/buscar saldo` ou `anaconda buscar saldo`,
as linhas com a palavra inteira vêm antes de nomes como `saldo_mensal`.
A comparação ignora maiúsculas e minúsculas. Uma ocorrência pode estar em
um comentário, em uma definição ou em outro uso da palavra.

Se a consulta nomeia uma função Python, como `close_order` ou `close_order()`,
a busca usa três grupos, nesta ordem.

1. Linhas com o nome inteiro (`exact_match`).
2. Definições que essa função chama diretamente (`called_by_match`).
3. Demais resultados, incluindo nomes parecidos como `close_order_preview`.

Dentro de cada grupo, a tela ordena por caminho e linha e o JSON de
`--search` por pontuação decrescente. Cada destino lista primeiro as chamadas
feitas pela função pedida. Os limites continuam em 20 resultados, 16 relações
por resultado no JSON e duas na tela. Se o nome inteiro ocupar a página,
use `/search calls:close_order` para ver apenas os destinos. Esse filtro
distingue maiúsculas e minúsculas, conforme os nomes do Python.

Para consumir apenas as localizações em um script, use a ação `--search`
com `--format compact` no escopo que você está autorizado a ler.

```sh
anaconda --repo . --scope src --authorized --search checkout --format compact
anaconda --repo . --scope src --authorized --search calls:checkout --format compact
anaconda --repo . --scope src --authorized --search callers:total --format compact
```

O formato `anaconda-search-locations-v1` escreve uma única linha de JSON. Para
cada item de `results`, `at` contém o índice em `paths` (começa em zero) e o
número da linha no arquivo (começa em um). Em uma busca de texto ou
`calls:`, `callers` indica as origens das chamadas da definição encontrada.
Em `callers:`, `calls` indica os destinos da linha encontrada. Essas listas
usam os mesmos pares e são omitidas quando vazias. `exact_match` e
`called_by_match` só aparecem quando verdadeiros.

Por exemplo, com `paths` igual a `["src/price.py","src/store.py"]`, o resultado
`{"at":[0,1],"callers":[[1,3]]}` indica a definição em `src/price.py:1` e a
chamada em `src/store.py:3`. A busca usa o commit indicado por `commit` e a
mesma política local. Confira `coverage` e `limits` para interpretar omissões.
O JSON compacto inclui os caminhos visíveis e dispensa trechos de código.
Para ler os trechos, a pontuação, os IDs de blobs e as limitações da
análise estática, peça `--format json`. A ordem dos resultados é a mesma.

A busca de chamadas Python segue uma reexportação explícita de função em
`__init__.py` ou em outro módulo. Por exemplo, se `shop/api.py` contém
`from .calc import total as price`, uma chamada a `api.price()` depois de
`from shop import api` pode aparecer em `/search callers:total`. A busca aponta
para a definição em `shop/calc.py`. Se o chamador troca `calc.total`, a primeira
carga de `shop.api` pode demonstrar que o módulo já tinha guardado o valor original.
Na conversa, ao pedir a relação com um chamador, a linha que demonstra a
reexportação acompanha a chamada. Se as duas não couberem juntas no orçamento,
a seleção preserva o alvo principal. Cadeias de reexportações, nomes ambíguos
e importações dinâmicas podem ficar sem resolução.

Em perguntas como ``Explique total() para `checkout` em shop/calc.py`` ou
``Explain total() for `checkout` in shop/calc.py``, o nome junto ao caminho
tem prioridade se estiver definido naquele arquivo. Se apenas `total` estiver
definida ali, a prévia seleciona seu corpo e procura a chamada em `checkout`.
Se a pergunta muda a ordem do caminho e do chamador entre turnos, o
ANACONDA refaz a seleção. Com os mesmos nomes, arquivo, revisão, configurações
e evidências, preserva a confirmação e os turnos recentes que cabem no
orçamento. Se a ordem muda a definição escolhida ou inclui outro chamador,
o novo contexto exige confirmação e começa sem o histórico anterior.

Dentro de uma função, a busca distingue chamadas feitas antes e depois de
uma troca de atributo. Se `pricing.total()` aparece antes de
`pricing.total = replacement`, a primeira chamada ainda aponta para a função
importada. Uma chamada posterior perde esse vínculo. Isso vale também quando
a troca usa outro nome do mesmo módulo. A análise considera a ordem direta
das instruções e pode deixar uma ligação sem resposta em desvios ou laços.

Se o import está dentro da função, a busca acompanha o nome até uma nova
atribuição ou remoção. Um novo import direto pode trocar a origem. Por
exemplo, em `from .calc import total as fee`, seguido de
`from .other import total as fee`, uma chamada entre os imports usa
`calc.total` e outra depois deles usa `other.total`. Uma cópia feita entre
os imports preserva o primeiro valor. Se o nome representa um módulo, a
escrita em um atributo afeta o módulo usado naquela linha.
Se um parâmetro tem o mesmo nome, ele representa o argumento até a linha
do import. Em `def checkout(fee)`, a chamada `fee()` só passa a apontar
para `total` depois de `from .calc import total as fee`. Um import dentro
de um `if` pode deixar o destino incerto. A busca preserva chamadas feitas
antes da condição e volta a seguir um import direto posterior. Quando
um nome pode indicar mais de um módulo, uma atribuição como
`unit.total = other.total` pode afetar qualquer um deles. Nessa situação,
a busca evita confirmar a definição original por outro nome até onde
consegue acompanhar as cópias e os imports.
Uma anotação local sem valor preserva um import local existente. A mesma
ordem vale para um nome de módulo declarado com `global`. Uma variável
local comum pode ocultar um nome externo antes mesmo de receber um valor.
Em `with` e `async with`, cada gerenciador avalia sua entrada antes da
atribuição com `as`. Por exemplo, depois de um import local de `fee`,
`with manager(fee()) as fee` ainda chama a função importada. Dentro do bloco,
o mesmo nome já representa o valor retornado pelo gerenciador.

Ao mostrar o chamador Python, o ANACONDA prioriza a linha da chamada e as
linhas que usam o resultado. Se um texto ou literal de bytes for maior que o
restante do código do chamador, a seleção pode omitir sua atribuição local.
Uma atribuição de uma linha sem referências fica fora do recorte, inclusive
com anotação simples como `label: str`. Um valor referenciado ou um texto
de várias linhas pode sair quando faltar espaço e voltar na próxima pergunta.
A redução só retira instruções completas e preserva os comentários em linha.
Em textos multilinha, títulos Markdown e fragmentos de URL com `#` fazem
parte do texto. Quando o orçamento permite restaurar a atribuição, as
linhas em branco do literal também voltam.

A janela do chamador guarda até seis linhas de corpo por chamada. Se um
literal local grande ocupar o fim da janela, o recorte pode trocar esse
texto por um `return` curto que inclua diretamente o nome do resultado.
A busca desse retorno pode atravessar comentários, linhas em branco e até
quatro atribuições de uma linha com constantes de texto ou bytes a outros
nomes. Uma operação intermediária ou uma troca do resultado interrompe a
busca. Sem espaço para o retorno, a chamada continua tendo prioridade.

Se a pergunta citar vários chamadores, a seleção tenta incluir cada chamada
e seus imports na ordem da pergunta antes de acrescentar os textos opcionais.
A prévia mostra as linhas selecionadas. No prompt, `…` marca a lacuna entre elas.

Em linhas longas, o trecho de até 240 caracteres se desloca para mostrar
a ocorrência. A coluna informada em `snippet_start_column` começa em 1 e
conta caracteres da linha original antes de escapar os controles.
A tela identifica o recorte e mostra como abrir a linha inteira.

A leitura respeita a política e o escopo ativos. Arquivos com sinais de privacidade
detectados são retidos da visualização. Os filtros são heurísticos e não identificam
todos os dados sensíveis. Se o `HEAD` mudar durante a leitura, use `/ler` novamente.

A leitura local admite até 48 KiB por arquivo. Na conversa, um arquivo excluído pelo tamanho continua contando para distinguir caminhos de mesmo nome. Quando a referência identifica esse arquivo, a mensagem informa o limite da captura. Aumentar o orçamento do prompt não altera esse limite. Para recortes de arquivos maiores, veja as condições de Python e Java abaixo.

Uma referência exibida por `/buscar`, como `src/total mensal.py:61`, pode ser usada
diretamente em `/ler`. Na CLI, use `anaconda ler "src/total mensal.py:61" --repo . --scope src`.
No console, você também pode completar o caminho com Tab e acrescentar a linha depois das aspas, como em `/ler "src/total mensal.py":61`.
Informe uma linha positiva que exista no arquivo. Ao indicar apenas o caminho, a leitura começa na linha 1.
O mapa de `/arquitetura` é parcial: apenas um lote de Python é analisado, e imports
dinâmicos ou externos podem ficar de fora. `/cobertura` mostra submissões anteriores,
não uma garantia de que todos os problemas foram encontrados.

`/doctor` consulta versões locais e executáveis no PATH sem testar autenticação. Para
exercitar o benchmark sem modelo, abra a sessão na raiz do checkout e use
`/benchmark benchmarks/synthetic.json`.

Abra o PowerShell na pasta `ANACONDA`. O uso direto pelo checkout requer Python 3.12 a 3.14 e Git. Para revisar com Codex, a CLI oficial precisa estar no PATH com o login feito pelo operador. No Windows o adaptador usa `codex.exe`. O provedor opcional `claude-code` usa a CLI nativa instalada pelo operador. [Claude Code e sua autenticação](claude-code.md)

```powershell
python harness.py --help
python harness.py --repo C:\lab\meu-projeto --scope src --plan --budget-bytes 32000 --authorized
```

Substitua o caminho pelo de um repositório autorizado com pelo menos um commit. O escopo é um arquivo ou diretório relativo à raiz, com barras `/`. Use `.` para a raiz. O JSON do plano mostra o commit, os módulos, a prioridade, a seleção e as omissões. Essa operação pode ser feita sem conta de modelo.

O índice enumera o escopo autorizado em um commit de `HEAD` e consulta caminho, identificador Git e tamanho dos candidatos. A enumeração é limitada a 50.000 entradas e 16 MiB de listagem. Exceder esses limites interrompe a operação. O índice pode ter mais de 32 entradas. A leitura posterior aceita até 32 arquivos, 48 KiB por arquivo e 96 KiB por lote. Edições sem commit ficam fora da revisão.

A formação do lote prioriza objetos Git novos ou alterados em todo o índice. No lote, o planejamento tenta primeiro o conteúdo ainda não submetido ou alterado, em ordem de pontuação do diretório. Dentro de cada diretório, o número de importadores Python detectados no lote desempata a prioridade. O histórico de submissões é atualizado depois de uma auditoria válida. Para planejar, `--budget-bytes` (alias de `--budget-tokens`) reserva uma unidade por byte UTF-8 do prompt, incluindo o foco escolhido. O plano informa quantos arquivos eram elegíveis, quantos foram lidos e quais couberam no orçamento. [Simulador dos pesos](simulador-anaconda.html)

## Perguntas, contexto e cache

Ao abrir `anaconda`, você pode conversar usando somente o que digitar. Para incluir código, selecione o repositório e o escopo ou use `/contexto on` no diretório atual. A confirmação vale para as perguntas seguintes com aquela seleção e configuração. Alterar o commit, escopo, política, modelo, provedor, foco, programa ou orçamento, assim como trocar ou desvincular o caso, inicia uma nova conversa. Selecionar o mesmo caso mantém a conversa. Após `/retomar`, a próxima pergunta volta a mostrar as fontes para confirmação. Só as respostas de uma auditoria passam pela validação de citações e entram no Ledger.

Para obter uma resposta em um script, use `anaconda perguntar "texto" --format json`, uma pergunta entre aspas ou a opção `--prompt`. A opção `--authorized` de um comando inicial autoriza somente aquela ação. O texto vai para a saída padrão. Com `--format json`, a saída inclui `answer`, `selected`, `commit`, `prompt_bytes` e `provider_usage`.

```shell
anaconda "Como funciona /plano?"
anaconda --repo . --scope src --authorized --prompt "O que estes módulos fazem?" --format json
```

O console prepara a seleção de fontes em memória e verifica o commit e a política a cada envio. Cada pergunta admite até 256 KiB e precisa caber no orçamento. A seleção geral de fontes ocupa até metade dos bytes disponíveis após as instruções. Ao citar um arquivo ou uma função como `nome()`, a seleção pode usar o espaço que sobra após as instruções e a pergunta. A busca por nome em um diretório exige uma declaração no lote autorizado.

Para caminhos com espaços ou pontuação, coloque o caminho completo entre aspas, como `"src\pasta com espaco\nota (final), v1.py"`, ou selecione-o com `/escopo`. Em listas, separe caminhos Windows por vírgula e espaço ou coloque cada caminho entre aspas. Após um rótulo de uma letra, use espaço antes das aspas para não parecer uma unidade.

Na pergunta, `src\loja.py:12` identifica o arquivo inteiro. Um traceback como `File "src\loja.py", line 12` ou uma referência com linha e coluna como `src\loja.py:12:4` permite localizar a função da linha 12. Use caminhos relativos ao repositório. O harness ignora referências de rastros com unidade de disco, prefixo de rede ou `..` ao identificar arquivos. Para escolher uma fatia por linha, use `/escopo src/loja.py` e `/fatiar 12`.

O histórico comporta até oito pares completos e até 1 MiB em UTF-8. Alterar a seleção de fontes exige nova confirmação. Quando a próxima pergunta precisa de espaço, o harness descarta os pares mais antigos. Se a própria pergunta com as fontes obrigatórias exceder o limite, o console informa o erro.

Para conferir o tamanho antes de enviar, use `/orcamento prever Como funciona total() em src/loja.py?`. A prévia usa a mesma seleção e o mesmo ajuste ao limite da pergunta real. Mostra o commit, os arquivos e as linhas que cabem, além dos bytes UTF-8 das instruções com a pergunta, das fontes e do histórico. A prévia é local, dispensa o cliente do provedor e preserva a conversa. O envio seguinte verifica de novo o commit, a política e a autorização. Para uma prévia avulsa no terminal, execute `anaconda orcamento prever "Como funciona total() em src/loja.py?" --repo . --scope src`.

Para incluir uma contagem local, use `/orcamento tokens TEXTO` ou `anaconda budget tokens "TEXTO"`. O cálculo considera a prévia completa, já ajustada ao orçamento. Se a biblioteca opcional `tiktoken` e o vocabulário `cl100k_base` estiverem disponíveis localmente, o resultado mostra esse método. Caso contrário, a estimativa divide os bytes UTF-8 por quatro e arredonda para cima. A prévia não baixa o vocabulário. O provedor pode usar outro método. Use `/tokens` para consultar o consumo informado.

No console, `/limpar manter 0` remove os turnos anteriores das próximas perguntas e preserva as fontes aprovadas. Use `/limpar manter 2` para conservar apenas os dois turnos mais recentes. O valor pode ir de 0 a 8. As medidas da última resposta continuam disponíveis em `/cache`.

Recortes numerados seguem para o provedor em texto compacto, aberto por uma legenda única. Cada arquivo começa com `@@ caminho (papel)`, como `alvo` ou `dependência`. Cada linha enviada aparece como `n|texto`, com o número físico da linha no arquivo, e `…` marca as linhas omitidas entre duas linhas enviadas. Nomes sem definição enviada aparecem em `sem definição: Nome (tipo, motivo)`; o rótulo `nomes externos` do alvo omite nomes cuja definição vai no mesmo envio. Um bloco de dependência não traz os próprios imports nem a linha `package`, exceto re-exportações, imports renomeados, sem nomes ou de `__future__`. Do alvo sai o import cujos nomes usados têm bloco de dependência no envio; a confirmação lista essas linhas, que voltam se o orçamento tirar o bloco. Dentro de uma linha, quebras de linha, outros caracteres de controle (exceto tabulação) e caracteres invisíveis de largura zero ou de direção do texto aparecem como `\U{hex}` (por exemplo `\U{2028}` ou `\U{202E}`). Uma barra invertida seguida de `U{` aparece como `\U{5C}`. No caminho do cabeçalho, `(` aparece como `\U{28}`, e no rótulo `sem definição`, `;` aparece como `\U{3B}`. Assim, o conteúdo de um arquivo não consegue simular um cabeçalho nem a linha de outro arquivo. Arquivos inteiros sem recorte continuam em JSON. A confirmação lista os mesmos caminhos e linhas enviados.

Para linguagens com seleção por arquivo, como Go e Rust, defina `/escopo src/total.go` ou `/escopo src/total.rs` e cite um único `nome()`. O arquivo inteiro do commit entra no contexto quando cabe no orçamento.

`/cache` mostra o limite em bytes UTF-8 e o tamanho do último prompt com resposta aceita, incluindo sua serialização após o ajuste ao orçamento. Também mostra os bytes do texto do contexto Git e do histórico em memória, as reutilizações locais e os tokens de entrada, saída e cache informados pelo provedor na última resposta. Os bytes de contexto e histórico medem cada texto em memória. Se uma pergunta falhar na mesma conversa, a medida anterior continua disponível até que você use `/limpar` ou mude o contexto. O Codex decide o reaproveitamento do prefixo. O Claude Code controla o cache na CLI nativa. A elegibilidade depende do modelo e do tamanho do prefixo. Um zero é um valor informado pelo provedor. A indicação “não informado” significa que a medida ainda não existe ou que o contador está ausente ou inválido.

`/tokens` e o Markdown exportado mostram o uso informado pelo provedor. As contagens de leitura, criação e gravação do cache aparecem separadamente. Quando o provedor informa `reasoning_output_tokens`, a contagem de raciocínio aparece junto à de saída. O valor zero é preservado. No Markdown, um campo ausente ou inválido aparece como “não informado”.

### Investigar código Java

Use `/perguntar Confira calcular() em src/contas/Total.java` no console com o repositório e o escopo selecionados, ou passe a mesma pergunta em `--prompt`. O contexto vem do commit Git autorizado. As propostas de código para esse arquivo são pedidas em Java.

Com JDK 17 ou superior no PATH, o ANACONDA encontra declarações por nome. Se o nome aparecer em arquivos diferentes, cite o caminho. Em um único arquivo, o contexto inclui as sobrecargas do nome escolhido. Quando o arquivo completo exceder o orçamento, o recorte inclui o pacote, os imports e os métodos por linhas originais se couberem. Sem um compilador disponível, indique um arquivo Java que caiba inteiro no orçamento.

Em instalações a partir do código-fonte, o analisador também pode funcionar com uma distribuição modular do Java 17 ou superior que inclua `jdk.compiler` e omita `lib/ct.sym`. Nesse caso, o Java usa a versão instalada para compilar o analisador do ANACONDA. Os arquivos do repositório entram como texto para análise. As operações que exigem o JAR verificado continuam a exigir esse arquivo.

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

Para investigar um arquivo Python de até 64 KiB, selecione o próprio arquivo com `/escopo` e pergunte por uma única função. Se o arquivo passar de 48 KiB, o contexto é enviado como um recorte numerado da função, limitado a 48 KiB e sujeito à confirmação e ao orçamento da conversa.

### Recortar uma função TypeScript

No checkout do ANACONDA, execute `python -m pip install ".[typescript]"` com um ambiente virtual criado fora do repositório que será analisado. Cite um arquivo `.ts` ou `.tsx` e uma função com `nome()`, como em `/perguntar Confira formatar() em src/formatar.ts`. Quando `/escopo` já aponta para o arquivo, basta mencionar a função.

Se o arquivo exceder o orçamento, o recorte mantém as sobrecargas e a declaração do commit com as linhas originais. Os imports entram quando há espaço e podem ser reduzidos em perguntas seguintes, conforme o orçamento. A seleção abrange funções de nível superior e funções atribuídas a uma única constante. Se o parser estiver indisponível, indique um arquivo que caiba inteiro ou aumente o orçamento.

### Recortar uma função Go

No checkout do ANACONDA, execute `python -m pip install ".[go]"` com um ambiente virtual criado fora do repositório que será analisado. Cite um arquivo `.go` e uma função de nível superior, como em `/perguntar Confira grupos() em src/grupos.go`. Se o arquivo não couber inteiro, o console recorta a função e orienta o provedor a propor código em Go.

O recorte inclui imports vinculados ou um auxiliar direto e inequívoco do mesmo arquivo quando há espaço. Com um orçamento menor, pode enviar só a função alvo. Métodos com receiver, nomes ambíguos e arquivos com sintaxe inválida requerem uma seleção de arquivo que caiba inteira.

### Recortar uma função Rust

No checkout do ANACONDA, execute `python -m pip install ".[rust]"` com um ambiente virtual criado fora do repositório que será analisado. Cite explicitamente um arquivo `.rs` e uma função livre de nível superior, como em `/perguntar Confira copiar() em src/copiar.rs`. Se o arquivo exceder o orçamento, o recorte mantém a função e seus atributos nas linhas originais. Para métodos, funções em módulos internos, alvos ambíguos, sintaxe inválida ou parser indisponível, selecione um arquivo que caiba inteiro ou aumente o orçamento.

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

A prévia de privacidade e a auditoria verificam o texto e os caminhos selecionados para o prompt. Um formato de credencial reconhecido no nome de arquivo ou de diretório também bloqueia o envio. A prévia oculta esse caminho. Para identificadores específicos da organização, configure exclusões no escopo. Cabeçalhos de chave privada, alguns formatos conhecidos de token e atribuições literais suspeitas bloqueiam o lote inteiro. Também bloqueiam o envio credenciais embutidas em URLs e DSNs (como `postgres://usuario:senha@host` ou `usuario:senha@tcp(host)`), senhas em strings de conexão (`;Password=…`) e chaves cujo último segmento é `pwd`, `pass` ou `passphrase`, inclusive em atribuições sem aspas de arquivos `.properties`, `.env`, `.ini`, `.cfg` e `.conf`. Marcadores, referências como `${DB_PASS}` ou `<senha>` e credenciais padrão em que a senha repete o usuário não bloqueiam. Os alertas mostram caminho, linha e regra. A operação online repete a verificação sobre o próprio lote antes de chamar o Codex. Os detectores são heurísticos e podem omitir formatos desconhecidos ou sinalizar exemplos sintéticos.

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

```powershell
python harness.py --report AUDIT_ID
python harness.py --report AUDIT_ID --format markdown | Out-File -Encoding utf8 revisao.md
python harness.py --status FINDING_ID
python harness.py --transition FINDING_ID --to UNDER_REVIEW --note "Conferindo a regra aplicada ao campo."
python harness.py --repo C:\lab\meu-projeto --compare AUDIT_ID --authorized
```

Substitua os IDs pelos impressos na auditoria. Cada achado nasce como `HYPOTHESIS`. O arquivo, a linha e a citação precisam coincidir com a fonte enviada. O operador decide se a interpretação procede, registra a justificativa de cada transição e decide se entrega o Markdown aos mantenedores. Antes de compartilhar, revise as citações e o caminho local presente nos metadados.

No console, use `/decidir FINDING_ID UNDER_REVIEW Conferindo o contrato da função` e depois `/estado FINDING_ID`. O Markdown reúne citações, decisões com suas justificativas, controles, recibos e limitações registrados até a exportação. O JSON de `--report` preserva a auditoria original. Para exportar todas as auditorias e tentativas de uma investigação, use `/caso-exportar dossie.md`.

Após um novo commit, `--compare` faz uma rechecagem local. No console, selecione o mesmo repositório e escopo da auditoria antes de usar `/comparar AUDIT_ID`. O resultado diferencia trecho na mesma linha, trecho movido, evidência alterada, ocorrência ambígua e arquivo fora da cobertura. A mudança de um trecho nunca promove o achado para `PATCHED` automaticamente.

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
    "groups": {"A": {"o1": 0.8, "o2": 0.2}}
  }
}
```

O exemplo produz Brier score de 0,04 e erro de calibração esperado (ECE) de 0,20. O resultado informa contagem, confiança média e fração observada em dez faixas de mesma largura. A última inclui 1. Faixas vazias têm médias `null`. O formato do corpus versionado também aceita o bloco opcional `calibration`.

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
