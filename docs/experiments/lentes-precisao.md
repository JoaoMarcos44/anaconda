# Precisão das lentes: ciclos RSI 6 a 8 da branch `rsi/claude`

Registro dos ciclos de melhoria da seleção automática de lentes (`lenses.selecionar` em `anaconda_harness/lenses.py`, usada por `--lentes-auto`) feitos entre 2026-12-10 e 2026-12-11. A linha de base é `b9fa7ef` (ciclo 6). O primeiro checkpoint do ciclo 8 é `b9de97b` (integração int4a), e a revisão final, medida no conjunto selado, é `5a3d64b`. Nada aqui foi integrado à `main`.

## Objetivo e meta

As lentes são cinco famílias de falha: `injecao`, `caminho`, `desserializacao`, `ssrf_xxe_redirect` e `segredos`. Para cada repositório, a seleção escolhe quais lentes entram no prompt da investigação (`cli.py:145-158`). `_lens_selection` roda `lenses.selecionar` sobre o inventário já autorizado e lido do HEAD, e `_prompt_focus` monta o foco com `lenses.foco`. Sem nenhuma lente e com ao menos um arquivo de linguagem suportada, vai no prompt o índice compacto com todas as lentes. Cada lente a mais custa bytes de prompt e desvia a investigação; cada lente que falta deixa uma família sem checklist.

Meta fixada com o usuário: precisão de lentes ≥ 0,9 (no mínimo ≥ 0,8) sem perder recall, medida em conjunto que os implementadores não viram. Desde 2026-12-11 10:30 a meta vale para a saída da etapa 2, não para a seleção estática (ver Desenho em duas etapas).

## Conjuntos e papéis

Todos os conjuntos usam o mesmo formato (`casos.jsonl` + `gabarito.jsonl` + `MANIFESTO`) e as cinco linguagens do motor (Python, Java, Rust, Go e TypeScript). Um caso positivo tem uma família esperada; um negativo é uma isca, código seguro com cara de uma família. Os casos foram escritos por agentes autores que não implementam lentes.

| Conjunto | Papel | Casos | Composição |
| --- | --- | ---: | --- |
| A | desenvolvimento | 75 | 50 positivos, 25 iscas |
| B | desenvolvimento | 60 | 40 positivos, 20 iscas |
| D | desenvolvimento desde o ciclo 7b (cego até a medição de `b9fa7ef`) | 60 | 40 positivos, 20 iscas; 25 difíceis; 12 por linguagem; 2 autores |
| F | treino | 200 | 100 pares SEGURO/QUEBRADO: 5 famílias × 5 linguagens × 4 idiomas de proteção; 84 difíceis |
| E | cego, só agregados | 90 | 60 positivos, 30 iscas; 37 difíceis; 18 por linguagem; 3 autores, cada um em um domínio de aplicação |
| C | selado, uma medição final | 60 | 40 positivos (8 por família), 20 iscas; 24 difíceis |

- **A, B e D** podem ser diagnosticados caso a caso. O D foi escrito depois do ciclo 6 justamente para estimar a generalização. Medido uma vez em `b9fa7ef`, deu precisão 0,604 contra 0,830 no A e 0,900 no B, o que mostrou que A e B estavam sobreajustados. Depois dessa medida o D passou a ser diagnosticado e virou desenvolvimento.
- **F** pode ser mostrado aos implementadores. Cada crédito de idioma seguro tem de limpar o SEGURO sem limpar o QUEBRADO do mesmo par.
- **E** é a estimativa sem viés do período. O orquestrador só olha agregados, sem listar casos e sem diagnóstico, e nada dele chega aos implementadores. Manifesto `349831eab9112be5…`.
- **C** ficou selado de 2026-12-10 até a medição única de 2026-12-11 às 13:53, feita em `5a3d64b` depois de conferido o hash do manifesto. Não houve diagnóstico caso a caso.

Por padrão, o medidor do verificador recusa qualquer caminho com `-C-` ou `-E-` (`ab_verificador.recusar_cego`). Com `--permitir-cego`, ele grava só agregados, não aceita cache e suprime grupos pequenos e o complemento deles.

## Métricas

Definidas em `benchmarks/ab_lentes.py`, que replica o caminho de `--lentes-auto` (`cli.py:147`, `:152`, `:156`) sem provedor, rede ou modelo:

- **precisão** = acertos nos positivos / total de lentes selecionadas em todos os casos. Lentes em iscas e lentes extras em positivos contam contra;
- **recall** = positivos cuja lente esperada foi selecionada / positivos;
- **FA** (`falso_alarme_qualquer`) = iscas com ao menos uma lente selecionada;
- **X** (`extras_total`) = lentes diferentes da esperada nos positivos;
- **certa** (`investigacao_certa`) = positivos com acerto e zero extras + iscas sem lente;
- **esgotado** = casos em que o orçamento de trabalho do motor acabou. Nesse caso a seleção falha aberta (todas as lentes) e o valor só é relatado.

A precisão depende do número de lentes, não do número de casos. Por isso uma isca que dispara duas lentes pesa o dobro.

## Resultados por ciclo

Etapa 1 (seleção estática). Cada célula traz precisão / recall / FA. FA conta iscas: 30 no E, 20 no D, 25 no A e 20 no B.

| Revisão | E (cego) | D | A | B |
| --- | --- | --- | --- | --- |
| `b9fa7ef` (ciclo 6, linha de base) | 0,643 / 0,750 / 19 | 0,604 / 0,725 / 15 (ainda cego) | 0,830 / 0,880 / 2 | 0,900 / 0,900 / 2 |
| int3 (ciclo 8, sem commit) | 0,667 / 0,833 / 20 | 0,796 / 0,975 / 7 | 0,830 / 0,880 / 2 | 0,925 / 0,925 / 2 |
| `b9de97b` (int4a, checkpoint) | 0,667 / 0,833 / 20 | 0,830 / 0,975 / 5 | 0,830 / 0,880 / 2 | 0,925 / 0,925 / 2 |
| `5a3d64b` (final; seleções iguais às de `8dcd166`) | 0,685 / 0,833 / 18 | 0,951 / 0,975 / 1 | 0,830 / 0,880 / 2 | 0,949 / 0,925 / 1 |

Os valores de A, B e D em `b9fa7ef` foram remedidos para este registro (`benchmarks/ab_lentes.py` em worktree destacada) e coincidem com os do diário de controle. Investigações certas no E: 53/90 em `b9fa7ef`, 57/90 em `b9de97b` e 59/90 em `5a3d64b`. No D: 31/60 em `b9fa7ef` e 52/60 em `b9de97b`. Nenhum caso esgotou o orçamento em `b9de97b`. No treino F, a revisão final dá 0,848 / 0,89 / 12 (de 100 SEGUROS), contra 0,529 / 0,65 / 49 em `b9fa7ef`.

A rodada 5 (`5a3d64b`) corrige falsos negativos apontados pelos céticos e não mudou nenhuma seleção em nenhum conjunto. Por isso a linha final vale também para `8dcd166`.

No E, a precisão passou por 0,652 (ciclo 7), 0,657 (int1), 0,667 (int3 e int4a) e 0,685 (final). A varredura de idiomas de caminho (x2), medida isoladamente, não mudou o E (0,652 → 0,652 na base em que foi medida).

**Alarmes falsos do E em int3, por família da isca:** caminho 6/6, injecao 5/6, segredos 4/6, ssrf 4/6, desserializacao 1/6. Das 21 seleções erradas nas iscas, 17 são a lente da própria família da isca. O motor vê o sink certo e não reconhece a proteção. Os 10 positivos perdidos se dividem em injecao 4, desserializacao 3, ssrf 2, segredos 1 e caminho 0.

**Custo.**
- As rodadas de contexto do período reduziram os bytes de contexto em 2,3% a 2,7% por rodada.
- O orçamento de trabalho do motor é `ORCAMENTO_TRABALHO = 1_000_000` unidades. No teste de repositório misto, o consumo caiu de cerca de 943,6 mil (94%) para 763.131 unidades (76%) na rodada 4 (`8dcd166`), sem nenhuma seleção alterada. A meta era ≤ 800 mil.

## Pacotes do ciclo 8

Cada pacote foi implementado em worktree própria, medido em A, B, D e F (E só em agregado) e revisado por céticos (L1: Python/TypeScript/Go; L2: Java/Rust/cruzado) antes de entrar na integração. A regra comum é não aceitar raciocínio de mundo fechado sobre os chamadores: um parâmetro de função nunca vira valor confiável só porque os chamadores visíveis passam constantes.

| Pacote | O que muda | Commit |
| --- | --- | --- |
| Recall 7b (R1–R8) | Sinks que faltavam: segredos em log de cabeçalhos e corpo, chave em query, configuração serializada, NoSQL, SSTI, `format!` em SQL no Rust, redirect por parâmetro no Go, cookie sem assinatura. Pré-filtro de literais unificado. Medido sobre `b9fa7ef`, o recall do D foi de 0,725 para 0,950 com A e B idênticos. Custo final 1,12× o da base num teste de escala. | `b9de97b` |
| Caminho: campo de configuração (k8), G-A, G-C | Um campo escrito só no construtor, sem fonte de request e com construções visíveis sem dado de request, vale como base de configuração. Um predicado único decide isso (`_c8_campo_info`). G-A credita o retorno de helper que valida o caminho, desde que o helper não tenha retorno de falha. G-C credita APIs de arquivo seguras do framework. | `b9de97b` |
| Segredos S1–S8 e regra 5xx do Go | Classes de exposição de segredo com as correções do cético (senha literal, payload JWT, bindings de request no Go, tipo do `err`, nomes ligados a erro, fallbacks numéricos). Regra para `err.Error()` em resposta 5xx no Go. | `b9de97b` |
| ssrf G3 (s9) | Idiomas de ssrf com cobrança por caractere e pré-checagem por classe. Aperto de créditos antigos: allow-list de host não vale com redirecionamento seguido; netloc exato é creditado; só hostname e tautologia ficam como xfail documentado. F: 0,621 → 0,664. | `8dcd166` |
| Varredura de caminho (x2) | 71 sondas de formas seguras públicas, a maioria já correta. Novos créditos: callback curto em TS, clean-to-root, `os.DirFS`, basename com sufixo ou exclusão de `..`, rota `<file..>` do Rocket. D: FA 9 → 8. E: sem mudança. | `8dcd166` |
| Pacote principal | G-B (valor de mapa literal após teste de pertinência), G-D (id do principal autenticado), G-E (configuração de framework e campos vindos de ambiente), argumentos inteiros e helpers só quando confiáveis, guarda de host, inteiro tipado, P6b. Medido sobre a própria base: E FA 19 → 18 e precisão 0,652 → 0,662; D 0,659 → 0,763; nenhum positivo perdeu a lente. | `8dcd166` |
| Corte do orçamento de trabalho | Consumo no repositório misto de cerca de 943,6 mil para 763.131 unidades, sem mudança de seleção. | `8dcd166` |
| Rodada 5: falsos negativos dos céticos | Dois céticos acharam furos de recall nos créditos. Foram fechados 3 em `_contido`, no FA1 e nos campos de configuração, e 6 em `_sem_config`, `_principal_confiavel`, `_sem_id_de_entidade` (só `id`/`pk`), `_inteiro_tipado` (`var`) e no basename em sinks destrutivos. Nenhuma seleção mudou em nenhum conjunto. | `5a3d64b` |

Resultado da integração da parte 2 (`8dcd166`, s9 + x2 + pacote principal + corte do orçamento):
- E: 0,667 → 0,685 e FA 20 → 18;
- D: 0,830 → 0,951 e FA 5 → 1;
- B: 0,925 → 0,949 e FA 2 → 1;
- A sem mudança;
- recall igual em todos os conjuntos.

## Candidatos rejeitados

- **N1, estreitamento de valor** (conversões para int, uuid, enum, regex ancorado). Não mudou nada em A, B, D e F, e ficou 3× mais lento num teste de escala. Foi descartado neste ciclo; as formas restantes ficam para um próximo ciclo.
- **N2, crédito para WHERE dinâmico montado com fragmentos literais.** Zero mudança em E, D, A e B, e as formas vizinhas (IN, APIs, comandos) já passavam na base. Foi descartado pelo mesmo critério do N1: sem ganho medido, não entra.
- **g9, idiomas seguros de segredos** (mongoose `select:false`, Prisma `select`, pydantic `exclude`, fatia curta ou sha256 do token no log, pino `redact`). O cético achou 8 falsos negativos realistas. Não houve mudança em E, F, A e D, e a única virada veio de um idioma encontrado no próprio B.
- **Créditos derrubados pelos céticos** (cerca de 10 no período, antes da rodada 5). Exemplos:
  - parâmetro de função tratado como base confiável de caminho (`_c8_juntar`, mundo fechado);
  - helper com retorno de falha creditado como validador (`_c8_ajudante`);
  - anotação Java `@JsonIgnore` lida numa janela de 3 linhas e herdada pelo campo seguinte;
  - `#[serde(skip)]` vazando para o próximo campo no Rust;
  - `err` do Go resolvido para o tipo do primeiro retorno;
  - qualquer `:=` tratado como valor fora do request.

## A RSI está melhorando?

Veredito honesto: melhora real em recall cego, em segurança e em custo. A precisão cega quase não mudou. A precisão nos conjuntos diagnosticados subiu muito mais que no conjunto cego, e isso é sobreajuste ao desenvolvimento.

| Conjunto | Papel | Precisão `b9fa7ef` → `5a3d64b` | Δ precisão | Recall `b9fa7ef` → `5a3d64b` | Δ recall |
| --- | --- | --- | ---: | --- | ---: |
| D | desenvolvimento (diagnosticado neste período) | 0,604 → 0,951 | +34,7 pts | 0,725 → 0,975 | +25,0 pts |
| F | treino | 0,529 → 0,848 | +31,9 pts | 0,650 → 0,890 | +24,0 pts |
| A | desenvolvimento | 0,830 → 0,830 | 0 | 0,880 → 0,880 | 0 |
| B | desenvolvimento | 0,900 → 0,949 | +4,9 pts | 0,900 → 0,925 | +2,5 pts |
| E | cego | 0,643 → 0,685 | +4,2 pts | 0,750 → 0,833 | +8,3 pts |
| C | selado (só a revisão final) | — → 0,864 | — | — → 0,950 | — |

- **Precisão.** Onde houve diagnóstico (D e F), a precisão subiu de 32 a 35 pontos. No E, em dois ciclos, subiu 4,2 pontos. A e B já estavam perto do próprio teto em `b9fa7ef`. Os créditos de idioma seguro acertam as formas que os implementadores viram e alcançam pouco as iscas do E, escritas por outros autores. A x2 é o caso extremo: 71 sondas, FA menor no D e nenhuma mudança no E.
- **Recall.** No E subiu 8,3 pontos (50 de 60 positivos contra 45), ou seja, os sinks novos do recall 7b generalizam em parte.
- **Regressões.** Entre `b9fa7ef` e `5a3d64b`, nenhuma métrica agregada piorou em A, B, D, E ou F, e nenhum caso esgotou o orçamento em `b9de97b`. No percurso houve uma piora intermediária: as iscas do E com alarme subiram de 19 para 20 com o recall 7b e voltaram a 18 na integração da parte 2.
- **Revisões céticas.** Os céticos barraram cerca de 10 créditos indevidos que teriam entrado só com as medidas de desenvolvimento. Na rodada 5, os céticos acharam mais 9 furos de recall, que foram fechados sem mudar nenhuma seleção.
- **Conjunto C.** Na revisão final, a etapa 1 dá 0,864 no C contra 0,685 no E. O C se mostrou mais fácil que o E. Como medida de generalização da etapa 1, o E é o número mais conservador.

Consequência: com a seleção estática, mais créditos de idioma compram precisão de desenvolvimento, não precisão cega. Em 2026-12-11 o usuário aprovou mudar a arquitetura para duas etapas.

## Desenho em duas etapas

1. **Etapa 1, estática** (`lenses.selecionar`, sem mudança de contrato). Fica orientada a recall: um sink plausível seleciona a lente. Créditos de idioma seguro só entram quando são sólidos, porque um crédito indevido derruba recall que a etapa 2 não consegue recuperar.
2. **Etapa 2, verificador barato por lente** (`anaconda_harness/verificador_lentes.py`). Para cada lente selecionada, envia a um modelo barato um trecho pequeno do código e pede um veredito. A lente só é descartada com um veredito "seguro" validado. Em qualquer outra situação ela fica (falha aberta).

A meta de precisão (≥ 0,9, ou no mínimo ≥ 0,8) é medida depois da etapa 2. O recall da etapa 2 nunca supera o da etapa 1, então a etapa 1 continua sendo medida e protegida por recall.

## O verificador

Commit `63df513`: `anaconda_harness/verificador_lentes.py`, `anaconda_harness/verificador_guardas.py`, o medidor `benchmarks/ab_verificador.py` e `tests/test_verificador_lentes.py`. Ainda não há medição com modelo real; todos os números abaixo vêm de provedores offline.

**Trecho por lente** (`montar_trecho`, até 7.000 bytes), em ordem de prioridade:
1. cada linha de sink ou wrapper sinalizada pela etapa 1, com 2 linhas de vizinhança;
2. a função que envolve o sink, pelo índice de funções do próprio motor. Sem função, entra uma janela de ±8 linhas; uma função longa demais vira janela de ±12 e depois de ±5 linhas;
3. os imports do arquivo;
4. até 4 helpers do projeto chamados na linha do sink, com até 40 linhas cada.

Cada linha leva o número original. O trecho vai sem comentários e sem docstrings, mantendo a numeração. O prompt tem até 12.000 bytes e a resposta até 8.192.

**Regras de falha aberta.** A lente é mantida quando acontece qualquer uma destas situações:
- veredito "vulneravel" ou "incerto";
- JSON inválido;
- linha citada inexistente, fora do trecho, só de sink, de comentário ou de literal;
- exceção ou timeout;
- orçamento de chamadas esgotado;
- trecho bloqueado pela privacidade, pela suspeita de injeção ou por falha na classificação de comentários;
- sinal sem linha de sink.

**Quando um "seguro" descarta.** Há dois modos:
- **padrão:** o veredito tem de citar ao menos uma linha visível, fora do foco, que seja código, com identificador ou palavra-chave fora de literais;
- **estrito** (`--exigir-guarda`): além disso, o código citado tem de casar um padrão de guarda da família.

Linhas de configuração nunca são citáveis. Cada descarte fica registrado em `resumo()["descartes"]`.

**Privacidade.** A regra é a mesma do envio em `cli.py`: se qualquer arquivo que contribui linhas ao trecho tem qualquer flag de `privacy.privacy_flags` (por linha, de arquivo ou configuração inválida), nada é enviado e a lente fica. O prompt final passa de novo pelo filtro. Não há redação parcial, porque um segredo de várias linhas vazaria por uma linha não sinalizada.

**Trava de chamada real.** Sem `ANACONDA_VERIFICADOR_REAL=1`, o provedor real levanta `ChamadaRealBloqueada`. No modo real, `--max-chamadas` é obrigatório. O modelo padrão para `claude-code` é `claude-haiku-5-5`.

**Resultados offline nos conjuntos de desenvolvimento:**

| Modo | A: P / R | B: P / R | D: P / R |
| --- | --- | --- | --- |
| `sempre` (mantém tudo) | igual ao `ab_lentes` | igual ao `ab_lentes` | igual ao `ab_lentes` |
| oráculo (gabarito; limite superior), depois das primeiras correções de segurança | 0,9778 / 0,88 | 1,0 / 0,925 | 1,0 / 0,975 |

- **Oráculo ruidoso** (cada veredito invertido com a probabilidade dada; curva medida antes das correções de segurança): com 20% de erro, a precisão fica ≥ 0,92, mas o recall cai de 0,15 a 0,18. O custo de um verificador que erra está no recall, não na precisão.
- **Custo simulado** (`--simular`, só tamanhos):
  - 0,67 a 0,82 chamadas por caso;
  - 326 a 576 tokens de entrada por caso;
  - prompt médio de 2,0 a 2,9 KB.
- **Lentes bloqueadas pela privacidade:** 3 no A, 2 no B e 2 no D, a maioria de `segredos`.

**Oráculo no E** (cego, só agregados, `--permitir-cego`; o motor do int4 seleciona o mesmo que o da rodada 5):

| Modo | Precisão | Recall | Certa |
| --- | ---: | ---: | ---: |
| sem etapa 2 | 0,685 | 0,833 | 59/90 |
| oráculo, padrão | 0,980 | 0,833 | 79/90 |
| oráculo, estrito | 0,820 | 0,833 | — |

O oráculo no E fez 69 chamadas, com cerca de 53 mil tokens de entrada. Esses números são o teto da etapa 2 com o trecho atual, não o desempenho de um modelo.

**Revisão de segurança do verificador** (quatro rodadas):

| Achado | Gravidade | Situação |
| --- | --- | --- |
| H1: a redação linha a linha vazava segredo de várias linhas (corpo de chave privada, configuração inválida ignorada) | alta | corrigido: qualquer flag em arquivo que contribui linhas bloqueia o envio e mantém a lente |
| M1: adulteração do cache | média | corrigido: entradas assinadas com HMAC-SHA256, com chave por usuário fora de repositórios; só respostas aceitas e nunca truncadas são gravadas; cache ou chave dentro da raiz analisada são recusados |
| M2: injeção de prompt | média | corrigido, com risco residual aceito (abaixo) |
| L1–L5: chave JSON duplicada, trava `-C-`/`-E-` também em `medir`, `--max-chamadas` obrigatório no modo real, caracteres de controle e bidi, higiene da escrita do cache | baixa | corrigidos; os caracteres Cf/bidi passaram a ser recusados pelo tripwire do M2 |
| Trava `ANACONDA_VERIFICADOR_REAL=1` | — | sólida: nenhum caminho chama o provedor sem a variável |

Correções do M2:
- comentários e docstrings são retirados por um classificador do arquivo inteiro, que cobre comentários aninhados do Rust, regex e templates do JS e JSX;
- uma conferência independente falha fechada se ainda sobrar marca de comentário fora de literal;
- a linha citada tem de ser código com identificador;
- um tripwire com normalização NFKC recusa o envio quando o código parece texto dirigido a um modelo ou contém caracteres Cf ou bidi.

**Risco residual aceito e documentado:** no modo padrão, uma linha de código chamariz e um modelo persuadido ainda podem derrubar uma lente. O modo estrito existe para esse caso e custa precisão (0,820 contra 0,980 no oráculo do E).

Os segredos sentinela dos testes passaram a ser montados em tempo de execução, porque a proteção de push do GitHub bloqueou os valores literais.

## Medição final no conjunto C

Protocolo: conferir `sha256(MANIFESTO)` antes de abrir e medir uma única vez a revisão congelada. A etapa 1 foi medida com `ab_lentes.py`, a etapa 2 com o oráculo de `ab_verificador.py` (só agregados) e o contexto com `ab_contexto.py --budget-bytes 32000`. Não houve diagnóstico caso a caso.

- Data e hora: 2026-12-11, 13:53
- Revisão medida: `5a3d64b`
- Hashes dos manifestos conferidos:
  - lentes: `e25799e21e7295fcb610e87d89c68173fdbacf88d86295c02f5bf9cd00185e4b`;
  - contexto: `e33c841669514051a1dc08e4c1157f801ed08e09b795a8c4a17fe255b8b723ea`.
- Provedor e modelo da etapa 2: nenhum. A etapa 2 foi medida só com o oráculo, que é um teto. A medição com modelo real (Claude Haiku 5.5 ou Codex) depende de aprovação do usuário.

**Lentes** (60 casos: 40 positivos, 20 iscas):

| Etapa | Precisão | Recall | FA (de 20) | Extras | Certa (de 60) | Esgotado |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Etapa 1 (estática) | 0,8636 | 0,95 | 5 | 1 | 53 | 0 |
| Etapa 2, oráculo, modo padrão (teto) | 1,0 | 0,95 | 0 | 0 | 58 | — |
| Etapa 2, oráculo, modo estrito (teto) | 0,9048 | 0,95 | 3 | 1 | 55 | — |

Custo da etapa 2 no C (oráculo): 41 chamadas e cerca de 23.791 tokens de entrada (cerca de 400 por caso). Tokens de saída não se aplicam, porque o oráculo não gera texto de modelo. Três lentes foram mantidas pela privacidade.

**Contexto** (`ab_contexto.py --budget-bytes 32000`, 30 casos):

| Braço | Recall de essenciais | Completos | Bytes | Falhas |
| --- | ---: | ---: | ---: | ---: |
| anaconda | 0,789 | 22/30 | 92.121 (≈ 23,0 mil tokens) | 3 |
| todos os arquivos | 1,0 | 30/30 | 122.149 | — |
| arquivo-alvo | 0,614 | 12/30 | — | — |
| janela de grep | 0,600 | 11/30 | — | — |

O braço anaconda envia 25% menos bytes que todos os arquivos, mas fica incompleto em 8 dos 30 casos.

**Conclusão sobre a meta (≥ 0,9; no mínimo ≥ 0,8):**
- No C, a etapa 1 sozinha já passa de 0,8 (0,864). No E cego ela não passa (0,685). O C se mostrou mais fácil que o E, então o 0,864 não deve ser lido como a precisão esperada em código novo.
- A meta de ≥ 0,9 depende da etapa 2. O teto do oráculo é 0,98 no E e 1,0 no C, com o recall intacto, mas nenhum modelo real foi medido. Pela curva do oráculo ruidoso, um modelo com 20% de erro manteria a precisão perto de 0,92 e perderia de 15 a 18 pontos de recall.
- Os ganhos em desenvolvimento (D +35 pontos desde `b9fa7ef`) são, na maior parte, sobreajuste. No E cego o ganho foi de 4,2 pontos de precisão e 8,3 de recall.

## Reproduzir

Etapa 1, em qualquer revisão (o medidor não chama provedor):

```shell
PYTHONPATH=<worktree> PYTHONDONTWRITEBYTECODE=1 python -B benchmarks/ab_lentes.py <raiz-do-conjunto> <saida.json>
```

Para comparar revisões, crie uma worktree destacada por revisão (`git worktree add --detach <dir> <sha>`), aponte `PYTHONPATH` para ela e remova-a ao final com `git worktree remove`.

Etapa 2 offline (a partir de `63df513`):

```shell
python -B benchmarks/ab_verificador.py <raiz> <saida.json> --provedor sempre
python -B benchmarks/ab_verificador.py <raiz> <saida.json> --provedor oraculo
python -B benchmarks/ab_verificador.py <raiz> <saida.json> --provedor oraculo --exigir-guarda
python -B benchmarks/ab_verificador.py <raiz> <saida.json> --provedor oraculo-ruidoso --taxa-erro 0.2 --semente 0
python -B benchmarks/ab_verificador.py <raiz> <saida.json> --provedor claude-code --simular
python -m pytest -q tests/test_verificador_lentes.py
```

Em conjunto cego, acrescente `--permitir-cego`, que não aceita `--cache` e grava só agregados. Uma chamada real exige `ANACONDA_VERIFICADOR_REAL=1`, `--max-chamadas N` e aprovação explícita do usuário.

Contexto:

```shell
python -B benchmarks/ab_contexto.py <raiz> <saida.json> --budget-bytes 32000
```

## Limitações e itens em aberto

- **Medição real da etapa 2.** Depende de aprovação do usuário. Todos os números do verificador são offline (oráculo, oráculo ruidoso, simulação), e o ganho real depende da taxa de erro do modelo barato, que ainda não foi medida.
- **`segredos` não é verificável pela etapa 2.** O trecho de uma lente de segredos quase sempre contém o próprio segredo ou um nome sinalizado, a privacidade bloqueia o envio e a lente fica. A precisão de segredos depende só da etapa 1. A tentativa de melhorá-la na etapa 1 (g9) foi rejeitada (ver Candidatos rejeitados).
- **Integração do verificador na CLI.** Ainda não está ligada. O ponto de integração é `cli._lens_selection`, mas ali o verificador enviaria trechos ao provedor antes das travas de privacidade, capacidade e orçamento e antes de `--expect-selection`, e o `selection_id` mudaria entre a prévia e o envio. O protocolo seguro já está desenhado e não foi implementado:
  1. rodar o verificador na prévia, com cache;
  2. incluir `resumo(...)` no digest de `selection_id`;
  3. no envio, rodar com orçamento zero (só cache), para que nenhum trecho novo saia depois do consentimento.
- **Injeção no modo padrão.** Uma linha de código chamariz e um modelo persuadido ainda podem derrubar uma lente (risco residual aceito; o modo estrito mitiga).
- **`fn` em `_PALAVRAS`.** `fn` é palavra-chave do Rust, mas está na lista de todas as linguagens, e o FA1 o descarta em qualquer uma. Há 4 xfails estritos documentando o efeito.
- **Basename sem checagem em sinks de leitura.** As sondas divergem: `controles` trata o caso como controle, e `caminho2` trata como vulnerável. A política adotada considera a leitura inofensiva, porque `..` resolve para um diretório, e a escrita ou remoção vulnerável.
- **Contexto no C.** O braço anaconda teve 3 falhas e 8 casos incompletos. O diagnóstico deve ser feito só nos conjuntos de desenvolvimento, para não contaminar o C.
- **Precisão cega da etapa 1.** Ficou em 0,685 no E. Créditos de idioma seguro medidos só em desenvolvimento não devem ser lidos como ganho de generalização.
