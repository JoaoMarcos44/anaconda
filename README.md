# ANACONDA

Harness de auditoria defensiva para código-fonte autorizado. O ANACONDA seleciona arquivos de um commit Git, prepara a revisão e confere as citações do modelo contra o código. O operador registra as decisões no histórico local.

## Começar no PowerShell

Use Python 3.12 a 3.14 e Git. Na raiz deste repositório, instale o projeto em um ambiente virtual e abra a sessão. A instalação inclui `prompt-toolkit` para o console interativo e o Hermes Review Ledger para persistência local.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\anaconda.exe
```

Com o ambiente virtual ativo, basta digitar `anaconda`. Em um terminal TTY, o console mostra o contexto e uma barra com dicas, completa comandos e caminhos do índice com Tab e oferece histórico da sessão pelas setas. Fora de TTY ou com `TERM=dumb`, usa entrada simples. O histórico de comandos fica somente em memória.

Use `/indexar` para listar os candidatos, `/ler CAMINHO` para ler um arquivo e `/politica` e `/privacidade` para conferir o escopo e o lote localmente. A revisão online com `/auditar` usa o Codex CLI oficial e pede autorização para o envio. `/ajuda` lista os comandos e `/sair` encerra a sessão.

## Documentação

- [Guia de uso](docs/anaconda.md)
- [Arquitetura e roadmap](docs/arquitetura-anaconda.md)
- [Simulador local de prioridade](docs/simulador-anaconda.html)
- [Comparação das propostas 2.0 com a versão inicial](docs/diagnostico-anaconda-2.md)

O pacote Python do Hermes Review Ledger fornece a persistência em SQLite. A instalação busca a revisão declarada em `pyproject.toml`. O Ledger tem repositório e ciclo de desenvolvimento próprios. [Hermes Review Ledger](https://github.com/JoaoMarcos44/hermes-review-ledger)

## Testes do projeto

```powershell
.\.venv\Scripts\python.exe -m pip install ".[test]"
.\.venv\Scripts\python.exe -m pytest -q
```
