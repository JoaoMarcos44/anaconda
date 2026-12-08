# Dependências de funções Python aninhadas

Na referência, a seleção lia os corpos das funções internas como parte da função que as definiu. Um parâmetro chamado `item` podia ocupar espaço de contexto como dependência do módulo. Um nome global usado na função interna podia desaparecer quando a função externa tinha um vínculo local homônimo.

O seletor consulta a tabela de símbolos da fonte original quando a função contém outra definição de função. O AST conserva as leituras do escopo de origem, inclusive anotações locais e alvos de atribuição aumentada. Classes com resolução ambígua, nomes privados sujeitos a alteração pelo compilador e definições com parâmetros de tipo usam a análise conservadora existente.

## Comparação local

O ensaio usou Python 3.14.1 no Windows. O código de seleção em `0834efbe` e `be28d36` era idêntico. Os rótulos contavam relações entre nome e caso. Cada caso exato precisava ter todas as relações esperadas e nenhuma indevida.

| Conjunto | Casos | Exatos, referência → candidato | Relações indevidas | Relações omitidas |
| --- | ---: | ---: | ---: | ---: |
| Matriz principal | 72 | 37 → 59 | 29 → 17 | 15 → 1 |
| Atribuições aumentadas | 19 | 19 → 19 | 0 → 0 | 0 → 0 |
| Controles históricos adicionais | 24 | 7 → 23 | 7 → 2 | 17 → 0 |
| Casos complementares da rodada | 12 | 3 → 12 | 12 → 0 | 2 → 0 |

Três controles de fallback e erro preservaram o comportamento. A comparação verificou também as linhas e os bytes selecionados. Os 12 casos complementares foram definidos antes da implementação em um workspace compartilhado. Esta avaliação adicional teve critérios separados da implementação e não foi cega.

### Reproduzir a matriz

Na raiz de um checkout com as dependências locais instaladas, execute:

```shell
python -m benchmarks.medir_escopos
```

O JSON de saída contém os totais por grupo, o resultado dos três controles e, para cada identificador, nomes esperados e observados, erro, linhas literais e bytes de fonte. O arquivo `benchmarks/casos_escopos.jsonl` contém os 130 textos e rótulos. Em 71 casos o campo `padded` indica a mesma atribuição final com 8.000 caracteres repetidos usada no ensaio original. O medidor reconstrói a fonte e chama a seleção estática. O orçamento de fonte é de 1.000 bytes por caso.

Para comparar dois commits, prepare uma cópia isolada de cada revisão do produto e use em ambas os mesmos arquivos aprovados `benchmarks/medir_escopos.py` e `benchmarks/casos_escopos.jsonl`. Guarde o JSON de cada execução. Para reproduzir a tabela histórica acima, congele esses dois arquivos de `96d3fcd` e avalie as revisões de produto `be28d36` e `d0ca53b`. A reprodução cobre os nomes, os erros, as linhas e os bytes da matriz. A medição de tempo e o exemplo do planejador foram execuções separadas.

A primeira variante chegou a 56 casos exatos na matriz principal. Foi rejeitada porque perdeu uma leitura correta de `taxa` em compreensão e o tipo `Moeda` em anotações. A segunda recuperou essas leituras. Dos 35 casos originalmente divergentes, 13 ainda divergem. A omissão restante na matriz principal é `taxa` em `antigo_066_classe_global_corpo`. Os demais desvios incluem nomes adicionais em classes, funções genéricas e manipuladores de exceção.

## Efeito no contexto e no custo

Em um exemplo de contabilidade com orçamento de 695 bytes, o planejador anterior enviava só `calculo.py`. A segunda variante manteve a função inteira e incluiu a linha comprometida em Git de `regras.py`. Os bytes de fonte selecionada passaram de 695 para 198 e o prompt serializado de 1.461 para 955.

Em outra prévia, a relação recuperada ampliou o trecho serializado de 290 para 296 bytes. Um limite total de 2.101 bytes passou a impedir a oferta dessa prévia. No arquivo sintético com muitas funções, a mediana da análise local subiu de 11,74 para 16,85 ms em 31 amostras por revisão. A mediana de preparação completa desse caso passou de 756 para 784 ms em cinco amostras. A decisão priorizou preservar a evidência sob o limite autorizado. Estes ensaios offline mediram bytes e tempo local. O consumo de tokens e a detecção de bugs em projetos reais seguem sem medição comparativa.

As regressões permanentes exercitam relações positivas, sombreamento, anotações e seleção entre módulos pelo caminho do planejador. Para repetir os testes essenciais na raiz do repositório, use `python -m pytest -q tests/test_function_lexical_context.py tests/test_hypothesis_selection.py`. Na comparação entre commits use a mesma cópia aprovada dos testes, conforme o protocolo em [experimentos.md](../experimentos.md#comparar-duas-revisões-no-ciclo-rsi).

## Leitura global no corpo de uma classe sem métodos

Em `96d3fcd`, uma função podia definir `taxa` localmente e conter uma classe que declarava `global taxa`. O seletor só consultava a tabela de símbolos ao encontrar outra função. No corpo da classe, perdia tanto a leitura simples quanto a leitura implícita de `taxa += valor`. Na prévia do planejador, a definição de módulo `taxa = 7` ficava fora do contexto mesmo quando cabia no orçamento.

A seleção lexical passou a reconhecer a própria classe como escopo. No ensaio individual em Windows com Python 3.14.1, o caso `antigo_066_classe_global_corpo` recuperou `taxa`. Na matriz principal congelada, os acertos exatos passaram de 59 para 60 de 72, as relações omitidas de uma para zero e as indevidas permaneceram em 17. As outras 129 entradas mantiveram o resultado. Os controles adicionais distinguem leitura, escrita pura, `nonlocal` e o nome local de uma compreensão. A medição cobre seleção estática de contexto em fontes sintéticas.

## Ordem dos nomes no corpo de classe

Na referência `3508bb2`, um parâmetro de método como `valor=taxa` podia levar o seletor a incluir tanto `valor` quanto uma `taxa` já atribuída na classe. O seletor agora acompanha os nomes presentes antes de cada instrução em corpos simples. Depois de um `if`, um nome só é considerado garantido quando está presente nas duas saídas. Uma leitura anterior à atribuição ou posterior à deleção ainda pode precisar da definição do módulo. O corpo do método conserva seu próprio escopo.

Na mesma matriz, seis casos passaram a exatos e oito relações indevidas desapareceram. O grupo principal passou de 60 para 66 exatos em 72, com nove relações indevidas e zero omissões. Nenhum outro caso perdeu uma leitura correta ou ganhou uma relação indevida. No exemplo do planejador, o orçamento antes gasto só com `calculo.py` passou a comportar também a linha de `regras.py` que arredonda o valor.

Uma primeira variante tratou quatro nomes inicializados pelo compilador como dependências do módulo. A inspeção das instruções compiladas em Python 3.14.1 confirmou a atribuição anterior à leitura. A variante aceita preserva o fallback para nomes especiais, classes com bases ou metaclasse e instruções fora do subconjunto reconhecido. Os casos que envolvem exceções e parâmetros de tipo ainda têm divergências.

## Correção do rótulo de arquivo inteiro

O grupo `names` mede nomes externos à função. Em `antigo_057_arquivo_inteiro`, a compreensão lê a variável de módulo `taxa`. A linha da definição pode caber na seleção e a leitura continua sendo externa à função. O rótulo histórico vazio contava essa resposta correta como uma relação indevida.

Pela inspeção das instruções compiladas, a função lê `taxa` com `LOAD_GLOBAL`. No controle com `taxa` como parâmetro, a leitura global desaparece. Na seleção pelo ANACONDA, alternar a inclusão do módulo muda a presença da linha `taxa = 5` e conserva o nome externo. A correção altera apenas o resultado esperado desse caso.

| Produto | Exatos de 72, rótulo antigo → corrigido | Relações indevidas | Relações omitidas |
| --- | ---: | ---: | ---: |
| `96d3fcd` | 59 → 60 | 17 → 16 | 1 → 1 |
| `c3db412` | 66 → 67 | 9 → 8 | 0 → 0 |

Nas duas revisões foram comparados os mesmos 130 identificadores, fontes, nomes observados, erros, linhas e bytes. O novo critério acrescenta um caso exato às duas pontuações. A diferença atribuível às mudanças no seletor permanece em sete casos exatos.

## Funções e classes genéricas

Em `6fe300c`, a presença de parâmetros de tipo desativava a análise lexical de toda a função. O seletor incluía `T` da anotação e até `valor` de um método interno como dependências externas. A correção usa os escopos do compilador para os corpos. No cabeçalho de uma função, padrões de argumentos e decoradores podem ler um homônimo externo. Anotações, limites e padrões de tipo enxergam o parâmetro de tipo da própria definição.

Com os mesmos 130 casos e 1.000 bytes por caso, a matriz principal passou de 67 para 70 exatos em 72. As relações indevidas caíram de oito para três e as omitidas permaneceram em zero. O grupo histórico adicional passou de 23 para 24 exatos. As linhas e os bytes de cada recorte permaneceram iguais na matriz. Repetimos a medição no Windows com CPython 3.12.14 e 3.14.1. Na prévia de integração, o mesmo orçamento do arquivo principal passou a comportar também a regra importada de `regras.py`.

Os controles adicionais conservaram o nome global em um decorador, em um valor padrão que cria uma lambda e em uma função irmã com declaração `global`. Quando o limite de tipo de um método pode depender do namespace da classe, a análise conservadora ainda pode incluir nomes extras. Os resultados cobrem seleção estática de contexto.

## Nomes de tratadores de exceção no corpo de uma classe

Em `b8e0e2b`, os dois casos restantes divergiam porque o seletor abandonava as informações de escopo ao encontrar o bloco `try`. Python apaga o nome de `except E as nome` ao sair do tratador. Se ele for o nome usado em seguida, a leitura pode precisar da definição de módulo. Um tratador que usa outro nome preserva o atributo da classe. O seletor agora acompanha os vínculos garantidos nas saídas normais e nas excepcionais dos blocos que consegue interpretar.

Nos 72 casos principais, os resultados exatos passaram de 70 para 72 e as relações indevidas caíram de três para zero. As 73 relações esperadas foram preservadas. Dos outros 58 casos, 55 medem nomes e três conferem fallback ou erro. Todos corresponderam ao esperado. Os rótulos da matriz são os mesmos de `6fe300c`.

Os controles suplementares incluíram a leitura do alias dentro do tratador, o nome usado em `raise ... from ...`, uma deleção anterior à exceção e o relançamento antes de outro tratador. A análise conservadora para `finally` e `except*` preservou a leitura global e, nas duas sondas, continuou incluindo um parâmetro local indevido. A matriz usa exemplos sintéticos e a seleção de contexto tem limites além dos casos medidos.

## Leituras durante e depois de `finally`

Em `d36c234`, o seletor incluía o parâmetro de um método ao encontrar uma limpeza na classe. Também havia uma omissão. Quando a classe apagava `taxa` no `finally`, o valor padrão de um método seguinte podia ler a variável de módulo, mesmo que a função que continha a classe tivesse outra `taxa`. As instruções compiladas da classe mostram `DELETE_NAME` seguido de `LOAD_NAME`.

O seletor acompanha a limpeza tanto na saída normal quanto durante a propagação de uma exceção. Só uma saída que conclui normalmente pode alcançar a instrução seguinte. As entradas iguais compartilham o resultado. Quando entradas diferentes exigem repetir a análise, um orçamento proporcional às instruções da classe limita as revisitas. Construções sem modelo continuam usando o caminho conservador.

Sete casos adicionais passaram a apresentar o conjunto exato de nomes em CPython 3.12 e 3.14. Dois recuperaram a referência de módulo que estava omitida. Em uma prévia de dois arquivos, a regra de `regras.py` passou a caber com a função no mesmo orçamento de fonte. Os 130 casos publicados preservaram seus nomes, linhas, bytes e erros.
