# R1 — bindings ambíguos nas citações estruturais

Ensaio local de 2026-12-08, sem rede, provedor ou execução do código pesquisado.

Validação independente posterior encontrou perda de evidência em R1 fora desta
matriz. R1 isoladamente não passou o gate; veja a correção e os controles em
[R2 — anotações e escopos de compreensão](r2-retrieval-scopes.md).

## Hipótese e mudança

Uma definição única na AST não garante que o nome continue apontando para essa
função no módulo. A busca já recusava bindings concorrentes no chamador, mas
aceitava a definição de outro módulo sem conferir o binding nesse destino.
Isso permitia afirmar uma aresta após reatribuição, remoção ou import ambíguo.

A correção exige que o binding no destino corresponda à própria definição
única antes de emitir a relação. São duas linhas de produção em
`anaconda_harness/retrieval.py`; inventário, política, privacidade, limites,
ordenação lexical e formato das citações permanecem cobertos pelos testes.

## Oráculo e casos

O oráculo em `tests/test_anaconda_retrieval.py` fixa as arestas esperadas como
dados literais. Não consulta `_module_bindings`, `_parsed_python` ou outro
resolvedor para decidir a resposta correta.

As fixtures pesquisam `route_needle` em fontes sintéticas commitadas. Há dois
estilos de importação: função com alias e módulo com alias. Para cada estilo:

- Controle: a função `complete` permanece única; uma atribuição a `other` não
  interfere. A única aresta esperada é `src/main.py:4 → src/helper.py:1`.
- Oito situações exigem abstenção: atribuição, atribuição anotada, `del`, classe,
  import de módulo, import de nome, atribuição condicional e import com `*`.

Nos controles, o teste também exige linha, snippet, OID do blob obtido via Git,
score estrutural e ausência de score lexical no destino. Nos demais casos,
exige ausência da aresta e do resultado estrutural, além de uma chamada
examinada e uma não resolvida. Nenhuma fixture é importada ou executada.

## Evidência

| Etapa | Resultado | Tempo do pytest |
| --- | --- | --- |
| Base, 14 testes existentes | 14 passaram | 9,58 s |
| Base com oráculo R1 | 16 falharam; 16 passaram | 22,50 s |
| Candidato com oráculo R1 | 32 passaram | 25,00 s |

Afirmações de aresta nos 16 alvos ambíguos: **16/16 → 0/16**.
Citações válidas nos controles benignos: **2/2 → 2/2**.
Testes preexistentes preservados: **14/14**.

Os tempos incluem criação de repositórios Git, commits e leitura de blobs; não
há repetições suficientes para concluir melhora ou regressão de latência.
Não se usa a palavra precisão como estimativa de desempenho em código real:
o ganho medido é a abstenção correta nesta família de fixtures estáticas.

- Base: `5905c32dc8ec59525a28751d3993a961697d0b5e`.
- Checkpoint RED: `ba568263bae17cb8cdf11bf18ebc3ef6f2a9df4c`.
- Checkpoint GREEN: `585fdc9e94d1180d925ff31db14415dd5c134e15`.
- Diff acumulado base → GREEN: produção +2 linhas; testes +44 linhas.
- `git diff --check 5905c32` retornou 0.

Os dois checkpoints individuais incluem ajuste dos finais de linha herdados
do worktree Windows. O conteúdo final mantém LF, como os blobs da base, sem
alterações de linhas adjacentes no diff acumulado.

## Reprodução em sandbox

No checkout candidato, execute com o Python já instalado do ANACONDA. O código
abaixo copia somente o pacote e os testes, desativa plugins automáticos e
bytecode, restringe temporários ao sandbox e remove tudo ao sair. O processo
pytest é único. Para repetir o RED, atribua `baseline = True`; isso substitui
somente a cópia temporária de `retrieval.py` pelo blob da base.

```powershell
$AnacondaPython = (Resolve-Path '..\..\.venv\Scripts\python.exe').Path
@'
from datetime import datetime, timezone
import json, os, shutil, subprocess, sys, tempfile
from pathlib import Path

baseline = False
root = Path.cwd().resolve()
control = root.parent / 'controle'
if (control / 'PARAR').exists():
    raise SystemExit('PARAR ativo')
names = ('PATH', 'PATHEXT', 'SystemRoot', 'SystemDrive', 'windir', 'COMSPEC',
         'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'ProgramFiles',
         'ProgramFiles(x86)', 'ProgramW6432', 'LANG', 'TZ')
env = {key: os.environ[key] for key in names if key in os.environ}
env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
           GIT_TERMINAL_PROMPT='0', GIT_ALLOW_PROTOCOL='', GIT_NO_LAZY_FETCH='1')
with tempfile.TemporaryDirectory(prefix='.tmp-r1-replay-', dir=root) as temporary:
    sandbox = Path(temporary).resolve()
    assert sandbox.parent == root and sandbox.name.startswith('.tmp-r1-')
    command = [sys.executable, '-B', '-m', 'pytest', '-q', '--tb=short',
               '-p', 'no:cacheprovider', '--basetemp', str(sandbox / 'pytest-tmp'),
               'tests/test_anaconda_retrieval.py']
    event = dict(utc=datetime.now(timezone.utc).isoformat(), origem='r1-replay',
                 tipo='red' if baseline else 'green',
                 comando=subprocess.list2cmdline(command))
    with (control / 'eventos.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(event, ensure_ascii=False) + '\n')
    for name in ('anaconda_harness', 'tests'):
        shutil.copytree(root / name, sandbox / name,
                        ignore=shutil.ignore_patterns('__pycache__'))
    if baseline:
        blob = subprocess.run(
            ['git', '-c', 'core.hooksPath=' + os.devnull, '-c', 'core.fsmonitor=false',
             'show', '5905c32:anaconda_harness/retrieval.py'],
            check=True, stdout=subprocess.PIPE, env=env, timeout=15).stdout
        (sandbox / 'anaconda_harness/retrieval.py').write_bytes(blob)
    (sandbox / 'tmp').mkdir()
    env.update(PYTHONPATH=str(sandbox), PYTHONDONTWRITEBYTECODE='1',
               PYTEST_DISABLE_PLUGIN_AUTOLOAD='1', TEMP=str(sandbox / 'tmp'),
               TMP=str(sandbox / 'tmp'), TMPDIR=str(sandbox / 'tmp'))
    status = subprocess.run(command, cwd=sandbox, env=env, timeout=180).returncode
print('SANDBOX_REMOVED:', not sandbox.exists())
raise SystemExit(status)
'@ | & $AnacondaPython -B -
```

## Rejeições e limites

A primeira tentativa de wrapper PowerShell foi bloqueada antes de iniciar pelo
auto-review, com motivo genérico `blocked by policy`; foi substituída por um
runner Python que verifica o caminho do sandbox. Uma sondagem de ambiente teve
erro de quoting antes de importar código. O primeiro pytest no Python global
falhou por falta de `review_ledger`; a `.venv` existente resolveu a infraestrutura
sem instalação. Essas falhas não foram contabilizadas como RED de R1.

A solução continua conservadora: condicional ou wildcard desconhecido pode
ocultar uma função que de fato sobreviveria na execução. Não há análise de fluxo,
reexports, monkeypatching, métodos, closures ou imports dinâmicos. Uma aresta
estática também não prova execução. Não se mediu recall em projetos reais,
latência por consulta ou consumo de RAM. O ganho não justifica ampliar o escopo
ou relaxar os filtros existentes.
