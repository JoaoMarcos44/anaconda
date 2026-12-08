# UX1 — retomada explícita por ID

Ensaio local com fixtures sintéticas, sem provedor ou rede.

## Problema e hipótese

Quem conhece o ID de um caso precisa selecionar e depois retomar na TUI. A CLI
já permite a operação em uma ação com `caso-retomar --case-id ID`. A proposta
reduz a jornada da TUI, preserva essa forma da CLI e apresenta o contexto útil
para continuar o trabalho.

`/caso-retomar [ID]` agora aceita um ID opcional. Sem ID, continua usando o caso
selecionado. O ID informado só se torna a seleção após a operação concluir.
O resumo mostra caso, status, hipótese e próxima ação; `/caso` conserva a
inspeção completa. Um caso já ativo também mostra o resumo, sem criar revisão.
Quando não existe próxima ação registrada, a saída informa essa ausência.

A TUI exige o mesmo repositório e escopo já escolhidos. Com `--repo` explícito
e `--scope` omitido, a CLI usa a mesma adoção de escopo para ID posicional e
`--case-id`; quando ambos são informados, IDs divergentes são
recusados antes de selecionar o caso. O comando continua explícito e local:
seleção e restauração de checkpoint não passam a retomar casos automaticamente.

## Medição

`benchmarks/ux1_case_resume.py` executa as três jornadas a partir da mesma
fixture pausada. Entre elas, restaura a cópia do banco no mesmo caminho de
perfil: o Ledger vincula o banco ao perfil resolvido e recusa a cópia em outro
caminho. O oráculo compara campos de domínio e número de revisões, sem usar
funções internas da interface para decidir o resultado esperado.

| Jornada | Base: comandos | Candidato: comandos | Base: caracteres | Candidato: caracteres |
| --- | ---: | ---: | ---: | ---: |
| TUI, ID conhecido | 2 | 1 | 8.359 | 178 |
| CLI com `--case-id` | 1 | 1 | 4.226 | 178 |

Todas as jornadas bem-sucedidas chegaram ao mesmo estado e acrescentaram uma
única revisão `resume`. Na base, `/caso-retomar ID` falhava sem alterar o caso.
No candidato, seleciona o ID e conclui a retomada em um comando.

Ao repetir a retomada em caso ativo, ambas as interfaces acrescentaram zero
revisões. A saída cresceu de 22 para 200 caracteres para incluir hipótese e
próxima ação com rótulos em português e o caminho de inspeção dos detalhes.

As reduções são de ações explícitas e volume de saída nesta fixture. Não se
mediram tempo humano, compreensão por usuários, tokens ou latência de provedor.
Não há alegação de redução de ações na CLI.
As contagens de caracteres pertencem à execução registrada; a saída completa
inclui caminhos locais e sua extensão pode variar com o diretório da cópia.

## RED, GREEN e controles

- Base da UX1: `80b38c5c5445f96b6dd9d5874b17fbc3d786145d`.
- RED: `2b2a2de0fbc21297efc0e677e73f7436a602989b`: 18 falhas esperadas,
  dois controles e 22 testes existentes passando; 59,49 s.
- GREEN: `1f3a0176a8fe54fc44e0772a58fdce37e3a3ca89`: 42 testes passando,
  20 novos e 22 existentes; 68,63 s.
- Produção: `commands.py`, `investigation_ui.py`, `terminal.py`, +14/-7 linhas.
- Revisão da reprodução: RED `4c2095b9f9e205bdb98b225ba9300af47f26049c`,
  três falhas; GREEN, três testes passando em 4,96 s, com limpeza e vizinhos
  preservados após sucesso, erro e medição sem jornadas bem-sucedidas.
- Equivalência de escopo na CLI: o ensaio independente encontrou a forma
  posicional falhando sem `--scope` para um caso salvo em `src`. RED
  `8453b4597eaa17bca40606a43dbb4c2daece1de4`, uma falha e 27 controles;
  GREEN `ed34d10febfb02ea8c971ac59e488da537c8283c`, 28 testes passando em
  50,18 s. São três linhas na inicialização da CLI, reutilizando `select_case`;
  a TUI aberta, escopos explícitos, diretórios e conflitos continuam cobertos.
  A repetição independente de dez jornadas em `ed34d10f` confirmou as duas
  grafias sem escopo, os controles de escopo/diretório e a retomada do caso raiz.

Os testes públicos exercitam TUI e CLI, seleção anterior, IDs inválidos ou
excessivamente longos, conflito de IDs, repositório/escopo/diretório, drift de
commit ou política, limite de revisões, caso ativo, forma sem ID, detalhes e
`/retomar` de checkpoint sem mutação do caso. Os testes antigos continuam
cobrindo criação autorizada, ciclo de vida e retomada após rebase explícito.

Com a `.venv` existente, o alvo reproduzível de testes é:

```text
python -B -m pytest -q --tb=short -p no:cacheprovider --basetemp <sandbox>/pytest-tmp tests/test_case_resume_by_id.py tests/test_investigation_console.py tests/test_investigation_checkpoints.py
```

Execute em cópia temporária do pacote e dos testes, com `TEMP`, `TMP`, `TMPDIR`
e `PYTHONPATH` apontando para o sandbox, plugins automáticos e bytecode
desativados. O ensaio usou apenas um processo pytest e removeu os sandboxes
após cada execução, inclusive na falha.

Para repetir a medição, ative a `.venv` existente e execute na raiz:

```text
python -B -m benchmarks.ux1_case_resume
```

A sonda cria seu próprio `TemporaryDirectory` exclusivo dentro do repositório,
restaura o perfil apenas dentro dele e limpa tudo ao retornar ou lançar erro.
Não exige nomear uma pasta e preserva diretórios vizinhos preexistentes. Se
nenhuma jornada tiver sucesso, o resultado informa `false` e o processo retorna
1. Os três controles de reprodução cobrem o comando publicado em uma cópia
temporária, erro injetado, vizinhos e ausência de sucesso.

Para a base, execute o mesmo módulo em uma cópia temporária, substituindo
somente `commands.py`, `investigation_ui.py` e `terminal.py` pelos blobs de
`80b38c5`. Todo Git deve usar ambiente por allowlist,
`GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=NUL`, hooks e assinatura desativados,
`GIT_ALLOW_PROTOCOL` vazio e nenhum lazy fetch.

## Rejeições e limites

A primeira sonda tentou copiar o perfil para outro caminho e foi recusada com
`profile_mismatch`; a segunda restaurou o mesmo perfil no mesmo caminho e
concluiu. Essa falha de infraestrutura não foi contada como RED do produto.
Uma tentativa de reconstruir o runner em memória não iniciou o terminal após
a sessão ser restabelecida; o comando completo foi reconstruído antes do GREEN.

Não se alteraram boas-vindas nem preenchimento por Tab: esta simulação não
mediu ganho nessas superfícies. A sintaxe opcional aparece na ajuda já existente
por meio da especificação compartilhada. A próxima etapa de ajuda terá sua
própria simulação. O resumo não substitui o dossiê nem muda a autorização de
envio, que continua separada da retomada local.
