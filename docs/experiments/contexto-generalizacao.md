# Generalização do construtor de contexto em conjuntos cegos novos

Registro de 2026-12-11. A pergunta: as rodadas de contexto deste ramo (5 a 7) melhoram o contexto enviado ao modelo em código que ninguém usou para ajustar o harness, ou só nos conjuntos A e B?

Medidor: `benchmarks/ab_contexto.py <raiz> <saída.json> --budget-bytes 32000`, sem chamadas a provedor e com `/config` desligado (`include_config=False`). Para cada caso, o medidor confere se o contexto montado para a pergunta contém as linhas essenciais e relevantes do gabarito. Uma falha do braço `anaconda` (exceção) conta como seleção vazia. O medidor é idêntico em `07548e4` (base do PR) e em `e78e40a`.

## Conjuntos

| Conjunto | Papel | Casos | Origem |
| --- | --- | ---: | --- |
| A | desenvolvimento (saturado) | 30 | autor cego, 2026-12-09 |
| B | desenvolvimento (queimado: foi validação e depois diagnóstico) | 30 | autor cego, 2026-12-09 |
| C | selado, medido uma vez em `5a3d64b` | 30 | autor cego, 2026-12-10 |
| G | desenvolvimento novo (diagnosticável) | 15 | 3 autores cegos, 2026-12-11 |
| H | selado novo (só agregados) | 25 | os mesmos 3 autores, 2026-12-11 |

G e H vieram de um único lote de 40 casos escritos por três autores que não viram o código do harness. Cada autor escreveu de 12 a 15 casos nas cinco linguagens, com domínios de aplicação próprios, repositórios pequenos (3 a 5 arquivos) e médios (11 a 14 arquivos, com módulos não relacionados) e seis estilos de pergunta:

- função e arquivo;
- só o nome da função;
- stack trace;
- comportamento e log, sem nomes;
- arquivo de configuração citado;
- saída de teste com falha.

O lote foi dividido com semente fixa, em estratos por autor e linguagem. Hashes dos manifestos:

- G: `4c2e46fba430256f1914eb39d24638ba67a2555f9671a01c97d3d970f77e310b`;
- H: `9cae4258446147966bb3f0d07248bc7f5208fa93fdd7ff8d3bdc90bcd0a94bee`.

O H foi aberto quatro vezes, só para agregados:

1. para `e78e40a` e a correção 1;
2. para a base do PR;
3. para uma versão intermediária da correção F2;
4. para a versão final da F2.

As duas medições da F2 deram o mesmo agregado. O próximo ciclo deve usar um conjunto selado novo.

## Resultados (braço `anaconda`, orçamento de 32.000 bytes)

| Conjunto | Revisão | Recall de essenciais | Completos | Falhas | Bytes | Todos os arquivos (recall / bytes) | Só o arquivo-alvo (recall) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A | `5a3d64b` | 1,000 | 30/30 | 0 | 41.176 | 1,0 / 104.525 | — |
| B | `5a3d64b` | 0,939 | 26/30 | 0 | 24.537 | 1,0 / 23.266 | — |
| C | `5a3d64b` | 0,789 | 22/30 | 3 | 92.121 | 1,0 / 122.149 | 0,614 |
| G | `07548e4` (base do PR) | 0,393 | 5/15 | 6 | 28.858 | 1,0 / 101.066 | — |
| G | `e78e40a` | 0,358 | 3/15 | 3 | 19.378 | 1,0 / 101.066 | 0,345 |
| H | `07548e4` (base do PR) | 0,351 | 4/25 | 4 | 114.169 | 1,0 / 254.424 | — |
| H | `e78e40a` | 0,454 | 4/25 | 1 | 83.880 | 1,0 / 254.424 | 0,274 |

`e78e40a` só acrescenta documentação a `5a3d64b`, então as duas revisões montam o mesmo contexto.

## Leitura

- **Queda forte fora dos conjuntos ajustados.** O recall vai de 1,0 no A e 0,94 no B para 0,79 no C e 0,36 a 0,45 em G e H. Nos conjuntos novos, o construtor fica pouco acima de mandar só o arquivo-alvo (0,27 a 0,35). Mandar todos os arquivos acha tudo, mas custa 3 a 5 vezes mais bytes.
- **Efeito do PR em G e H somados** (40 casos):
  - recall de 0,367 para 0,418;
  - bytes −28%;
  - falhas (exceções do braço) de 10 para 4;
  - casos completos de 9 para 7.

  O ganho é real em custo e robustez, mas pequeno em recall. A maior parte do avanço medido em A e B não se transfere.
- **Conclusão.** É o mesmo padrão das lentes: o que se ajusta olhando um conjunto melhora muito nele e pouco no resto. Daqui em diante, cada mudança de contexto precisa ser validada em conjunto cego novo antes do commit.

## Candidato descartado: linha `go X.Y` em todas as rotas

O diagnóstico do B mostrou que a rota de fallback (pergunta sem alvo) não enviava a linha de versão do `go.mod`, que decide a semântica da variável de laço. Com `/config` desligado, ela também não ia nas outras rotas.

A correção mandava só a linha estrita `go X.Y`, em todas as rotas. Resultado:

- B: 26 → 27 completos;
- A: inalterado;
- 438 testes essenciais passando;
- G e H: nenhum ganho, com +140 a +165 bytes.

Pela regra do ciclo (sem ganho fora do conjunto diagnosticado, o candidato sai), a correção foi descartada, assim como o g9 das lentes. O patch ficou guardado fora do repositório para quando houver evidência.

## Decisões de política pendentes (dono do projeto)

O diagnóstico do B achou três perdas que só se resolvem mudando o que sai da máquina:

1. **Arquivo de dados citado só por literal no código**, por exemplo `open("data/users.json")`. Com `/config` desligado ele fica bloqueado. Essa é uma decisão de segurança desta série de PRs: só sai sem `/config` o arquivo que a pergunta cita pelo caminho.
2. **Chaves de `.properties` ligadas só por literal.** O `.properties` não está em `_DATA_LITERAL` nem em `CONFIG_EXTENSIONS`.
3. **Módulos de código com nome parecido com segredo.** `auth/tokens.py` sai do inventário porque o filtro de nomes de segredo casa o radical `tokens`, mesmo quando é o arquivo da pergunta. O conteúdo ainda passaria pela varredura de privacidade.

Nenhuma das três foi alterada. As três mexem no que é enviado ao provedor e precisam da decisão do dono.

## Diagnóstico do G (só leitura, `e78e40a`)

A maior parte da perda vem do roteamento da pergunta, não do orçamento: o maior contexto teve 4,4 KB. Causa principal em cada um dos 12 casos incompletos:

| Causa | Casos |
| --- | ---: |
| Roteamento do alvo (pergunta interpretada errado) | 6 |
| Exceção em vez de recuo | 3 |
| Referência entre arquivos não seguida | 2 |
| Lacuna de resolvedor da linguagem | 1 |
| Orçamento ou ordem | 0 |
| Bloqueio por política | 0 |

Padrões achados, todos gerais:

- **Exceção em vez de recuo** (3 casos):
  - nome ambíguo ou ausente;
  - um `x.strip()` dentro do traceback lido como função citada, o que desliga a inferência por frames;
  - arquivo citado que não existe.
- **Arquivo de dados citado sozinho** (3 casos). Quando a pergunta cita só um arquivo de dados, sai só o arquivo, sem nenhum código.
- **Frame de teste como alvo** (2 casos). Na saída de teste com falha, o frame mais interno é o método de teste, e o código testado não chega.
- **Nome sem crase ao lado do arquivo citado** ("No X do Arquivo.java"). Não é reconhecido.
- **Lacunas de dependência:**
  - Java manda os tipos importados, mas não os do mesmo pacote nem os membros `Tipo.membro`;
  - Go não resolve método chamado por campo de struct;
  - Rust não conta chamada com turbofish (`f::<T>()`);
  - nenhuma rota segue chamadores reversos.

Correções medidas em memória, só no G:

| Correção | Recall | Completos | Falhas | Bytes |
| --- | ---: | ---: | ---: | ---: |
| `e78e40a` | 0,358 | 3/15 | 3 | 19.378 |
| F1 + F2 | 0,725 | 8/15 | 0 | 71.468 |

- **F2, recuo sem exceção:** recupera 2 casos. Risco baixo; não mexe em política.
- **F1, dado citado não vai sozinho:** recupera 4 casos.
  - Custo alto, porque usa o plano do escopo inteiro.
  - Variante mais barata, ainda não sondada: rotear pelas chaves do arquivo de dados que a pergunta cita.

Ressalva: os repositórios do G têm até 16 KB, então o recuo para o escopo inteiro manda o repositório todo. Em repositórios maiores, a recuperação depende da ordem do `plan()`.

## Correção aplicada: recuo sem exceção (F2)

Antes, quando o alvo da pergunta não era encontrado ou era ambíguo, o construtor lançava exceção e nada era enviado. Agora ele recua: tenta só os frames do stack trace, depois a inferência sem alvo e, por fim, o plano do escopo inteiro, exatamente o que uma pergunta sem nomes já recebia.

- Nomes `x()` dentro das linhas de um traceback não contam mais como função citada.
- Um arquivo de dados citado que não existe vira uma nota no contexto em vez de erro.
- Não muda o que pode ser enviado: mesmo escopo, mesma política de `/config` e de privacidade, tudo listado na confirmação.
- Continuam dando erro:
  - um arquivo de código citado que não existe;
  - escopos com arquivos Java, por causa das guardas de método novo.
- O recuo usa o orçamento da pergunta com alvo, que é maior que o da pergunta sem nomes, mas tudo continua dentro do escopo autorizado.

| Conjunto | Antes (`e78e40a`) | Depois (F2) |
| --- | --- | --- |
| G (desenvolvimento) | 0,358 / 3 de 15 / 3 falhas / 19.378 B | 0,508 / 5 de 15 / 0 falhas / 38.806 B |
| H (selado, agregados) | 0,454 / 4 de 25 / 1 falha / 83.880 B | 0,494 / 5 de 25 / 0 falhas / 85.172 B |
| A | 1,000 / 30 de 30 / 0 / 41.176 B | idêntico |
| B | 0,939 / 26 de 30 / 0 / 24.537 B | idêntico |

O ganho se confirma no H selado (+4 pontos de recall, +1 caso completo, sem exceções) por +1,5% de bytes. No G, os bytes dobram porque o recuo para o escopo inteiro manda repositórios pequenos inteiros.

Plano do próximo ciclo, em ordem:

1. F1 na variante por chaves.
2. Frame de teste → código testado.
3. Lacunas de dependência em Java, Go e Rust.
4. Chamadores reversos, só se houver evidência.

Cada passo é validado no H (agregados) antes do commit.

## Reproduzir

```bash
python benchmarks/ab_contexto.py <raiz-do-conjunto> saida.json --budget-bytes 32000
```

Os conjuntos ficam fora do repositório. O H só deve ser aberto para medir uma revisão candidata, sempre com agregados.
