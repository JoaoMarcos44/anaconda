# Dependências e comparações explícitas em Python

Uma função pode depender de outra por meio de uma variável local ou de um nome reexportado por um pacote. Ao comparar duas funções, a pergunta também pode exigir duas definições independentes e uma constante comum. Medimos se o contexto enviado pela conversa contém essas linhas e quanto espaço ocupam.

## Resultado local

Usamos a mesma matriz de 19 casos sintéticos, o mesmo avaliador A/B e um orçamento de 32.000 bytes por caso. O teste intercepta a entrega do prompt localmente. Os bytes incluem a estrutura JSON do contexto de código. Recall e precisão são médias por caso.

| Revisão | Completos | Recall essencial | Precisão | Bytes de contexto | Falhas |
| --- | ---: | ---: | ---: | ---: | ---: |
| `9c4716f4` | 11/19 | 0,8165 | 0,7428 | 64.225 | 0 |
| `1124b6f6` | 18/19 | 0,9737 | 0,8970 | 28.498 | 0 |

Sete casos passaram a completos. Todos os que já estavam completos foram preservados. A economia líquida foi de 35.727 bytes. Há casos em que valeu a pena enviar mais contexto.

- Em `helper-0`, a função intermediária atribui o resultado de uma chamada a uma variável e usa essa variável no retorno. A seleção passou de cinco para sete linhas essenciais, de 212 para 275 bytes.
- Em `export-0`, `export-2` e `export-4`, a importação no pacote e a implementação passaram a acompanhar a chamada. Os três casos passaram de duas para quatro linhas essenciais.
- Em cinco grafias de uma comparação entre funções independentes, o trecho passou a conter as cinco linhas necessárias em 216 bytes. Antes, a seleção enviava o arquivo de 12.341 bytes ou só três das cinco linhas em 167 bytes. Perguntas de explicação geral preservaram a seleção original.

Em `export-3`, o parâmetro `price` oculta o nome importado. A seleção omite a importação sem uso nas duas revisões. O gabarito original exige a importação e a função, por isso o caso continua com recall de 0,5. Mantivemos esse rótulo para permitir a comparação histórica.

## Métodos com funções reexportadas

Uma segunda matriz mede oito chamadas dentro de `Cart.checkout`. Ela usa o mesmo orçamento de 32.000 bytes e mantém os 19 casos originais separados.

| Seleção | Completos | Recall essencial | Precisão | Bytes de contexto | Falhas |
| --- | ---: | ---: | ---: | ---: | ---: |
| Base `4fced4f1` | 5/8 | 0,8393 | 1,0000 | 1.313 | 0 |
| Com reexportações em métodos | 8/8 | 1,0000 | 1,0000 | 1.771 | 0 |

Nos três casos com chamada comprovada, o contexto passou de quatro para sete linhas essenciais. Os 458 bytes adicionais cobrem a importação no pacote e a implementação para três formas de uso, com importação direta, apelido relativo ou acesso pelo nome do módulo. Em cada uma, a seleção inclui os dois trechos juntos se houver espaço.

Os cinco controles continuaram trazendo apenas `shop/app.py`. Eles cobrem um parâmetro local, o receptor do método, um atributo de instância, uma variável de compreensão e uma chamada em outro método. Os resultados individuais dos 19 casos originais também permaneceram idênticos.

## Reprodução

Use a mesma cópia de [medir_contexto_python.py](../../benchmarks/medir_contexto_python.py) em `benchmarks/` nas duas revisões isoladas. Confira também a igualdade de [ab_contexto.py](../../benchmarks/ab_contexto.py). Na raiz de cada cópia com as dependências instaladas, rode

```shell
python -B -m benchmarks.medir_contexto_python
```

O JSON traz o orçamento, as métricas, as medições individuais dos quatro braços e os agregados. A estimativa de tokens usa o número de bytes UTF-8 dividido por quatro e arredondado para cima. Antes de comparar, confira se `referencias_sha256` coincide nas duas execuções. O valor observado no Windows com Python 3.14.1 foi `4461de4a0caaccf68a59536e90b848201383b4fcc467b46417e73feb757efd83`.

Para medir os oito casos de métodos, rode `python -B -m benchmarks.medir_contexto_python --methods` nas duas cópias. O SHA-256 das referências dessa matriz foi `5a3434b6efbceb618024f9554c38c564138c0293862ca77c201e7518f41cc0d2`.

Use `--orcamento-bytes N` ou `--budget-bytes N` para reproduzir um limite específico de `rsi base`. Por exemplo, `python -B -m benchmarks.medir_contexto_python --returns --orcamento-bytes 5400` limita cada prompt da matriz de retornos a 5.400 bytes UTF-8. O padrão das quatro matrizes é 32.000 bytes. O limite faz parte do hash das referências, por isso use o mesmo valor ao comparar duas revisões. Para exportar os casos, passe `--export` sozinho ou com o seletor de matriz. O orçamento só se aplica à medição.

## Retornos Python

A opção `--returns` seleciona 12 casos independentes. Seis cobrem uma chamada que passa por duas importações explícitas. Os outros seis cobrem uma função intermediária que retorna um literal quando o parâmetro é `None` e encaminha o valor para outra função nos demais casos. Cada grupo tem três exemplos positivos e três controles. As funções e os arquivos dos controles incluem alternativas que não devem ser selecionadas.

Na comparação local entre `52e969ad` e `c741484d`, com o mesmo script, orçamento de 32.000 bytes e contador de bytes UTF-8 dividido por quatro, os resultados foram

| Revisão | Casos completos | Recall essencial médio | Precisão média | Bytes totais | Falhas |
| --- | ---: | ---: | ---: | ---: | ---: |
| `52e969ad` | 6/12 | 80,12% | 94,17% | 2.664 | 0 |
| `c741484d` | 12/12 | 100% | 95,56% | 3.064 | 0 |

Os seis controles mantiveram exatamente os mesmos trechos. Os três braços de referência também permaneceram iguais, com `referencias_sha256` igual a `edc336e026cb6b2a62b36200f6651884717774227606dc7e385ef995dc0dba92`. As duas matrizes anteriores preservaram as linhas selecionadas e as métricas em todos os 27 casos.

## Retornos com `await`

A opção `--awaited` seleciona seis chamadas assíncronas através de duas importações e seis controles com parâmetros, funções locais e atributos homônimos. Os testes executam os 12 programas sintéticos e conferem o valor retornado e as linhas do gabarito. A medição usa a seleção real do chat sem enviar o prompt a um provedor.

```shell
python -B -m benchmarks.medir_contexto_python --awaited --orcamento-bytes 5400
python -B -m benchmarks.medir_contexto_python --awaited --orcamento-bytes 32000
```

No Windows com Python 3.14.1, usamos o script de `25c33818` nas duas revisões. O orçamento limita cada prompt e os bytes de contexto na tabela somam os 12 casos.

| Revisão | Orçamento | Casos completos | Recall essencial médio | Precisão média | Bytes de contexto | Falhas |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `ab82b8fc` | 5.400 | 3/12 | 75,39% | 96,84% | 3.265 | 0 |
| `25c33818` | 5.400 | 6/12 | 85,76% | 97,88% | 3.551 | 0 |
| `ab82b8fc` | 32.000 | 4/12 | 79,56% | 96,84% | 3.280 | 0 |
| `25c33818` | 32.000 | 7/12 | 89,93% | 97,88% | 3.566 | 0 |

Em ambos os limites, três casos ganharam todas as linhas essenciais. Os outros nove e os 39 casos das três matrizes anteriores mantiveram as mesmas seleções e métricas individuais. Nenhum caso perdeu recall ou precisão. Os hashes de referência da matriz com `await` coincidiram entre revisões para cada orçamento.

| Limite por prompt | `referencias_sha256` |
| ---: | --- |
| 5.400 | `8f63520ef095608414a0448f4f3b49ceac93c8a337ec7404f235120db5a89620` |
| 32.000 | `574f2e48efdfbd9d39348ae58bd1f393ef7e126ff37a739c118bb6cd3120c366` |

### Importação da função intermediária

Quando a função intermediária chama um auxiliar local ou o recebe como valor padrão, duas definições podem aparecer no mesmo recorte. Preservar a importação em `shop/app.py` identifica qual delas o chamador usa. Os casos `await-no-middle-param` e `await-no-middle-local` recuperaram essa linha com um custo de 25 bytes cada.

No Windows com Python 3.14.1, repetimos a comparação com o avaliador de `6d2e0de2`. A tabela mostra os resultados por orçamento. Os hashes das referências coincidiram com os da tabela anterior.

| Revisão | Orçamento | Casos completos | Recall essencial médio | Precisão média | Bytes de contexto | Falhas |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `6d2e0de2` | 5.400 | 10/12 | 97,62% | 99,24% | 3.778 | 0 |
| `543135e5` | 5.400 | 12/12 | 100% | 99,24% | 3.828 | 0 |
| `6d2e0de2` | 32.000 | 10/12 | 97,62% | 99,24% | 3.778 | 0 |
| `543135e5` | 32.000 | 12/12 | 100% | 99,24% | 3.828 | 0 |

Dos 51 casos por orçamento, 49 mantiveram exatamente as mesmas linhas, texto de contexto e métricas. O gabarito histórico de `export-3` continua intacto. Nenhum dos 102 resultados perdeu precisão ou recall e todos os pedidos respeitaram o limite de bytes.

As quatro matrizes são de desenvolvimento. Algumas perguntas repetem as mesmas linhas em grafias diferentes. A medição avalia recuperação de código em exemplos conhecidos. A qualidade de respostas de modelos, o consumo faturado e a generalização para repositórios inéditos continuam sem medição neste ensaio.

## Usar os mesmos casos no RSI

No checkout do projeto, escolha uma pasta nova fora do repositório para cada matriz. A opção `--export` grava as fontes e os dois arquivos JSONL. Ela preserva a ordem dos casos e o gabarito histórico, incluindo a importação em `export-3`. A exportação termina sem medir ou selar o conjunto.

```shell
python -B -m benchmarks.medir_contexto_python --export ../dev-original
python -B -m benchmarks.medir_contexto_python --methods --export ../dev-metodos
python -B -m benchmarks.medir_contexto_python --returns --export ../dev-retornos
python -B -m benchmarks.medir_contexto_python --awaited --export ../dev-async
anaconda rsi validar-casos --repo . --dev-set ../dev-metodos
anaconda rsi selar --repo . --dev-set ../dev-metodos
anaconda rsi base --repo . --dev-set ../dev-metodos --mostrar-casos 5 --format json
```

Para medir outra matriz, troque `../dev-metodos` por `../dev-original`, `../dev-retornos` ou `../dev-async` nos três últimos comandos. A matriz original tem 19 casos com 33 arquivos e 78 linhas essenciais. A de métodos tem 8 casos com 24 arquivos e 36 linhas essenciais. A de retornos tem 12 casos com 24 arquivos e 68 linhas essenciais. A de chamadas assíncronas tem 12 casos com 37 arquivos e 88 linhas essenciais. Use o mesmo conjunto selado ao comparar revisões.

O comando `base` mede o commit confirmado. O avaliador padrão pode usar o vocabulário local de `tiktoken` quando disponível, enquanto o script acima sempre estima tokens pelos bytes. Essa diferença pode mudar o hash das referências mesmo com os mesmos trechos de código. Compare hashes entre medições que usaram o mesmo contador de tokens.
