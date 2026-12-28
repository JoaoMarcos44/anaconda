# Busca e contexto

No [console](anaconda.md#console-interativo), use `/buscar checkout` para encontrar
o nome, `/search calls:checkout` para seguir o que a função chama e
`/search callers:total` para descobrir quem chama `total`. Confira as linhas
antes de enviar uma pergunta com `/orcamento prever Explique checkout()`.
Os comandos de busca e prévia são locais.

## Declarações em várias linguagens

Use `/buscar defs:Conta` para localizar, por exemplo, uma classe Java, uma estrutura Rust ou uma interface TypeScript. As [gramáticas opcionais](investigacao.md#fontes-em-várias-linguagens) também reconhecem métodos, funções e algumas declarações próprias de cada linguagem, como tabelas SQL e seletores CSS simples.

```text
/indexar
/buscar defs:Conta
/buscar defs:Conta::calcular
/buscar defs:Conta::*@src/Conta.java
/buscar defs:calcular*@src/lib.rs
/buscar --linguagem=Java,Rust defs:calcular
/ler src/Conta.java:18
```

O nome e o caminho distinguem maiúsculas. Para `defs:`, Tab depois de `@` oferece caminhos indexados com suporte a declarações. Duas declarações na mesma linha compartilham um resultado. O JSON registra os tipos em `declaration_kinds`, o total em `coverage.matched_declarations` e o subconjunto de funções e métodos em `coverage.matched_functions`.

Digite `/buscar --linguagem=Rust defs:calcular@src/` e pressione Tab. O menu oferece apenas arquivos Rust de `src/` que estão no índice atual. O filtro de linguagem também vale para os caminhos de `/forense` e os demais seletores de busca. Se o índice já estiver limitado a um lote, as sugestões ficam dentro dele. Para voltar a todos os arquivos elegíveis, rode `/indexar` sem filtros.

Quando duas classes no mesmo arquivo declaram `calcular`, filtre pelo tipo com `defs:Conta::calcular`. Use `defs:Conta::*` para listar os métodos identificados em `Conta`. A busca considera o tipo declarado diretamente na fonte, sem inferir herança, despacho dinâmico ou tipos anônimos. Tipos homônimos em módulos diferentes podem aparecer juntos. Acrescente `@CAMINHO` para escolher o arquivo.

A associação entre tipo e método usa a sintaxe de Python, Java, Rust, Go, JavaScript, TypeScript, C#, PHP, Kotlin, Swift, Scala, Ruby, C++, Objective-C, Dart, Groovy, Visual Basic, Haxe e CUDA. A cobertura varia com a construção. Por exemplo, um método Ruby declarado sobre outro objeto pode ficar sem associação.

`defs:Conta.calcular` equivale a `defs:Conta::calcular`, e um espaço de nomes pode vir antes, como em `defs:loja::Conta::calcular`.

Em buscas com `::`, `coverage.methods_without_owner` conta métodos de nome compatível sem tipo identificado. Eles ficam fora dos resultados qualificados. Um arquivo sem estrutura disponível contribui para `coverage.definition_files_unavailable`. Tente `/buscar calcular` para localizar o texto, inclusive em comentários. A sessão pode reutilizar a estrutura do último lote após conferir a política, o commit, os arquivos e a privacidade. As relações de chamadas têm como destino funções de módulo Python.

`defs:` percorre o escopo inteiro, com arquivos de até 1 MiB, e dispensa as gramáticas em Python, JavaScript, TypeScript, Java, Go, Rust, C, C++, C#, PHP, Kotlin, Swift, Dart e Ruby. Em C e C++, encontra também `typedef` e `#define`. Nas outras linguagens, continua valendo o lote abaixo, e o aviso de busca parcial aparece quando um arquivo que escreve o nome ficou sem leitura.

A busca de texto percorre o escopo inteiro, com arquivos de até 1 MiB, e conta todas as linhas com o termo. Em um escopo maior que uma captura, as palavras inteiras vêm primeiro, o código vem antes dos testes, e um arquivo com muitos resultados deixa espaço para os outros na página. Use `/mais` para ver os próximos 20. O aviso final lista os arquivos com mais resultados fora da página: use `/escopo CAMINHO` e repita a busca para ver um deles. As chamadas entre funções Python são conferidas só no lote capturado. Para o projeto inteiro, use `callers:NOME` ou `calls:NOME`. Um arquivo com um possível segredo entra na contagem de retidos e não aparece. Se a leitura passar de alguns segundos, a busca responde com o que leu e avisa que é parcial.

Para diferenciar um método privado JavaScript de um público, pesquise `defs:#refresh` ou `defs:refresh`. Para métodos com anotações, a busca usa a linha do identificador quando disponível.

## Importações declaradas

Use `imports:` para encontrar o nome literal de um módulo, sem carregar dependências. Uma menção em comentário ou em texto comum fica fora dessa busca. Um asterisco final seleciona um prefixo. O primeiro `@` de um pacote como `@equipe/ui` faz parte do nome. Um segundo `@` indica o caminho no Git.

```text
/buscar --linguagem=Java imports:java.util.*
/buscar --linguagem=Rust imports:std::*
/buscar imports:./util@src/main.ts
/buscar imports:@equipe/ui*@src/App.tsx
/buscar imports:math
```

A busca abrange as formas de importação reconhecidas em Python, Java, Rust, JavaScript, TypeScript, Go, C, C++, CUDA, Objective-C, C#, Kotlin, Swift, Scala, PHP e Dart, além de scripts locais em componentes web compatíveis. Uma referência agrupada como `use std::io::{self, Write}` registra o caminho comum `std::io`. O Anaconda reconhece declarações como `extern crate serde as data` em Rust e `import Ui = require("widgets")` em TypeScript. Em JavaScript e TypeScript, `require("modulo")` e `import("modulo")` com texto literal também contam. Para incluir menções textuais, procure pelo nome sem o seletor.

A busca percorre o escopo inteiro e dispensa as gramáticas em Python, JavaScript, TypeScript, Java, Go, Rust, C, C++, C#, Kotlin, Swift, Dart e PHP. Nas outras linguagens, usa a gramática instalada e um lote de fontes.

O campo `import_modules` agrupa os nomes distintos encontrados em cada linha. `coverage.matched_imports` conta as referências, inclusive repetições. Confira `coverage.import_files_unavailable` para saber quantos arquivos pesquisáveis ficaram sem extração de importações. Uma busca parcial pode omitir resultados.

## Funções com o mesmo nome

Se duas funções se chamam `total`, primeiro localize as definições. Depois
escolha uma pelo caminho do arquivo, relativo à raiz do repositório.

```text
/buscar defs:total
/buscar callers:total@src/preco.py
/buscar calls:total@src/preco.py
```

O segundo comando traz as linhas que chamam a função de `src/preco.py`,
inclusive quando outro arquivo a importa com um apelido. O terceiro mostra
as funções que ela chama. O sufixo `@CAMINHO.py` seleciona somente o lado
nomeado na consulta. O outro lado pode estar em qualquer arquivo autorizado
do escopo. Use `/` entre pastas e respeite as maiúsculas do caminho no Git.
Um caminho indisponível não seleciona uma função homônima em outro arquivo.

No console, rode `/indexar`, digite `/buscar callers:total@src/` e pressione
Tab. Para `calls:` e `callers:`, a lista mostra até 100 arquivos Python já indexados e conserva os
espaços, acentos e maiúsculas dos caminhos. A consulta inteira tem limite de
512 caracteres. No shell, coloque a consulta entre aspas quando houver espaços.

Os três seletores distinguem maiúsculas nos nomes Python e aceitam prefixos,
como `defs:calcular_*` e `callers:calcular_*@src/preco.py`. Em `.py`, além das classes
e dos métodos qualificados em `defs:`, a busca considera `def` e `async def` de módulo
com vínculo único e estável. Para métodos use `defs:Tipo::método`. Nomes redefinidos podem ficar
de fora. Para encontrar também esses usos, consulte o nome como texto.

Quando nenhuma função Python tem o nome, `callers:` lista os lugares que o escrevem no código, em qualquer linguagem e
também para métodos, com a função em volta de cada um. Use `callers:Loja.fechar` para escolher o tipo. Esses usos são
achados pelo nome. Em JavaScript e TypeScript, `import_proven` marca os que importam o arquivo da definição. O JSON traz
tudo em `uses`.

`callers:` percorre todos os arquivos Python do escopo, sem o limite de 32 arquivos e 96 KiB de uma captura,
porque a consulta não envia nada. A busca analisa só os arquivos que escrevem o nome e encontra chamadas em
funções, métodos, funções aninhadas, lambdas, decoradores e no corpo do módulo ou da classe. Se uma função
importa o nome dentro de um `if` ou `try`, a ligação só aparece quando todos os imports levam à mesma função.
`coverage.unresolved_calls` conta as chamadas que usam o nome sem prova do destino, como `objeto.total()`.
Arquivos retidos pelo filtro de privacidade ficam de fora e aparecem no aviso.

O arquivo indicado tem prioridade dentro dos limites de leitura e análise.
Se a busca atingir o limite do lote, da análise Python ou das relações entre
funções, tente usar `/escopo src` no console ou `--scope src` no terminal.
O aviso também informa quantos arquivos excederam o limite individual de
tamanho ou apresentaram erro de sintaxe. Reduzir o escopo não corrige esses
casos. Uma lista vazia cobre apenas o que a busca conseguiu resolver.

## Ordem dos resultados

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

## Localizações para scripts

Para consumir apenas as localizações em um script, use a ação `--search`
com `--format compact` no escopo que você está autorizado a ler.

```sh
anaconda --repo . --scope src --authorized --search checkout --format compact
anaconda --repo . --scope src --authorized --search defs:total --format compact
anaconda --repo . --scope src --authorized --language Rust --search defs:total --format compact
anaconda --repo . --scope src --authorized --language Rust --search "imports:std::*" --format compact
anaconda --repo . --scope src --authorized --search calls:checkout --format compact
anaconda --repo . --scope src --authorized --search callers:total --format compact
```

O formato `anaconda-search-locations-v1` escreve uma única linha de JSON. Para
cada item de `results`, `at` contém o índice em `paths` (começa em zero) e o
número da linha no arquivo (começa em um). Em uma busca de texto ou
`calls:`, `callers` indica as origens das chamadas da definição encontrada.
Em `callers:`, `calls` indica os destinos da linha encontrada. Em `defs:` e
`imports:`, cada localização aponta à declaração ou importação encontrada e dispensa relações. Essas listas
usam os mesmos pares e são omitidas quando vazias. `exact_match` e
`called_by_match` só aparecem quando verdadeiros.

Por exemplo, com `paths` igual a `["src/price.py","src/store.py"]`, o resultado
`{"at":[0,1],"callers":[[1,3]]}` indica a definição em `src/price.py:1` e a
chamada em `src/store.py:3`. A busca usa o commit indicado por `commit` e a
mesma política local. Confira `coverage` e `limits` para interpretar omissões.
O JSON compacto inclui os caminhos visíveis e dispensa trechos de código.
Para ler os trechos, a pontuação, os IDs de blobs e as limitações da
análise estática, peça `--format json`. A ordem dos resultados é a mesma.

## Chamadas entre arquivos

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

## Imports e mudanças de valor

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

Em um bloco direto da função, a busca avalia primeiro a condição de um
`if`, o valor de um `match`, o iterável de um `for` ou as entradas de um
`with`. Uma mudança no corpo preserva as chamadas anteriores. Já a condição
de um `while` pode ver uma mudança da iteração anterior. Em uma expressão
geradora, só o primeiro iterável é avaliado na criação. O restante pode
executar mais tarde. Veja os [controles de ordem de avaliação](purple-scenarios.md#chamadas-antes-do-corpo-de-um-bloco).

## Linhas que explicam uma chamada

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

Para ver a origem de uma função junto com o cálculo, pergunte
`Explique checkout() em shop/app.py e mostre a linha de importação.`
Em inglês, use `Explain checkout() in shop/app.py and show the import statement.`
Se o recorte já inclui a definição de uma dependência, o pedido explícito
mantém também o import que liga os arquivos quando há espaço. Com menos
espaço, o ANACONDA pode voltar ao recorte compacto com a definição.
A seleção só recupera linhas da própria prévia.

## Testes que cobrem uma função

Pergunte `Quais testes cobrem price()?` para localizar as chamadas nos testes.
Entre os arquivos lidos, a seleção dá prioridade aos testes antes de atingir
o limite de 100 locais de uso por busca. Um teste indireto chama outra função
que, por sua vez, chama o alvo. Nesse caso, a prévia indica o caminho do teste,
a linha e o nome da função intermediária.

A prévia só cita o teste quando as fontes mostram uma chamada em cada
etapa do caminho. Se uma etapa ficar de fora pelo limite de bytes ou por
um possível segredo, a contagem indica quantos caminhos estão nas fontes.
Por exemplo, `(2/5)` significa que o ANACONDA encontrou cinco caminhos
e conseguiu mostrar as chamadas de dois deles.

Se não houver teste direto e sobrar espaço depois dos avisos, a prévia
tenta incluir mais chamadas do caminho e os testes que couberem com as
respectivas referências. Com um orçamento pequeno, você pode ver só a
chamada intermediária. Nesse caso, `(0/1)` indica que o único caminho
encontrado ainda está incompleto nas fontes.

Quando vários arquivos de teste repetem o nome da função e ainda faltam
chamadas, a seleção pode usar os papéis curtos `(chamada)` e `(teste)`.
O nome da função e a contagem permanecem nos avisos. Para aproveitar o espaço,
a seleção pode mostrar a definição completa antes de acrescentar outros testes.
Cada chamada citada continua com o arquivo e o número da linha nas fontes.

Chamadas consecutivas do mesmo arquivo para a mesma função podem dividir
uma referência. Em `tests/test_cart.py:4,7,10 (total)`, os testes chamam
`total` nas linhas 4, 7 e 10. Com pouco espaço, a lista de referências
pode ser mais curta que o recorte de código.

Em Python, a busca só liga um teste a uma função intermediária quando encontra
a chamada e consegue identificar a função chamada. Um parâmetro, uma variável
com o mesmo nome ou uma função importada de outro módulo podem indicar outro
destino. Por exemplo, conferir `callable(quote)` não executa `quote()`.
O analisador também reconhece uma chamada importada diretamente no corpo do
arquivo de teste, inclusive em um `assert` simples. Chamadas dinâmicas podem
ficar fora da lista.

Se um teste atribuir `cost = quote` e depois executar `cost(5)`, a prévia
indica a linha de `cost(5)`. Numa chamada de método quebrada em mais de uma
linha, procure a linha que contém o nome do método. O aviso de uso sem
prova de destino pode aparecer junto de uma chamada indireta identificada
no mesmo teste. Isso acontece quando o teste também usa um nome que a
análise não conseguiu resolver.

O aviso `busca parcial` indica que a lista pode estar incompleta. A busca
indireta acompanha até três funções intermediárias por caminho e examina
até oito funções no total. Se ainda houver caminhos a explorar ao atingir
um limite, a lista de testes indiretos recebe o aviso. A busca direta tem
seus próprios limites. Para medir a cobertura durante a execução, rode os
testes com a ferramenta do projeto.

## Caminhos e linhas

Para caminhos com espaços ou pontuação, coloque o caminho completo entre aspas, como `"src\pasta com espaco\nota (final), v1.py"`, ou selecione-o com `/escopo`. Em listas, separe caminhos Windows por vírgula e espaço ou coloque cada caminho entre aspas. Após um rótulo de uma letra, use espaço antes das aspas para não parecer uma unidade.

Na pergunta, `src\loja.py:12` identifica o arquivo inteiro. Um traceback como `File "src\loja.py", line 12` ou uma referência com linha e coluna como `src\loja.py:12:4` permite localizar a função da linha 12. Use caminhos relativos ao repositório. O harness ignora referências de rastros com unidade de disco, prefixo de rede ou `..` ao identificar arquivos. Para escolher uma fatia por linha, use `/escopo src/loja.py` e `/fatiar 12`.

## Linhas do prompt

Recortes numerados seguem para o provedor em texto compacto, aberto por uma legenda única. Cada arquivo começa com `@@ caminho (papel)`, como `alvo` ou `dependência`. Cada linha enviada aparece como `n|texto`, com o número físico da linha no arquivo, e `…` marca as linhas omitidas entre duas linhas enviadas. Nomes sem definição enviada aparecem em `sem definição: Nome (tipo, motivo)`; o rótulo `nomes externos` do alvo omite nomes cuja definição vai no mesmo envio. Um bloco de dependência não traz os próprios imports nem a linha `package`, exceto re-exportações, imports renomeados, sem nomes ou de `__future__`. Por padrão, o alvo omite o import cujos nomes usados já têm bloco de dependência no envio. A confirmação lista essas linhas, que voltam se o orçamento retirar o bloco. Dentro de uma linha, quebras de linha, outros caracteres de controle (exceto tabulação) e caracteres invisíveis de largura zero ou de direção do texto aparecem como `\U{hex}` (por exemplo `\U{2028}` ou `\U{202E}`). Uma barra invertida seguida de `U{` aparece como `\U{5C}`. No caminho do cabeçalho, `(` aparece como `\U{28}`, e no rótulo `sem definição`, `;` aparece como `\U{3B}`. Assim, o conteúdo de um arquivo não consegue simular um cabeçalho nem a linha de outro arquivo. Arquivos inteiros sem recorte continuam em JSON. A confirmação lista os mesmos caminhos e linhas enviados.

Para linguagens com seleção por arquivo, como Go e Rust, defina `/escopo src/total.go` ou `/escopo src/total.rs` e cite um único `nome()`. O arquivo inteiro do commit entra no contexto quando cabe no orçamento.

Para conferir a contagem local de tokens, ajustar o orçamento ou gerenciar
o histórico, consulte [Perguntas, contexto e cache](anaconda.md#perguntas-contexto-e-cache).
