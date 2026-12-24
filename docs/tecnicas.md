# Inventário de técnicas de investigação

Esta matriz acompanha as técnicas disponíveis desde a distribuição 1.2 e inclui as quatro capacidades acrescentadas na 1.4. O inventário inicial identificou a captura Git delimitada por política, análise de imports Python, BFS de diretórios, planejamento guloso, SHA-256 de conteúdo, comparação de citações, benchmark rotulado e máquina de estados manual. A extensão usa o mesmo inventário, o mesmo perfil SQLite e os mesmos identificadores de auditoria e achado.

`IMPLEMENTED` indica um comportamento exercitável com o escopo descrito. `PARTIAL` indica uma parte implementada com limite identificado. `MISSING` indica uma lacuna concreta no produto. `REDUNDANT` identifica um nome ou proposta já atendido por um contrato existente. `DEFERRED` registra uma decisão de adiar até existir uma pergunta experimental, dados ou contrato adequados.

## Indexação, estrutura e contexto

| Técnica | Estado | Justificativa |
| --- | --- | --- |
| Bandit, padrão de analisador | IMPLEMENTED | O gerenciador usa catálogo tipado, despacho por nó AST, localização e emissor de achados. São quatro regras nativas para Python. |
| BFS | IMPLEMENTED | Abrange diretórios e travessia em largura das dependências locais, incluindo componentes desconectados. |
| DFS | IMPLEMENTED | O mapa registra a travessia em profundidade com desempate por caminho. |
| Tarjan SCC | IMPLEMENTED | Pilha explícita agrupa ciclos, incluindo autorreferências registradas. |
| Topological Sort | IMPLEMENTED | O DAG de componentes ordena dependências antes dos consumidores. |
| Program Slicing | PARTIAL | O fatiamento regressivo de nomes e controle alimenta a conversa. Alias, heap e chamadas entre funções limitam a completude. |
| Code Property Graph | PARTIAL | O excerto unifica nós de instrução e arestas de sintaxe, fluxo, controle e dados em Python. O grafo integral multilinguagem continua aberto. |
| Reaching Definitions | PARTIAL | Busca regressiva no fluxo modelado encontra definições que alcançam uma leitura. Exceções, closures e alias reduzem a precisão. |
| Liveness Analysis | DEFERRED | A fatia responde a um critério pontual. Um ponto fixo de valores vivos em cada bloco exige outra consulta e validação. |
| Dominator Trees | DEFERRED | Exigem um CFG com tratamento mais completo de saídas excepcionais. |
| Cyclomatic Complexity | IMPLEMENTED | `--analyze` mede as decisões no corpo de cada função Python da seleção e lista as até 128 funções de maior complexidade, com caminho e linhas do commit. |
| NPath Complexity | DEFERRED | Estimativas de caminhos exigem convenções por construção e uma decisão que use a métrica. |
| Points-to Analysis | DEFERRED | Identificação de objetos e alias em Python necessita de um domínio de abstração próprio. |
| Escape Analysis | DEFERRED | A análise intraprocedural de nomes é insuficiente para inferir escape de objetos. |
| Abstract Interpretation | DEFERRED | Falta definir propriedade, domínio e critérios de convergência. |
| Symbolic Execution | DEFERRED | A versão atual mede resultados de análise textual e testes previamente observados. |
| Concolic Testing | DEFERRED | Requer infraestrutura separada de execução e um oráculo de comportamento. |
| Hoare Logic | DEFERRED | Não há linguagem formal de contratos do programa analisado. |
| Weakest Precondition | DEFERRED | Depende de semântica formal das instruções e das pós-condições de interesse. |
| Design by Contract | PARTIAL | O corpus carrega contratos textuais e expectativas rotuladas. A ferramenta não verifica contratos formais de módulos arbitrários. |
| Specification Mining | DEFERRED | Contratos inferidos precisariam de traços representativos e validação humana. |
| Incremental Indexing | PARTIAL | ASTs de blobs idênticos são reaproveitadas entre commits da sessão. Inventário e imports são reconstruídos no lote. |
| Memoization | IMPLEMENTED | O cache de parse inclui resultados sintáticos válidos e inválidos, identificados pelo OID. |
| LRU Cache | IMPLEMENTED | Até 32 ASTs por sessão com expulsão da menos recentemente usada e partição por escopo e política. A conversa conserva uma seleção ativa própria. |
| MinHash + LSH / Locality-Sensitive Hashing | DEFERRED | Deduplicação aproximada precisa de pares rotulados para escolher limiares. |
| SimHash | DEFERRED | O custo de confundir sinais parecidos precisa ser medido diante da identidade exata existente. |
| Semantic Clone Detection | DEFERRED | Similaridade textual ou de hash não estabelece equivalência de comportamento. |
| BM25 | DEFERRED | Falta um corpus de perguntas com trechos relevantes julgados para medir recuperação. |
| Reciprocal Rank Fusion | DEFERRED | Requer rankings de recuperação comparáveis, com avaliações independentes. |
| Maximal Marginal Relevance | DEFERRED | Precisamos medir a perda de dependências relevantes ao reduzir redundância entre trechos. |
| Hybrid Retrieval | IMPLEMENTED | `--search` e `/buscar` combinam termos na linha e no caminho com chamadas diretas a definições resolvidas por AST. O JSON informa as linhas de origem e destino, a cobertura e as omissões. |
| GraphRAG | DEFERRED | Depende de recuperação e avaliação por pergunta sobre um grafo com procedência. |
| Hierarchical Retrieval | PARTIAL | Os comandos permitem navegar por diretórios, arquivos e linhas. Não há buscador hierárquico por intenção. |
| Learning to Rank | DEFERRED | O histórico atual carece de julgamentos de relevância em volume suficiente. |

## Planejamento, história e recursos

| Técnica | Estado | Justificativa |
| --- | --- | --- |
| Greedy | IMPLEMENTED | O planejador de auditoria já selecionava sob orçamento. No analisador AST há seleção por ganho adicional por byte. |
| Weighted Set Cover | PARTIAL | O objetivo implantado maximiza peso coberto com orçamento. Minimizar o custo para cobrir todo um universo é outra formulação. |
| Budgeted Maximum Coverage | IMPLEMENTED | Seleção exata por máscara até 12 objetivos e heurística com melhor candidato individual acima disso. O relatório expõe pesos e omissões. |
| Dynamic Programming | IMPLEMENTED | A tabela conserva a seleção de menor custo para cada máscara de objetivos. |
| Orienteering | DEFERRED | O custo medido hoje é o volume dos arquivos. Não há evidência para calibrar deslocamento entre módulos. |
| Traveling Salesperson Problem (TSP) | DEFERRED | A revisão admite omitir arquivos por orçamento. O problema de visitar todos os vértices tem outro objetivo. |
| Algoritmos genéticos, colônia de formigas e Monte Carlo | DEFERRED | Esses métodos estocásticos exigiriam um corpus no qual o ganho justificasse o custo e a variabilidade diante da linha de base determinística. |
| Beam Search | DEFERRED | O Ledger já guarda alternativas sem descartá-las. Poda de hipóteses precisa de uma métrica de perda. |
| Multi-Armed Bandit | DEFERRED | Faltam uma recompensa observável e amostras comparáveis por estratégia. É distinto do analisador Python Bandit. |
| Information Gain | DEFERRED | Depende de uma distribuição de hipóteses e observações calibradas. |
| Pareto Optimization | DEFERRED | O ensaio registra custos e qualidade. Ainda não estima uma fronteira estável entre configurações. |
| Multi-Objective Optimization | PARTIAL | Seleção considera ganho ponderado e restrição de bytes. Os pesos são parâmetros de engenharia, sem otimização automática. |
| Token Bucket | DEFERRED | Existe limite por prompt. Não há contrato de taxa ou cota compartilhada da conta entre processos. |
| Circuit Breaker | IMPLEMENTED | Três falhas transitórias consecutivas suspendem os envios ao provedor por 60 segundos no processo atual. A primeira solicitação autorizada depois do intervalo testa a recuperação. |
| Change Impact Analysis | PARTIAL | OIDs, imports locais e comparação de citações mostram mudança observável. Propagação pelo grafo entre duas revisões ainda falta. |
| Binary Search / Git Bisect | DEFERRED | Um intervalo de commits exige um oráculo estável com estados conhecidos e regras de linhagem. |
| SZZ Algorithm | DEFERRED | Faltam commits de correção rotulados e tratamento de renomes, merges e movimentação de linhas. |
| Software Archaeology | PARTIAL | O Ledger guarda commits, escopos, decisões e notas. A intenção de um commit Git precisa de evidência adicional. |
| Change Coupling Analysis | DEFERRED | Frequência de coedição precisa de uma janela histórica e controles para commits grandes. |
| Code Churn Analysis | DEFERRED | Cobertura por OID já identifica alterações. Volume temporal de linhas alteradas exigiria outro índice. |
| Historical Regression Tracking | PARTIAL | Histórico por achado e comparação entre commits são consultáveis. Séries de falhas funcionais ao longo de commits ainda faltam. |
| Semantic Diff | DEFERRED | A comparação existente é de citações literais. Equivalência ou mudança semântica exige validação própria. |

## Validação e investigação

| Técnica | Estado | Justificativa |
| --- | --- | --- |
| Test Oracle | IMPLEMENTED | Contratos rotulados no benchmark e oráculo de resultados registrados com identidade da falha na redução. |
| Redução de casos registrados | IMPLEMENTED | Seleciona a menor reprodução observada entre conjuntos de até 256 condições. Conta empates e informa as remoções individuais que ainda precisam de teste. |
| Ochiai / localização por espectro | IMPLEMENTED | Cobertura por teste e commit produz ef, nf, ep e escore por linha. Rotas de leitura e revisão usam o resultado. |
| Property-Based Testing | PARTIAL | Testes percorrem sistematicamente orçamentos e subconjuntos e verificam invariantes. Não há gerador geral com encolhimento. |
| Differential Testing | PARTIAL | A regressão confronta a seleção exata com um oráculo exaustivo e compara cache frio e quente. Comportamentos de versões do alvo exigem dados importados específicos. |
| Model-Based Testing | DEFERRED | A FSM existe, mas o motor não gera sequências de teste a partir dela. |
| Combinatorial Testing / covering arrays | DEFERRED | A matriz de CI cobre o produto dos sistemas e versões suportados. Não foi implementado gerador t-way para fatores arbitrários. |
| Equivalence Partitioning | IMPLEMENTED | Os testes do harness distinguem seleção válida, fora do escopo, proibida pela política, sintaxe inválida e cobertura de outra revisão. |
| Boundary Value Analysis | IMPLEMENTED | Orçamento zero, empates, limites de seleção e ausência de testes reprovados têm verificações explícitas. |
| Decision Table Testing | PARTIAL | Casos parametrizados cobrem combinações no CLI e no ciclo manual. Não há um compilador de tabelas de decisão. |
| State Transition Coverage | PARTIAL | As transições permitidas e recusadas têm regressão. Não se publica um percentual de cobertura de transições de um alvo. |
| MC/DC | DEFERRED | Cobertura importada é por linha e resultado. Não contém independência de cada condição booleana. |
| Record and Replay | PARTIAL | O redutor consulta resultados de subconjuntos já registrados. Não captura nem reproduz processos. |
| Mutation Testing | DEFERRED | A medição por mutantes do próprio harness exige um conjunto controlado de mutações e orçamento de CI. |
| Metamorphic Testing | PARTIAL | Duplicar uma linha no mesmo teste e aquecer o cache preservam resultados nas regressões. Faltam relações de domínio para programas externos. |
| Systematic Concurrency Testing | DEFERRED | Há testes concorrentes de transação e exportação. Não se exploram sistematicamente interleavings. |
| Fault Injection | PARTIAL | A regressão do próprio harness injeta falhas de transporte e armazenamento por fixtures. A operação normal não injeta falhas em repositórios. |
| Temporal Logic | DEFERRED | O histórico da FSM existe. Falta especificação temporal formal que justifique um verificador. |
| SAT/SMT Solving | DEFERRED | Não há classe formal de restrições escolhida ou medida que justifique integrar Z3. |
| Model Checking | DEFERRED | Falta abstração formal do comportamento e propriedades-alvo. |
| CEGAR / Counterexample-Guided Refinement | DEFERRED | Depende de modelo abstrato, validador de contraexemplos e regra de refinamento. |
| Causal Inference | DEFERRED | Ochiai expressa associação com falhas. Atribuir causa requer intervenções ou controles adequados. |
| Fault Tree Analysis | DEFERRED | Arestas de evidência não representam portas lógicas e probabilidades de falha. |
| FMEA | DEFERRED | Requer escalas acordadas de efeito, frequência e detecção com os mantenedores. |

## Evidências, decisões e avaliação

| Técnica | Estado | Justificativa |
| --- | --- | --- |
| Claim-Evidence Graph | IMPLEMENTED | A API local distingue hipótese, citação, resultado importado, explicação alternativa, controle e decisão. |
| Abductive Reasoning | PARTIAL | O operador pode registrar várias explicações e as observações associadas. A ferramenta não escolhe uma causa automaticamente. |
| Hypothesis Testing | PARTIAL | O grafo permite confrontar hipóteses e controles. Testes de significância estatística dependem de um desenho experimental. |
| Hypothesis Falsification / Falsification | PARTIAL | É possível contradizer a hipótese ou uma alternativa específica e preservar a referência usada. A rejeição exige decisão do operador. |
| Negative Controls | IMPLEMENTED | O corpus tem casos negativos e o grafo admite controles com origem e relação explícitas. |
| Argumentation Framework | PARTIAL | Arestas tipadas representam apoio e contradição. Não há cálculo de extensões de aceitabilidade. |
| Independent Review | PARTIAL | O parecer importado guarda origem, conclusão e justificativa e aparece no crítico. A independência do autor depende de verificação humana. |
| Blind Review | DEFERRED | Exigiria isolamento da visão dos revisores e protocolo de abertura dos julgamentos. |
| Consensus Analysis | DEFERRED | Faltam avaliações independentes pareadas e um critério de concordância. |
| Disagreement Analysis | PARTIAL | Contradições ficam consultáveis no grafo. Não há estatística de divergência entre revisores. |
| Bayesian Inference | DEFERRED | Sem priors e verossimilhanças calibrados, um posterior traria precisão numérica injustificada. |
| Uncertainty Tracking | PARTIAL | Registra hipóteses, observações inconclusivas, nomes não resolvidos, omissões e minimalidade não confirmada. |
| Finite State Machine | IMPLEMENTED | As transições manuais do achado exigem justificativa e usam o histórico transacional existente. |
| Evidence Provenance | IMPLEMENTED | Repositório, commit, OIDs, versão do motor, regras, parâmetros, referências e digest dos testes acompanham o registro aplicável. |
| Proof-Carrying Findings | PARTIAL | Achados incluem fonte localizável e compromisso de integridade. O texto e o selo não constituem prova formal da conclusão. |
| Merkle Tree | IMPLEMENTED | SHA-256 com separação de domínios vincula cabeçalho e achados ordenados. O grafo tem raiz própria. |
| Evidence Integrity Verification | IMPLEMENTED | Leitura verifica o selo das novas auditorias AST e aceita raiz externa. A interface informa a ausência de selo histórico. |
| SARIF Import/Export | PARTIAL | Exporta resultados AST em SARIF 2.1.0. Importação requer mapeamento confiável de regras, ferramentas, caminhos e versões. |
| Bloom Filter | DEFERRED | Deduplicação exata por identidade e índices SQLite atende os limites de lote medidos. Um filtro probabilístico só se justifica com perfil de consultas maior. |
| Identidade e deduplicação por SHA-256 | REDUNDANT | Já havia identidade estável de achados, chaves exatas e OIDs. As regras estendem a identidade com ID e coluna. |
| Persistência paralela de achados | REDUNDANT | O Store do Hermes já garante transações, versão de esquema e isolamento do perfil. Os vínculos referenciam auditorias existentes. |
| Calibration | IMPLEMENTED | O benchmark offline calcula Brier score, ECE e frequências por faixa para grupos com probabilidades importadas sobre as mesmas observações rotuladas. |
| Resource Accounting | IMPLEMENTED | Há métricas distintas para bytes, ASTs, hits, chamadas, tokens informados pelo serviço, tempo e memória do benchmark. |
| Ablation Study | PARTIAL | O ensaio compara cache frio/quente, prompt inteiro/fatiado e seleção alfabética/ponderada em fixtures. Falta validação externa. |
| Statistical Confidence Intervals | DEFERRED | O corpus construído de oito arquivos não é uma amostra aleatória de programas reais. |
| Sequential Testing | DEFERRED | Não há regra de parada ou taxa de erro pré-registrada para testes sequenciais. |
| Benchmark Reproducibility | IMPLEMENTED | Corpus, rótulos, commit com data fixa, parâmetros e versão acompanham a medição. Tempos e RAM variam por plataforma. |

## Medição da versão 1.2

O ensaio `python -m benchmarks.medir_estatica` gera o commit sintético `f6569b0c32cec90511781915af09ab808d0a6939`. No Linux com Python 3.12, oito arquivos produziram quatro verdadeiros positivos, um falso positivo e um falso negativo. Precisão e recall foram 0,80. Todas as cinco citações conferiram com a linha registrada. O falso positivo é uma asserção de depuração intencional. O erro fora do catálogo é um limite final excluído. A limitação de 120 bytes selecionou 119 bytes de fontes, com três verdadeiros positivos, zero falsos positivos e dois falsos negativos.

O segundo passe reutilizou as oito ASTs. A fatia reduziu o prompt da fixture de 5.344 para 3.887 bytes. Na comparação controlada com orçamento para dois arquivos de mesmo custo, a ordem alfabética cobriu um objetivo e o planejamento cobriu três. O oráculo com 16 resultados reduziu quatro condições a duas com a mesma assinatura de falha e certificou a minimalidade individual. O ensaio fez zero chamadas a modelos. O número de tokens faturados permanece sem medição.

O script devolve tempo, pico de alocação Python por passe e pico residente do processo completo. No primeiro ensaio local, os passes frio e quente levaram aproximadamente 57 e 26 ms sob instrumentação, e o processo atingiu cerca de 21 MiB residentes. São observações de uma execução em fixtures. Os modos de investigação permanecem explícitos. [Comandos e formatos](investigacao.md)

## Sequência de evolução

1. **Fundamentos.** Manter limites do inventário, regressão das regras e cobertura dos casos de fluxo Python antes de ampliar a linguagem.
2. **Inteligência.** Comparar a recuperação atual com uma linha de base lexical em perguntas com referências julgadas.
3. **Evidências.** Validar vínculos contraditórios, controles negativos, identidade dos revisores e proveniência antes de automatizar conclusões.
4. **Aprendizado.** Formar séries de decisões independentes por escopo e versão antes de estimar confiança ou escolher estratégias adaptativas.
5. **Avaliação científica.** Repetir as ablações em um corpus autorizado maior, com rótulos externos, dispersão de tempos e custos reais dos provedores quando disponíveis.

Bandit e o formato SARIF têm documentação independente. Joern, Tree-sitter, Z3, Hypothesis, TLA+, NetworkX, Rank-BM25 e NIST ACTS são referências de pesquisa para os respectivos contratos. A distribuição usa a biblioteca padrão para os novos algoritmos. [Bandit](https://bandit.readthedocs.io/) · [SARIF 2.1.0](https://docs.oasis-open.org/sarif/sarif/v2.1.0/sarif-v2.1.0.html) · [NIST, testes combinatórios](https://csrc.nist.gov/projects/automated-combinatorial-testing-for-software)
