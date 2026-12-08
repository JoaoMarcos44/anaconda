# B1 — bytes locais e contadores de cache

O limite do prompt já era contado em bytes UTF-8, mas a CLI oferecia apenas
`--budget-tokens`. `/cache` também ocultava a grafia de escrita retornada
pelo Codex. O candidato acrescenta `--budget-bytes` como alias e apresenta
medidas locais de texto separadamente dos tokens reportados.

## Compatibilidade e comportamento

- As duas opções escrevem o mesmo `dest`; o campo JSON
  `planning.budget_tokens` permanece. Em opções repetidas, a última vence.
- O plano conserva o domínio legado: zero e negativo retornam 1,
  decimal retorna 2 e `2**63` continua permitido no plano sem checkpoint.
  A conversa e o checkpoint continuam rejeitando esse inteiro.
- `/cache` mostra o limite local e os bytes UTF-8 do texto de contexto e do
  histórico em memória. Esses números não são tokens nem o tamanho
  completo do prompt serializado.
- A escrita usa o primeiro inteiro não negativo entre
  `cache_creation_input_tokens` e `cache_write_input_tokens`, nessa ordem.
  Zero continua válido e os valores nunca são somados.
- A leitura exige inteiro não negativo. Ausência e valores inválidos
  aparecem como “não informado”.
- `/tokens` conserva cada chave opcional válida separadamente; as três
  chaves obrigatórias continuam presentes, com `None` quando ausentes.
- Consultar o cache não altera a conversa. Uma resposta que falha conserva
  o uso anterior; `/limpar` apaga uso, contexto e histórico.

A fixture multibyte tem 12 bytes no contexto `ação 🌱\n` e oito no
histórico formado por `olá` e `🌱`. A contagem soma somente esses textos.

## RED, GREEN e verificação independente

- RED `a3778c7927af997b2fd13f866e5d84861c35017f`: 22 falhas
  esperadas e 11 controles passando; 8,54 s.
- GREEN `d7e0f909fda5367a54fdfa426b61dc6a83c680fc`: 95 testes
  e 16 subtests passaram; 60,69 s. Os 33 casos novos passaram.
- Uma deseleção autorizada: o teste de subprocesso da conversa cujo TMP
  dentro do checkout resulta em `unsafe_workspace` também na base.
  A guarda de segurança foi preservada.
- A primeira rodada ampliada omitiu `harness.py` da cópia do sandbox,
  causando uma falha de preparação. Incluí-lo resolveu essa falha sem
  alterar produção ou o teste; a segunda rodada retornou 0.
- Produção: `cli.py`, `terminal.py` e `inspection.py`, +14/-6 linhas.
  O guia `docs/anaconda.md` foi atualizado. `git diff --check` retornou 0.
- Todos os sandboxes foram removidos, com um pytest e sem provedor real.

O orquestrador confirmou independentemente as duas grafias em oito limites,
incluindo 1266/1267/1268 e o inteiro grande somente no plano. Sua fixture
selecionou 1206 bytes no limite 1266, e 1267 bytes nos limites 1267/1268.
Também confirmou a tela de cache em seis combinações dos dois provedores
com zero, 37 e contador ausente. As sondas precedentes registravam a recusa
do alias e a ocultação dos dois valores Codex, respectivamente.

## Reprodução e limites

Use o Python do ambiente existente e uma cópia isolada de
`anaconda_harness`, `tests`, `harness.py` e `pyproject.toml`:

```text
python -B -m pytest -q --tb=short --show-capture=no -p no:cacheprovider --basetemp <sandbox>/pytest-tmp tests/test_budget_bytes_and_cache.py tests/test_anaconda_conversation.py tests/test_anaconda_cli.py tests/test_anaconda_inspection.py tests/test_anaconda_plan.py tests/test_anaconda_terminal_views.py tests/test_conversation_prompt_window.py -k "not test_console_reads_commands_and_questions_through_codex_subprocess"
```

Desative plugins automáticos e bytecode, direcione TEMP/TMP/TMPDIR e
PYTHONPATH ao sandbox e remova-o mesmo em erro. O Git usa ambiente por
allowlist, configuração global NUL, sem configuração de sistema, hooks,
assinatura, protocolos ou lazy fetch.

Não houve medição de tokens, latência de provedor ou economia de cache.
A evidência cobre equivalência da CLI e exposição fiel de estado sintético.
