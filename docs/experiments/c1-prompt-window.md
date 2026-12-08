# C1 — montagem da conversa sob pressão de orçamento

A montagem local ficou mais barata quando vários pares precisam sair do
prompt. O texto enviado permanece igual. Nos casos que já cabem, a diferença
de latência foi inconclusiva dentro da variação medida; a quantidade de
serializações permaneceu igual.

## Mudança e equivalência

`Conversation.ask` reconstruía e serializava o prompt inteiro a cada par
removido. Ao descartar oito pares, fazia 81 serializações JSON. Agora monta uma
vez; somente sob pressão reaproveita as linhas JSON já produzidas e remove os
pares completos mais antigos. JSON escapa quebras de linha dentro das
mensagens, permitindo separar essas linhas a partir do fim sem modificar o
prefixo multilinha de instruções e fontes.

O caminho que cabe continua construindo um prompt completo uma vez. Não mudam
mensagens, prefixo, codificação UTF-8, tamanho de wire, consentimento, política,
checagem de revisão ou atualização do histórico após sucesso. Não há economia
de tokens ou bytes alegada: os prompts são idênticos.

O oráculo dos testes monta o JSON com `json.dumps` próprio e escolhe a primeira
sequência de turnos completos que cabe. Cobre 480 fronteiras UTF-8, saída,
histórico, ausência de envio no erro e negativa de consentimento. O benchmark
tem outras 480 fronteiras, incluindo prefixos de fontes com várias linhas.

A sonda independente do orquestrador comparou `fa0d9652` e `8f27ffb7` no ponto
de entrada `Conversation.ask`: 384 limites UTF-8, 339 aceites e 45 rejeições
idênticas, além de 30 turnos com `GitScope` real e três confirmações. Os SHA-256
dos prompts completos coincidiram. Esses dados são separados do desenvolvimento.

## Medição local

Dados completos: [c1-prompt-window.json](c1-prompt-window.json).
Sonda: `benchmarks/c1_prompt_window.py`.

Foram cinco execuções por lado, alternadas. Cada execução contém sete blocos
de cinco chamadas por formato, com ordem interna embaralhada. A tabela usa a
mediana das cinco medianas por execução; entre colchetes está o intervalo
dessas medianas. A unidade é **milissegundos por chamada**.

| Histórico | Base: ask local | Candidato: ask local | Serializações base → candidato |
| --- | --- | --- | --- |
| Descarta oito pares | 2,48822 [2,35620–2,90968] | 0,62716 [0,59942–0,66304] | 81 → 17 |
| Descarta metade | 3,77232 [3,47858–3,82722] | 2,84050 [2,78532–2,99944] | 65 → 17 |
| Descarta um par | 4,73106 [4,63404–5,62938] | 4,67758 [4,57426–7,45318] | 32 → 17 |
| Oito pares cabem | 5,26920 [4,98992–6,42812] | 5,38054 [5,00870–5,67262] | 17 → 17 |
| Três pares curtos cabem | 0,10614 [0,10340–0,10768] | 0,10424 [0,10298–0,10652] | 7 → 7 |
| Histórico vazio | 0,01538 [0,01478–0,01796] | 0,01572 [0,01508–0,02134] | 1 → 1 |

Ao descartar tudo, os dois lados produziram os mesmos 1.843 bytes UTF-8.
Nenhum formato apresentou diferença de wire. Houve zero erros e zero chamadas
de provedor. Um perfil fora da região cronometrada confirmou as 81 chamadas de
JSON na base; a repetição da serialização era o limitador dessa montagem.

O teste de `ask` inclui criação do estado, privacidade, resposta inerte local,
atualização e verificações de domínio. Exclui execução de cliente, rede,
I/O de contexto Git e espera pelo modelo. O custo de montagem é apenas parte
do caminho nos casos que cabem: por exemplo, cerca de 0,25 ms de uma chamada
local de aproximadamente 5 ms com oito pares. Não se extrapola esse ganho para
latência real de provedor. A carga do host não foi amostrada; os lados foram
intercalados e os intervalos foram preservados. Intervalos sobrepostos não
sustentam ganho nem regressão nos casos sem pressão ou de uma única remoção.

A fonte de comparação está congelada em
`5905c32:anaconda_harness/conversation.py`, executada com a mesma configuração
e prefixo de entrada do candidato. Não houve leitura ou importação da main
posterior. A comparação independente usou o predecessor funcional `fa0d9652`.

## RED, GREEN e topologia

- RED: `a74761e5a8551d0b3a6d6eb86336295bbce32e25`, quatro falhas esperadas
  por trabalho repetido (81/80/65/32 serializações para 17 mensagens).
- GREEN: `8f27ffb794412bc8c8ae757f15b1f2b1e61795bb`, 28 testes passando,
  uma deseleção explícita, 28,00 s; produção +13/-7 linhas em `conversation.py`.
- `git diff --check` retornou 0; todos os sandboxes foram removidos.

A execução inicial também encontrou o teste existente
`test_console_reads_commands_and_questions_through_codex_subprocess` esperando
cache=7. Nesta topologia, `TMP` fica dentro do checkout, e `codex.native`
corretamente recusa esse workspace antes do transporte. O orquestrador confirmou
o mesmo comportamento na base. A guarda não foi alterada, o teste não foi
reescrito e essa única incompatibilidade foi deselecionada explicitamente no
alvo de C1. O controle negativo em um checkout Git sintético real passou com
zero tentativas de cliente e scratch vazio após a recusa.

## Reprodução

Com a `.venv` existente, copie pacote, testes e a sonda para um sandbox
`.tmp-c1-*` exclusivo no repositório. Execute um único pytest:

```text
python -B -m pytest -q --tb=short -p no:cacheprovider --basetemp <sandbox>/pytest-tmp -k "not test_console_reads_commands_and_questions_through_codex_subprocess" tests/test_conversation_prompt_window.py tests/test_anaconda_conversation.py
```

Para a medição, execute `python -B c1_prompt_window.py` com o sandbox como cwd.
Para a base, substitua somente a cópia de `conversation.py` pelo blob congelado
de `5905c32`; mantenha entradas e configuração idênticas. Intercale ao menos
cinco execuções por lado e conserve medianas, intervalos, erros e os bytes.
O benchmark recusa cwd sem o prefixo esperado. Restrinja temporários e imports
ao sandbox, desative bytecode e plugins automáticos, e remova-o mesmo no erro.
Todas as leituras Git usam ambiente por allowlist, configuração global NUL,
sem configuração de sistema, hooks, assinatura, rede ou lazy fetch.
