# S1 — identidade do caso na conversa

Trocar, criar, retomar outro caso ou desvincular o caso agora encerra a conversa
em memória. A próxima pergunta com fontes Git apresenta essas fontes para nova
confirmação. Selecionar o mesmo ID, consultar um caso já ativo ou desvincular
quando não havia caso mantém a conversa existente.

## Problema e mudança

A seleção do caso alterava apenas `investigation_id`. Com repositório, escopo e
configuração iguais, a conversa reutilizava contexto, histórico e aprovação do
caso anterior. A sonda independente da base `5905c32` mediu o turno anterior
presente no prompt seguinte e apenas uma confirmação nos quatro cenários:
mesmo ID, outro ID, comando inválido e desvinculação.

A atribuição de ID em `investigation_ui.py` foi centralizada. Ela chama
`Conversation.clear` somente se o ID mudar, após validar a seleção ou concluir
a mutação explícita. O helper reutiliza a limpeza existente: fontes, histórico,
aprovação e último uso. Contadores de montagem/reuso continuam acumulados.
As regras existentes para mudança de commit, política, configuração e
restauração de checkpoint permanecem separadas.

## Oráculo e controles

`tests/test_case_conversation_identity.py` usa GitScope real e um `Prompt.submit`
inerte que captura mensagens e fontes, sem cliente ou rede. O oráculo fixa
quantidade de mensagens, presença do primeiro turno, confirmações e leituras de
blobs. Verifica também campos da conversa e revisões duráveis.

| Jornada em dois turnos | Base: confirmações | Candidato: confirmações | Base → candidato: mensagens no segundo prompt |
| --- | ---: | ---: | ---: |
| Mesmo caso | 1 | 1 | 3 → 3 |
| Outro caso | 1 | 2 | 3 → 1 |
| ID inválido | 1 | 1 | 3 → 3 |
| Desvincular | 1 | 2 | 3 → 1 |

A coluna da base vem do controle independente `troca-caso-5905c32d.json`; a
coluna candidata é exigida pelos testes locais. Os controles adicionais cobrem
criação autorizada, retomada de outro caso, caso já ativo e já desvinculado.
IDs inexistentes, escopo incompatível, criação recusada e limite de revisões
preservam ID, contexto, histórico, aprovação e o objeto do último uso.

A repetição independente em `5802c6f5` confirmou a tabela: outro caso e
desvinculação pedem duas confirmações e exibem uma mensagem no segundo prompt;
mesmo caso e ID inválido mantêm uma confirmação e três mensagens. A mensagem
anterior ficou fora do prompt em cada troca efetiva.

Nos casos de mudança, duas perguntas provocam duas montagens de contexto;
nos controles sem mudança, provocam uma montagem e uma reutilização. Os testes
exigem a mesma seleção de `src/app.py` e envio autorizado. A seleção não
acrescenta revisões; retomar outro caso acrescenta uma revisão `resume`, e a
criação acrescenta somente o novo caso pretendido. Os casos anteriores ficam
inalterados.

## RED e GREEN

- RED `9ca98998eaa2d814a4b8c50ffe4142b476d1d0f4`: quatro falhas de isolamento,
  oito controles passando; 28,95 s.
- GREEN `5802c6f5457d1d4067aa31b1880eb4539fe9188f`: 40 testes passando,
  88,78 s; inclui os 28 controles públicos de retomada por ID.
- Produção: um arquivo, +10/-4 linhas; `git diff --check` retornou 0.
- Um único pytest por ensaio, sem chamadas reais e com sandbox removido ao fim.

Alvo portátil em cópia isolada com a `.venv` existente:

```text
python -B -m pytest -q --tb=short --show-capture=no -p no:cacheprovider --basetemp <sandbox>/pytest-tmp tests/test_case_conversation_identity.py tests/test_case_resume_by_id.py
```

Use temporários e imports no sandbox `.tmp-s1-*` exclusivo e remova-o mesmo na
falha. Para repetir o RED, substitua somente a cópia de `investigation_ui.py`
pelo blob de `ec89756`. Git usa ambiente por allowlist, NUL para configuração
global, sem configuração de sistema, hooks, assinatura, protocolos ou lazy
fetch. As fontes sintéticas são lidas como blobs, nunca executadas.

## Limites

A nova confirmação é uma mudança de semântica de conversa requerida pela
identidade do caso; não é economia de tokens nem de I/O. Há reconstrução
adicional de fontes quando o operador muda de caso. Não se alteraram o cache
de AST, os estados formais dos casos ou a autorização de auditoria. O controle
local não é uma avaliação de compreensão humana nem de latência de provedor.
