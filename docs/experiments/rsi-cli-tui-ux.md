# Ciclos de RSI do CLI e da TUI

A base é `7aa826d9e76b4bcbed7d0763d9ca3a4ee8d76d39`. Os ciclos usam repositórios Git sintéticos, comparam comportamentos antes e depois e mantêm a suíte de regressão como critério de aceitação. O login é exercitado com um processo substituto. A avaliação estática e os fluxos de interface rodam localmente.

## Leitura, fatiamento e login

| Jornada | Base | Candidato |
| --- | --- | --- |
| Continuar `anaconda ler` em outro processo | A dica apontava para `/mais`, que precisa do estado da sessão. | A dica indica a linha seguinte com `anaconda ler`. Em modo rico, o comando avulso começa na linha solicitada. |
| Completar um caminho com linha | Tab deixava de sugerir arquivos ao encontrar o sufixo da linha. | Tab preserva a linha digitada e completa o caminho do índice. |
| Fatiar arquivo com espaço no nome | Tab sugeria apenas `off`. A referência com as aspas fechadas antes do sufixo era recusada. | Tab oferece arquivos Python e Java. O comando de fatiamento aceita a mesma posição das aspas que o de leitura. |
| Entrar em terminal sem navegador local | O ANACONDA oferecia o fluxo de navegador do Codex. | `login dispositivo` chama `codex login --device-auth` e confirma a sessão pelo cliente oficial. |

A primeira rodada comparativa reproduziu cinco falhas de interface. Uma rodada adicional reproduziu uma falha de Tab com a referência inteira entre aspas. A suíte completa também encontrou duas expectativas de texto da ajuda que precisaram ser atualizadas para refletir a sintaxe do novo login. Os testes continuam conferindo o alinhamento nos modos rico e simples.

## Diário do RSI

A CLI lia o diário para verificar a cadeia e abria o arquivo uma segunda vez para montar o resumo. O teste com um diário sintético confirmou as duas aberturas. O candidato verifica e retém as últimas dez entradas em uma passagem. O modo texto preserva a saída observada e o modo JSON fornece o resumo e o hash da última entrada.

Com o mesmo diário sintético de 20.000 entradas válidas, a saída em texto foi igual. Após importar a CLI e antes de chamar `rsi status`, foi ativado `tracemalloc` em cada checkout. O pico de memória Python caiu de 12.245.631 para 2.266.533 bytes, uma diferença de 81,5%. A medição cobre as alocações rastreadas pelo Python e pertence a essa fixture.

Em uma segunda medição, `tracemalloc` foi ativado após importar também o
módulo RSI. Isso isolou as alocações da consulta. Cada par produziu a mesma
saída em texto.

| Entradas | Pico da base em bytes | Pico do candidato em bytes |
| --- | ---: | ---: |
| 1.000 | 586.894 | 63.908 |
| 20.000 | 11.221.406 | 63.976 |
| 100.000 | 56.010.528 | 63.850 |

Para repetir os testes focados, use o ambiente de testes do projeto.

```sh
python -m pytest -q -p no:cacheprovider tests/test_anaconda_reader.py tests/test_tui_c5.py tests/test_tui_c6.py tests/test_session_rich_views.py tests/test_codex_oauth.py tests/test_codex_login_routing.py tests/test_rsi.py tests/test_docs_auto_rsi.py
```

## Verificação de OAuth

O fluxo delegado foi conferido nas diretrizes do Codex e no quickstart de Sign in with ChatGPT. O teste local cobre seleção do modo, saída visível do terminal e reconfirmação de sessão com o cliente simulado. A elegibilidade e a autorização efetiva de uma conta específica dependem da sessão do titular e do plano ou workspace. [Regras de autenticação e referência oficial](../identidade.md#oauth-do-chatgpt-no-anaconda)

## Controles de ponta a ponta

A suíte executada em Linux com Python 3.12 e JDK 21 registrou 6.764 testes
passando na base e 6.777 na revisão `8d5f5ba`. A comparação dos relatórios JUnit
não encontrou divergência de desfecho nos 6.803 identificadores em comum.
O teste original de fatiamento foi parametrizado para conferir também um
arquivo com espaço no nome. As sondas de busca e retomada de investigação
preservaram os resultados.

O wheel instalado fora do checkout executou a sequência indexar, completar
uma referência com Tab, ler e avançar em um pseudoterminal real de 50, 80 e 120
colunas. A leitura em dois processos e o diário JSON também passaram no shell.

Na rodada seguinte, dois testes reproduziram a ausência de sugestões de pasta
em `/escopo`. O candidato deriva as pastas dos caminhos elegíveis que já estão
no índice, sem consultar o sistema de arquivos. A rodada focada passou com
129 testes e um ignorado. A rodada de controle de layout e rotas passou com
411 testes.

A revisão `214b6fe`, com conclusão de pastas, passou a suíte local completa
com 6.778 testes. Uma varredura posterior encontrou linhas de 45 colunas na
ajuda do CLI quando o terminal tinha de 40 a 44. O candidato quebra a linha
entre os aliases da opção. Os controles conferiram CLI e TUI em todas as
93 larguras de 8 a 100 colunas.

O diagnóstico de um perfil Codex sem sessão passou a indicar os dois caminhos
de autenticação na sintaxe do ambiente em que foi consultado. Os testes
conferem a mensagem e verificam que consultar o estado não inicia o login.

Os testes de largura passaram em Python 3.12, 3.13 e 3.14. As versões do
`argparse` podem repetir o argumento `BYTES` em cada alias ou exibi-lo uma vez.
O controle aceita as duas grafias e exige que os nomes e o argumento apareçam
completos na largura disponível.

Dois testes de roteamento reproduziram a queda de `rsi status` e `rsi ciclo` no
fluxo de conversa quando as opções vinham antes de `rsi`. O mesmo texto no
console agora aponta para a sintaxe da CLI. O controle substitui a conversa
por uma função que falha se for chamada.

Uma tentativa de abrir um arquivo inexistente ou ir além do fim de outro
arquivo apagava a página que estava aberta. O controle abre a primeira página,
provoca o erro e pede `/mais`. O candidato continua na linha 61 do arquivo
anterior. Os 134 testes de leitura, console e investigação passaram, incluindo
as recusas de privacidade e a validação de commit.

A barra do console agora identifica `rsi status` e `rsi ciclo` como comandos
do shell antes do Enter. O controle reproduziu a antiga indicação de pergunta
ao modelo e a rodada de 114 testes focados passou.

O wheel da revisão `33384d4` passou em pseudoterminais reais de 42, 50, 80 e
120 colunas. A sonda confirmou Tab, leitura, continuidade após uma referência
inválida e orientação local ao digitar `rsi status` na TUI. A revisão de código
`6129d7f` passou com 6.786 testes na suíte local.

A revisão `ef21278` passou com 6.787 testes, 27 ignorados e 13 falhas esperadas
em Linux, Python 3.12 e JDK 21. Os 6.803 identificadores em comum com a base
tiveram os mesmos desfechos. A análise estática offline do mesmo escopo da
base examinou os mesmos 15 arquivos nas duas versões, sem chamada a provedor.
Os dois relatórios passaram na verificação do selo.

O login por dispositivo também funciona com a saída padrão redirecionada se
a saída de erros continuar no terminal. O teste em pseudoterminal usou um
subprocesso simulado. O código de teste apareceu no terminal e o texto de
confirmação ficou no pipe. A rodada de autenticação passou com 100 testes.

## Busca por nome e leitura da ocorrência

A continuação parte de `eaa933b`. Ao procurar `saldo`, 24 nomes como
`saldo_mensal_0` em um arquivo anterior ocupavam todas as 20 vagas.
A nova ordem prioriza a palavra inteira antes do corte, inclusive em
`saldo()`. A pontuação e o limite permanecem iguais. As consultas com
várias palavras continuam usando a ordenação anterior.

| Controle local | Base | Candidato |
| --- | ---: | ---: |
| Palavra inteira no primeiro resultado entre 24 nomes parecidos | 0/8 | 8/8 |
| Termo visível depois de 480 caracteres de texto | 0/8 | 8/8 |
| Consultas sem ocorrência com lista vazia | 8/8 | 8/8 |
| Busca por componente com os 24 candidatos esperados | 8/8 | 8/8 |
| Palavra inteira no primeiro resultado em sete arquivos do projeto | 52/110 | 110/110 |
| Palavra inteira entre os primeiros 20 nesses arquivos | 110/110 | 110/110 |

O controle independente usa os arquivos de `anaconda_harness` da base
`commands.py`, `console_ui.py`, `launcher.py`, `reader.py`, `report_ui.py`,
`retrieval.py` e `session_state.py` na raiz de um repositório temporário.
Extraia as palavras com `re.findall(r"\w+", texto)`, aplique `casefold()`
e remova repetições. Separe cada palavra distinta nos sublinhados e conte
os componentes que diferem da palavra original. Consulte cada palavra
alfabética de três ou mais caracteres que também apareça como componente
pelo menos duas vezes. Confira a palavra inteira na linha original do
primeiro resultado JSON. Os totais de candidatos e relações permaneceram
iguais nas 110 consultas. A medida cobre localização textual. Uma palavra
inteira em comentário também conta como acerto.

O recorte usa a posição na linha original, inclusive em nomes compostos
maiores que a janela. A montagem dos trechos e das relações ocorre apenas
para os resultados retornados. Em dois arquivos JavaScript com 20 mil
linhas `x` cada, a busca por `x` teve pico de alocações Python de 45.146.824
bytes na base e 27.242.447 no candidato. A medição usa `tracemalloc` em
Python 3.12 após carregar o inventário e uma consulta de aquecimento.

Para repetir os testes de regressão, execute
`python -m pytest -q tests/test_search_relation_display.py`.
Em pseudoterminais de 42, 50, 80 e 120 colunas, a busca priorizou o nome
inteiro, mostrou a ocorrência no fim de uma linha longa e permitiu abrir
o arquivo com espaço no nome na linha selecionada.
