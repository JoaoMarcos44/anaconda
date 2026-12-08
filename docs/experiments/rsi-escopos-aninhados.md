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

A primeira variante chegou a 56 casos exatos na matriz principal. Foi rejeitada porque perdeu uma leitura correta de `taxa` em compreensão e o tipo `Moeda` em anotações. A segunda recuperou essas leituras. Dos 35 casos originalmente divergentes, 13 ainda divergem. A omissão restante na matriz principal é `taxa` em `antigo_066_classe_global_corpo`. Os demais desvios incluem nomes adicionais em classes, funções genéricas e manipuladores de exceção.

## Efeito no contexto e no custo

Em um exemplo de contabilidade com orçamento de 695 bytes, o planejador anterior enviava só `calculo.py`. A segunda variante manteve a função inteira e incluiu a linha comprometida em Git de `regras.py`. Os bytes de fonte selecionada passaram de 695 para 198 e o prompt serializado de 1.461 para 955.

Em outra prévia, a relação recuperada ampliou o trecho serializado de 290 para 296 bytes. Um limite total de 2.101 bytes passou a impedir a oferta dessa prévia. No arquivo sintético com muitas funções, a mediana da análise local subiu de 11,74 para 16,85 ms em 31 amostras por revisão. A mediana de preparação completa desse caso passou de 756 para 784 ms em cinco amostras. A decisão priorizou preservar a evidência sob o limite autorizado. Estes ensaios offline mediram bytes e tempo local. O consumo de tokens e a detecção de bugs em projetos reais seguem sem medição comparativa.

As regressões permanentes exercitam relações positivas, sombreamento, anotações e seleção entre módulos pelo caminho do planejador. Para repetir os testes essenciais na raiz do repositório, use `python -m pytest -q tests/test_function_lexical_context.py tests/test_hypothesis_selection.py`. Na comparação entre commits use a mesma cópia aprovada dos testes, conforme o protocolo em [experimentos.md](../experimentos.md#comparar-duas-revisões-no-ciclo-rsi).
