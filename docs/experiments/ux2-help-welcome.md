# UX2 — ajuda de investigação e destino nas boas-vindas

O operador agora encontra os comandos de casos em sete linhas com
`/ajuda investigação` ou `anaconda ajuda investigacao`. O catálogo completo
continua disponível em `/ajuda`, e cada tópico individual permanece acessível.

## Jornada e comparação

O objetivo declarado da simulação é localizar quatro comandos:
`/casos`, `/caso`, `/caso-retomar` e `/caso-exportar`. O protótipo anterior do
orquestrador mediu quatro em quatro no catálogo de 70 linhas, quatro em quatro
nas sete linhas do grupo e zero em quatro quando exibidos apenas nomes de
grupos. Por isso, o candidato mostra comandos utilizáveis, não só categorias.

| Entrada | Catálogo completo | Ajuda de investigação | Comandos necessários |
| --- | ---: | ---: | ---: |
| TUI, dispatcher público | 70 linhas | 7 linhas | 4/4 em ambos |
| CLI, comando avulso | 70 linhas | 7 linhas | 4/4 em ambos |

Cada consulta continua sendo uma ação; o ganho medido é de 63 linhas emitidas,
não de tempo humano ou número de invocações. As contagens são de linhas lógicas
de texto, sem estimar a quebra física de linhas longas por um terminal.

As boas-vindas oferecem `/ajuda investigação` na quarta ação e informam que
`/ajuda` mostra o catálogo. Tab oferece um único tópico utilizável para
`/ajuda inv`, `ajuda inv` e o prefixo sem acento `/ajuda investigac`.
O comando preenchido é executado no teste e contém os quatro comandos do
objetivo. O renderer do grupo reutiliza a ajuda individual, evitando uma segunda
lista de sintaxes ou descrições.

## Boas-vindas por provedor

Na base, quatro das oito telas anunciavam a ação de Codex quando o destino era
Claude Code. A lista de ações agora é compartilhada pela entrada textual e
pela TUI, escolhendo a ação conforme o provedor:

- Codex: `/login entrar`, com o mesmo login ChatGPT existente.
- Claude Code: `/login claude-code`, que consulta o status do cliente existente.

A mudança não executa essas ações ao renderizar. `/provedor` continua sendo uma
seleção local. Há quatro ações por tela em ambos os provedores; a ação de ajuda
substitui o atalho genérico e conserva a referência ao catálogo completo.

| Superfícies medidas | Base: destino correto | Candidato: destino correto |
| --- | ---: | ---: |
| CLI textual + TUI 24/60/100, dois provedores | 4/8 | 8/8 |

Nos seis renders com largura definida, nenhuma linha excedeu o limite de
células do terminal. O alinhamento reserva espaço para os comandos maiores e
limita a descrição ao espaço restante. Nenhuma linha de ação foi acrescentada.

## RED, GREEN e validação independente

- RED `bca2254fee169b253b55f7d184bec9422899d42d`: 21 falhas esperadas e
  seis controles passando; 1,24 s.
- GREEN `df26a077bb374d60c23383ad5cbf84c0b4d125c1`: 84 testes e cinco
  subtests passando; 2,51 s.
- Produção: `commands.py`, `terminal.py`, `console_ui.py`, +33/-10 linhas.
- `git diff --check` retornou 0 e os sandboxes foram removidos.

Os controles verificam as duas entradas públicas, cinco variantes de grafia,
execução do tópico completado, o catálogo completo, cada tópico de comando,
as oito telas e `/provedor`. Callbacks de login, status, provedor e fontes
falham se forem chamados pelos novos testes. Os testes existentes de teclado,
renderização e roteamento de login também passaram sem cliente real.

O orquestrador repetiu independentemente as jornadas em `df26a077`: CLI e TUI
exibem os quatro comandos em sete linhas nas duas grafias; a ajuda completa
permanece em 70 linhas, o tópico individual em uma, e o tópico inválido recusa
localmente. A ação inicial corresponde ao provedor em oito de oito telas.
Essas observações estão separadas dos 27 testes novos.

## Reprodução e limites

Na `.venv` existente, use uma cópia isolada do pacote e dos testes:

```text
python -B -m pytest -q --tb=short --show-capture=no -p no:cacheprovider --basetemp <sandbox>/pytest-tmp tests/test_investigation_help.py tests/test_anaconda_console_ui.py tests/test_codex_login_routing.py
```

Use um único pytest, restrinja temporários/imports ao sandbox `.tmp-ux2-*` e
limpe-o mesmo em erro. Para repetir o RED, substitua somente as cópias de
`commands.py`, `terminal.py` e `console_ui.py` pelos blobs de `7d9cc2f`.
Leituras Git usam ambiente por allowlist, configuração global NUL, sem
configuração de sistema, hooks, assinatura, protocolos ou lazy fetch.

A sintaxe de ajuda nos metadados compartilhados inclui agora `GRUPO` e também
aparece no guia de comandos derivado desses metadados. Não se mediram usuários,
qualidade de respostas de modelo, tokens ou latência. A avaliação é de cobertura
dos comandos, volume de texto, seleção do destino e encaixe nas larguras dadas.
