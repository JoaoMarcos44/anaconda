# Cenários de busca e seleção do Purple Team

Escolha a diferença que deseja reproduzir e rode o exemplo a partir da raiz
do checkout. Cada par mantém um caso em que a chamada deve aparecer e outro
em que deve ficar de fora. O [guia do Purple Team](purple-team.md) explica
as métricas, os orçamentos e a leitura de relatórios salvos. Os [controles
básicos e históricos](purple-team.md#repetir-regressões-históricas) também
ficam no guia.

- [Cópias de funções e módulos](#cópias-de-funções-e-módulos)
- [Atribuições encadeadas](#atribuições-encadeadas)
- [Nomes importados e reutilizados](#nomes-importados-e-reutilizados)
- [Imports locais de origens diferentes](#imports-locais-de-origens-diferentes)
- [Mudanças condicionais de nomes](#mudanças-condicionais-de-nomes)
- [Chamadas antes do corpo de um bloco](#chamadas-antes-do-corpo-de-um-bloco)
- [Retornos após vários textos](#retornos-após-vários-textos)
- [Funções movidas para outro módulo](#funções-movidas-para-outro-módulo)
- [Nomes publicados pelo pacote](#nomes-publicados-pelo-pacote)
- [Nomes temporários](#nomes-temporários)
- [Nomes locais que mudam de valor](#nomes-locais-que-mudam-de-valor)
- [Linhas necessárias e dispensáveis](#linhas-necessárias-e-dispensáveis)
- [Comentários e linhas em branco](#comentários-e-linhas-em-branco)

## Cópias de funções e módulos

Use `--suite aliases` para comparar oito pares com os mesmos nomes de chamada. O lado vermelho varia a origem da referência, a ordem de uma escrita, um parâmetro ou uma variável de iteração. O lado azul verifica o destino nas três buscas e a presença das linhas que explicam o vínculo na prévia, inclusive as atribuições intermediárias.

```bash
anaconda-experiment purple-team --suite aliases --strict --baseline benchmarks/purple-team-1c4574c.json
anaconda-experiment purple-team --suite aliases --scenario copy-reexport --budget-bytes 2400 --format text
```

A [referência em 1c4574c](../benchmarks/purple-team-1c4574c.json) usa os mesmos exemplos e orçamentos sem contagem de tokens. Em cada orçamento faltavam sete chamadas e aparecia uma chamada indevida por escrita em outra referência ao mesmo módulo. Com a correção foram incluídas as oito chamadas certas e excluídas as oito negativas. Com `cl100k_base`, o custo dos 16 prompts passou de 9.646 para 10.145 tokens por orçamento. O aumento inclui a evidência recuperada.

A análise estática segue atribuições diretas a nomes simples, com até 16 linhas de atribuições na cadeia. Uma cópia da função mantém o valor capturado. Uma cópia do módulo observa mudanças nos seus membros. Se uma cadeia ultrapassar o limite, ela ainda pode indicar que um membro foi substituído. A cadeia incompleta não comprova uma chamada. Uma expressão calculada, uma atribuição condicional ou uma ligação ambígua pode ficar sem resolução.

## Atribuições encadeadas

Em `unit = charge = unit.total`, o Python avalia `unit.total` uma vez, antes de substituir `unit`. Os dois nomes recebem a mesma função. Já em `first = second = rates`, os nomes se referem ao mesmo módulo. Uma escrita em `second.total` também altera o que `first.total` e `rates.total` vão chamar.

```sh
anaconda-experiment purple-team --suite chains --baseline benchmarks/purple-team-7d1de9a.json --breakdown --strict --format text
anaconda-experiment purple-team --suite chains --scenario chain-source --format text
anaconda-experiment purple-team --suite chains --scenario chain-write --format text
```

Os seis pares exercitam atribuições locais, nomes de módulo, reuso do nome da origem, ordem de captura, escrita por outro nome e reexportação por pacote. A linha da atribuição conta uma vez no limite de 16 linhas mesmo quando há vários destinos. A regra exige nomes simples à esquerda e uma referência direta à direita. O desempacotamento e os destinos mistos, como uma combinação de nome e atributo, ficam fora dessa regra.

Na [referência de 7d1de9a](../benchmarks/purple-team-7d1de9a.json), faltavam cinco chamadas e uma ligação indevida aparecia nas três buscas e em cada prévia. Os seis positivos e os seis negativos passaram após a correção. As chamadas recuperadas acrescentaram 419 tokens e a exclusão da relação incorreta retirou 74. Os 12 prompts passaram de 7.276 para 7.621 tokens por orçamento com `cl100k_base`.

## Nomes importados e reutilizados

Uma função pode importar um módulo como `fee`, fazer `fee = fee.total` e chamar `fee()`. Para saber qual arquivo consultar, é preciso localizar o import em vigor ao ler `fee.total`. Se houver um segundo import, os usos posteriores seguem o novo valor. Uma cópia feita antes continua ligada ao que foi guardado.

```sh
anaconda-experiment purple-team --suite imports --baseline benchmarks/purple-team-65c2652.json --breakdown --strict --format text
anaconda-experiment purple-team --suite imports --scenario import-between --format text
anaconda-experiment purple-team --suite imports --scenario import-conditional --format text
```

Os oito pares cobrem troca do nome, exclusão de uma cópia, escrita antes e depois da troca, reimportação e alterações condicionais. Uma possível escrita dentro de um `if` ou laço afeta o módulo acessível ao entrar no bloco. Chamadas e capturas anteriores ao bloco mantêm a ligação que tinham. A busca continua conservadora dentro de um laço, pois uma chamada pode ocorrer depois de uma escrita da iteração anterior. Imports locais conflitantes ou sem origem comprovada podem ficar sem resolução.

Na [referência de 65c2652](../benchmarks/purple-team-65c2652.json), as três buscas e as prévias em cada orçamento apresentavam seis omissões e duas relações incorretas. Com a correção os oito positivos e oito negativos passaram. Os 16 prompts passaram de 9.788 para 10.118 tokens por orçamento com `cl100k_base`, incluindo as linhas recuperadas.

## Imports locais de origens diferentes

Em `--suite reimports`, o mesmo nome local troca de origem ao longo
de uma função. Por exemplo, a primeira chamada abaixo vai para
`calc.total`. A segunda vai para `other.total`.

```python
def checkout():
    from .calc import total as fee
    amount = fee()
    from .other import total as fee
    return amount, fee()
```

O conjunto também cobre a cópia de uma função antes da troca e a
substituição de um atributo por outro nome para o módulo. Uma troca de
nome preserva a mudança no módulo original. Imports condicionais e
conflitos na raiz de um pacote podem impedir uma conclusão.

```sh
anaconda-experiment purple-team --repeat benchmarks/purple-team-448ae0f.json --baseline benchmarks/purple-team-448ae0f.json --strict --format text
anaconda-experiment purple-team --suite reimports --scenario switch-write --format text
```

A [referência de 448ae0f](../benchmarks/purple-team-448ae0f.json) perdeu
seis chamadas e aceitou duas ligações indevidas em cada busca e orçamento.
Com a correção, os oito controles positivos e oito negativos passaram.
As 16 prévias de cada orçamento passaram de 9.788 para 10.099 tokens
com `cl100k_base`. Para medir a referência, use o catálogo que introduziu
`reimports` com o restante do código em `448ae0f` e execute
`anaconda-experiment purple-team --suite reimports --breakdown`.

## Mudanças condicionais de nomes

A suíte `branches` verifica chamadas feitas antes de uma condição e depois
de um novo vínculo explícito. Também confere alterações feitas por outro
nome que pode representar o mesmo módulo.

```python
def checkout(flag):
    from . import calc, other
    unit = calc
    if flag:
        unit = other
    unit.total = other.total
    return calc.total()
```

Com `flag` falso, a atribuição substitui `calc.total`. A busca deixa a
chamada sem destino confirmado porque o resultado depende do caminho.
Uma cópia de `unit` também pode alterar o mesmo módulo. Uma variável de
iteração com o mesmo nome tem escopo próprio.

```sh
anaconda-experiment purple-team --repeat benchmarks/purple-team-e1d8a5e.json --baseline benchmarks/purple-team-e1d8a5e.json --format text --strict
anaconda-experiment purple-team --suite branches --scenario branch-copy --format text
```

A [referência de e1d8a5e](../benchmarks/purple-team-e1d8a5e.json) usa o
catálogo que introduziu `branches` com o restante do código em `e1d8a5e`.
Cada busca e orçamento recuperou quatro chamadas e eliminou quatro falsos
positivos. As 16 prévias passaram de 10.080 para 10.110 tokens por orçamento
com `cl100k_base`.

## Chamadas antes do corpo de um bloco

A suíte `headers` verifica qual função está disponível ao avaliar a condição
de um `if`, o valor de um `match`, o iterável de um `for` ou a entrada de
um `with`. Em `header-match`, a chamada acontece antes de o bloco substituir
o nome que representa o módulo.

```python
def checkout():
    from . import calc as rates
    unit = rates
    match unit.total():
        case _: unit = None
```

O controle negativo troca o módulo importado. Nos pares `header-earlier` e
`header-managers`, uma escrita anterior por outro nome pode ter substituído
a função. A busca também trata com cautela expressões que podem se repetir,
como a condição de um `while`, e chamadas adiadas dentro de geradores.

```sh
anaconda-experiment purple-team --suite headers --scenario header-match --format text
anaconda-experiment purple-team --repeat benchmarks/purple-team-5c9b915.json --baseline benchmarks/purple-team-5c9b915.json --strict --format text
```

A [referência de 5c9b915](../benchmarks/purple-team-5c9b915.json) usa o novo
catálogo com a busca e a prévia de `5c9b915`. Cada busca e orçamento recuperou
sete chamadas e manteve os sete controles negativos de fora. A referência usa
bytes. Em uma medição separada com `cl100k_base`, incluir as chamadas elevou
o total das 14 prévias de 8.316 para 8.899 tokens por orçamento.

## Retornos após vários textos

Se o valor de uma chamada volta ao usuário depois de dois textos de apresentação e várias linhas de comentário, a busca pode identificar a função certa e ainda omitir o `return`. O conjunto `returns` verifica separadamente a chamada, o retorno e os textos que devem ficar dentro ou fora da prévia.

```sh
anaconda-experiment purple-team --repeat benchmarks/purple-team-17e5348.json --baseline benchmarks/purple-team-17e5348.json --strict --format text
anaconda-experiment purple-team --suite returns --scenario return-used --format html > result.html
anaconda-experiment purple-team --suite returns --scenario return-near --budget-bytes 2060 --budget-bytes 2400 --format compact
```

A janela padrão considera até cinco instruções depois da chamada para recuperar um retorno direto. Pode atravessar até quatro atribuições de uma linha com constantes de texto ou bytes, sem contar comentários isolados e linhas vazias. A análise para se encontrar outra operação ou se o nome do resultado tiver sido sobrescrito. Um texto pedido na pergunta ou usado pelo código ainda pode ser incluído. Em um orçamento menor, a chamada e as linhas que explicam sua origem têm prioridade sobre um retorno simples.

Na [referência de 17e5348](../benchmarks/purple-team-17e5348.json), todos os pares já tinham a ligação correta. Cinco dos seis positivos não mostravam o retorno. Com a correção os seis pares passaram e os 12 prompts passaram de 7.579 para 7.616 tokens de `cl100k_base` por orçamento. A métrica `incomplete_evidence` identifica uma linha necessária ausente mesmo com precisão e recall de 100%.

## Funções movidas para outro módulo

Um módulo público pode continuar importando uma função que passou para outro arquivo. Por exemplo, no Anaconda, `planning.py` usa `physical_lines` por meio de `slicing.py`, que importa a implementação de `python_bindings.py`. O conjunto `facades` verifica se a busca chega à definição e se a prévia mostra a origem da chamada.

```sh
anaconda-experiment purple-team --suite facades --scenario facade-split --format text
anaconda-experiment purple-team --suite facades --scenario facade-load --format html > load.html
anaconda-experiment purple-team --repeat benchmarks/purple-team-7de3e7f.json --baseline benchmarks/purple-team-7de3e7f.json --strict
```

Os sete pares verificam imports com vários nomes, renomeação, cópias, substituições, mudanças de atributo, imports locais e a primeira carga do módulo. Se o chamador altera a implementação, a ordem importa. Uma função que o módulo já capturou continua disponível. O par `facade-load` exige a linha da carga anterior que comprova essa ordem.

A análise segue um único intermediário explícito e compartilha o limite de 16 linhas de atribuições com o chamador. Imports ambíguos, nomes instáveis e cadeias de dois intermediários continuam sem resolução. O harness lê apenas os arquivos autorizados e nunca importa o código do exemplo.

Na [referência de 7de3e7f](../benchmarks/purple-team-7de3e7f.json), os sete chamadores positivos estavam ausentes. Após a correção, as três buscas e as prévias nos três orçamentos padrão identificaram os sete positivos e excluíram os sete negativos. Com as linhas recuperadas, os 14 prompts passaram de 8.316 para 8.950 tokens de `cl100k_base` por orçamento.

## Nomes publicados pelo pacote

Em `--suite exports`, os dois controles mantêm o mesmo chamador. Só muda o conteúdo de `shop/__init__.py`. Os quatro pares verificam a origem da função publicada, a ordem entre cópia e substituição, a cópia de um módulo e a troca posterior do nome publicado. A prévia precisa mostrar tanto o import quanto as atribuições que explicam a chamada. O limite de 16 linhas de atribuição é compartilhado entre pacote e chamador.

```bash
anaconda-experiment purple-team --suite exports --strict --baseline benchmarks/purple-team-84dbee7.json
anaconda-experiment purple-team --suite exports --scenario export-namespace --format text
```

Na [referência de 84dbee7](../benchmarks/purple-team-84dbee7.json), as três buscas e as prévias omitiram os quatro casos positivos. A correção recuperou os quatro e manteve os quatro negativos de fora. Nos oito prompts, a contagem local por `cl100k_base` passou de 4.752 para 5.134 tokens em cada orçamento padrão.

## Nomes temporários

Um pacote pode publicar uma função e apagar o nome que usou para importá-la. O valor publicado continua disponível. Se um nome temporário foi usado para substituir uma função no módulo, apagar o nome também preserva essa alteração.

```python
from .calc import total as temporary

price = temporary
del temporary
```

A suíte `lifetime` verifica os dois efeitos e também cobre uma importação posterior no chamador. A análise segue a ordem das instruções diretas no nível do módulo. Para uma cópia condicional, o harness pode descartar uma relação incerta. O suporte não abrange todos os efeitos possíveis de código dinâmico.

```sh
anaconda-experiment purple-team --suite lifetime --baseline benchmarks/purple-team-2e0db54.json --breakdown --strict --format text
anaconda-experiment purple-team --suite lifetime --scenario later-client-import
```

A [referência de 2e0db54](../benchmarks/purple-team-2e0db54.json) registra quatro omissões e duas inclusões indevidas nos seis pares. Após a correção as três buscas e as prévias acertaram os seis positivos e os seis negativos nos orçamentos padrão. Com `cl100k_base`, as quatro recuperações acrescentaram 356 tokens e a retirada dos dois falsos positivos economizou 186. Os 12 prompts passaram de 7.500 para 7.670 tokens em cada orçamento.

## Nomes locais que mudam de valor

A suíte `locals` acompanha seis pares dentro de funções. Nos exemplos abaixo, a chamada usa o valor de `fee` no lado direito da atribuição. O resultado só substitui a função depois da chamada.

```python
from . import calc

def checkout():
    fee = calc
    fee = fee.total
    fee = fee()
    return fee
```

| ID | O que muda entre os controles |
| --- | --- |
| `saved-local` | Origem da função guardada antes de apagar o nome temporário |
| `last-local` | Ordem de duas atribuições à mesma variável |
| `rename-local` | Módulo de onde vem a função atribuída ao próprio nome do módulo |
| `result-local` | Função chamada antes de o resultado ocupar sua variável |
| `released-write` | Atributo modificado por uma referência depois descartada |
| `redirected-write` | Módulo que recebeu a escrita depois de uma troca de referência |

```sh
anaconda-experiment purple-team --suite locals --baseline benchmarks/purple-team-6cd5721.json --strict --breakdown --format text
anaconda-experiment purple-team --suite locals --scenario last-local --format text
```

A [referência de 6cd5721](../benchmarks/purple-team-6cd5721.json) registra quatro omissões e duas inclusões indevidas nas três buscas e em cada orçamento padrão. Após a correção, os seis positivos e os seis negativos ficaram corretos. Na contagem com `cl100k_base`, incluir a evidência dos quatro positivos acrescentou 327 tokens. Remover as duas chamadas indevidas economizou 140. Os doze prompts passaram de 7.408 para 7.595 tokens por orçamento.

A análise segue atribuições diretas em ordem. Uma escrita condicional, um alvo de iteração ou outra origem ambígua pode impedir que a análise confirme uma relação. Cada nova atribuição que integra a prova continua sujeita ao limite de 16 linhas.

## Linhas necessárias e dispensáveis

`--suite labels` exercita cinco recibos sintéticos. Cada par troca o import da função por outro de mesmo nome. A prévia precisa mostrar a chamada, a linha de retorno e as linhas específicas de cada caso.

| Cenário | O que verificar no controle positivo |
| --- | --- |
| `unused-labels` | Os quatro textos sem uso ficam fora do prompt |
| `returned-labels` | A chamada e o retorno completo entram antes dos textos opcionais |
| `requested-label` | O título citado pelo nome na pergunta aparece mesmo sem uso no retorno |
| `mixed-labels` | O subtítulo usado permanece e os outros três textos ficam fora |
| `visible-locals` | As duas atribuições continuam visíveis quando a função consulta `locals()` |

```bash
anaconda-experiment purple-team --suite labels --baseline benchmarks/purple-team-498584c.json --strict --format text
anaconda-experiment purple-team --suite labels --scenario mixed-labels --budget-bytes 3050
```

`extra_evidence` lista os cenários que trouxeram alguma linha marcada como dispensável. A coluna `Extra` conta cenários. Ela aparece só nos conjuntos que declaram essas linhas. Ao repetir um cenário, consulte `evidence.excluded_lines` e `extra_lines` na prévia para ver os números exatos. A seleção pode acertar todas as chamadas e mesmo assim falhar em `--strict` por evidência incompleta ou texto dispensável. Quando a chamada está ausente, o relatório registra a omissão sem pontuar suas linhas de apoio.

Na [referência de 498584c](../benchmarks/purple-team-498584c.json), faltaram três chamadas a 2.400 bytes e o título pedido em todos os orçamentos. A 3.050 e 5.400 bytes, dois cenários traziam linhas dispensáveis. A revisão `1ab08fb` corrigiu os três sinais. Em medições locais com `cl100k_base` nos dez prompts, o total passou de 6.165 para 6.451 tokens a 2.400 bytes e de 6.817 para 6.588 em cada um dos dois orçamentos maiores.

## Comentários e linhas em branco

Na [referência de cec3587](../benchmarks/purple-team-cec3587.json), as cinco chamadas corretas foram selecionadas e as cinco incorretas ficaram de fora. Mesmo assim, faltou o retorno em três casos e dois incluíram rótulos dispensáveis. O caso `spaced-label` apresentou os dois problemas.

```sh
anaconda-experiment purple-team --suite spacing --baseline benchmarks/purple-team-cec3587.json --breakdown --strict --format text
anaconda-experiment purple-team --suite spacing --scenario comment-gap --format text
anaconda-experiment purple-team --suite spacing --scenario inline-label --format text
```

Em `comment-gap`, a chamada está na linha 3 e o retorno na 12. A prévia pode aproveitar uma linha livre da janela para incluir o retorno. Se o orçamento só comportar a chamada e os imports que a justificam, o retorno fica de fora. O relatório indica a linha ausente. Em `inline-label`, o comentário na mesma linha da atribuição fica junto do texto.

Após a correção, os dez prompts passaram de 19.941 para 19.692 bytes e de 6.525 para 6.404 tokens com `cl100k_base`, em cada um dos três orçamentos padrão. As três linhas de retorno voltaram e os dois rótulos dispensáveis saíram. Para reproduzir a comparação de bytes em um checkout de `cec3587`, use o arquivo `anaconda_harness/purple_scenarios.py` que introduziu `spacing` e execute o primeiro comando sem `--baseline`, sem o caminho da referência e sem `--strict`.

### Investigar o limite da chamada

```sh
anaconda-experiment purple-team --suite spacing --scenario comment-weight --budget-bytes 2050 --budget-bytes 2400 --format text --strict
```

O código de saída esperado é 3. Com 2.050 bytes, a prévia inclui o import, a assinatura e a chamada. A linha de retorno não cabe e o relatório lista uma evidência incompleta. Com 2.400 bytes, o retorno entra. A referência `b4553a3` omitia o chamador inteiro no primeiro orçamento. A distinção importa ao medir a economia de tokens. Recuperar uma chamada aumenta o custo da prévia menor.

Quando há vários chamadores, a seleção tenta incluir cada chamada com o resultado antes de aproveitar o espaço restante para chamadas sem o retorno. Uma segunda chamada na linha do retorno, um comentário nessa linha ou uma reatribuição impedem esse encurtamento.
