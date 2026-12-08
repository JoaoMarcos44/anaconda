# R2 — anotações e escopos de compreensão

R2 corrige uma perda de evidência detectada pela validação independente de R1.
Todo o trabalho usou fontes sintéticas e Git local, sem execução das fontes
pesquisadas, provedor ou rede.

## Contraexemplo e causa

A coleta de bindings de módulo tratava qualquer `Name(Store)` encontrado como
uma atribuição global. Em um módulo, `complete: object` não substitui uma função
existente; a variável de iteração de uma compreensão também não vaza para esse
módulo. R1 passou a conferir o binding do destino e, assim, expôs essa confusão
preexistente do coletor. Anotações de aliases importados já causavam omissões
antes de R1.

O holdout independente anterior tinha 14 casos:

| Versão | TP | FP | FN |
| --- | ---: | ---: | ---: |
| Base `5905c32` | 6 | 6 | 2 |
| R1 `80b38c5` | 4 | 0 | 4 |
| R2 `fa0d965` | 8 | 0 | 0 |

Os quatro tipos de evidência ausente em R1 eram anotação no destino, anotação
do alias importado, anotação do módulo importado e alvo de compreensão no
destino. Isso impedia aprovar R1 isoladamente, apesar de eliminar os FP daquele
holdout. Os números acima pertencem à sonda do orquestrador, não ao nosso
conjunto de desenvolvimento.

## Correção e oráculo

O walker recebe um modo explícito para coletar bindings de módulo. Nesse modo,
não visita o alvo de `AnnAssign` sem valor nem o alvo de um iterador de
compreensão. Continua visitando as demais expressões, inclusive alvos de
`NamedExpr` (`walrus`). A análise de nomes locais de funções mantém o modo
anterior: uma anotação local sem valor ainda declara um nome local.

`tests/test_anaconda_retrieval.py` acrescenta 27 casos: 14 com arestas válidas
e 13 controles que exigem abstenção. Inclui list/set/dict comprehensions,
generator expressions, anotações condicionais, os dois estilos de importação,
anotações com valor e walrus em elementos e filtros. As arestas esperadas têm
linhas literais e o OID é conferido via Git; o oráculo não chama o resolvedor
para produzir a resposta esperada.

## RED e GREEN

- RED `51775993ace486786d806c8e59f6557133394a02`: 14 falhas por arestas
  ausentes, 45 testes passando; 42,32 s.
- GREEN `fa0d96526dc6da16840899a568e63a9a77910e94`: 59 testes passando;
  45,32 s, exit 0.
- Produção: `retrieval.py`, +8/-3 linhas; `git diff --check` retornou 0.
- Todos os testes de R1 permanecem no alvo. Sandboxes foram removidos ao fim
  de ambos os ensaios; não houve subprocesso de teste mantido em background.

O alvo portátil para reprodução é:

```text
python -B -m pytest -q --tb=short -p no:cacheprovider --basetemp <sandbox>/pytest-tmp tests/test_anaconda_retrieval.py
```

Use a `.venv` já instalada, copie pacote e testes para um sandbox `.tmp-r2-*`,
restrinja `TEMP`, `TMP`, `TMPDIR` e `PYTHONPATH` a ele e desative bytecode,
plugins automáticos, hooks e assinatura Git. Git usa ambiente por allowlist,
`GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=NUL`, protocolos vazios e nenhum
lazy fetch. Um único pytest executa o alvo; remova o sandbox mesmo na falha.
Para repetir o RED, substitua somente a cópia de `retrieval.py` pelo blob de
`413d612`, mantendo os testes novos.

## Limites

O orquestrador repetiu o holdout de R2 por um teste end-to-end local e confirmou
8 relações válidas, zero falsas e zero omissões. Esse resultado é separado dos
59 testes de desenvolvimento. Não se alegam ganhos de latência, memória, tokens ou
qualidade em outros projetos. A resolução continua parcial e conservadora:
não determina fluxo de execução, efeitos dinâmicos ou se um walrus será de fato
executado. Outros escopos e formas de binding exigem seus próprios controles.
