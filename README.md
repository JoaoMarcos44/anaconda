# ANACONDA

Harness de auditoria defensiva para código-fonte autorizado. O ANACONDA seleciona arquivos de um commit Git, prepara a revisão e confere as citações do modelo contra o código. O operador registra as decisões no histórico local.

## Começar no PowerShell

Use Python 3.12 a 3.14 e Git. Na raiz deste repositório, instale o projeto em um ambiente virtual e abra a sessão.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\anaconda.exe
```

Com o ambiente virtual ativo, basta digitar `anaconda`. Use `/ajuda` para ver os comandos e `/sair` para voltar ao PowerShell. O plano offline funciona sem conta de modelo. A revisão online usa o Codex CLI oficial e pede autorização para o envio.

## Documentação

- [Guia de uso](docs/anaconda.md)
- [Arquitetura e roadmap](docs/arquitetura-anaconda.md)
- [Simulador local de prioridade](docs/simulador-anaconda.html)

O pacote Python do Hermes Review Ledger fornece a persistência em SQLite. A instalação busca a revisão declarada em `pyproject.toml`. O Ledger tem repositório e ciclo de desenvolvimento próprios. [Hermes Review Ledger](https://github.com/JoaoMarcos44/hermes-review-ledger)

## Testes do projeto

```powershell
.\.venv\Scripts\python.exe -m pip install ".[test]"
.\.venv\Scripts\python.exe -m pytest -q
```
