"""Declare the offline Purple Team command and render its result."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


class _SingleValue(argparse.Action):
    """A later option must not replace the input, pin or limit of a strict check."""

    def __call__(self, parser, namespace, values, option_string=None):
        previous = getattr(namespace, self.dest)
        if previous is not None and previous != values:
            raise ValueError(f"Valor incompatível para {option_string}. Use um único valor por opção.")
        setattr(namespace, self.dest, values)


def add_parser(sub, suites):
    p = sub.add_parser("purple-team", help="testar busca e contexto em cenários sintéticos pareados, offline")
    p.add_argument("--suite", action=_SingleValue, choices=suites,
                   help="conjunto de cenários (padrão: core)")
    p.add_argument("--format", choices=("json", "text", "html", "compact"), default="json",
                   help="JSON completo, texto, HTML local ou JSON compacto com custos e falhas")
    pick = p.add_mutually_exclusive_group()
    pick.add_argument("--list", action="store_true", help="listar desafios e verificações sem executar testes")
    pick.add_argument("--scenario", action="append", metavar="ID",
                      help="selecionar um ou mais cenários, repetível. Um único ID mostra as linhas por orçamento")
    pick.add_argument("--from-report", action=_SingleValue, type=Path, metavar="JSON",
                      help="consultar ou comparar uma medição original salva, sem Git ou nova execução")
    pick.add_argument("--repeat", action=_SingleValue, type=Path, metavar="JSON",
                      help="medir novamente os cenários e orçamentos de um relatório original")
    p.add_argument("--keep-evidence", action="store_true",
                   help="guardar no JSON as linhas, destinos e custos dos controles de cada par")
    p.add_argument("--inspect", action=_SingleValue, metavar="ID",
                   help="com --from-report, examinar um par salvo com --keep-evidence sem executar Git")
    p.add_argument("--failed-only", action="store_true",
                   help="filtrar pares com falhas de busca ou de contexto em --repeat ou --from-report")
    p.add_argument("--report-sha256", action=_SingleValue, type=str.lower, metavar="SHA256",
                   help="conferir o report_sha256 da medição salva com um valor externo")
    p.add_argument("--budget-bytes", type=int, action="append", help="até oito orçamentos UTF-8 distintos, repetível")
    p.add_argument("--count-tokens", action="store_true", help="contar tokens localmente ou estimar por bytes")
    p.add_argument("--baseline", action=_SingleValue, type=Path, help="comparar com um relatório anterior dos mesmos controles")
    p.add_argument("--baseline-sha256", action=_SingleValue, type=str.lower, metavar="SHA256",
                   help="conferir o report_sha256 da referência com um valor externo")
    p.add_argument("--breakdown", action="store_true", help="detalhar custos por par e orçamento")
    p.add_argument("--max-pair-byte-growth", action=_SingleValue, type=int, metavar="N",
                   help="limitar o aumento em bytes de cada par frente a uma referência com --breakdown")
    p.add_argument("--max-pair-token-growth", action=_SingleValue, type=int, metavar="N",
                   help="limitar o aumento em tokens medidos de cada par frente a uma referência com --breakdown")
    p.add_argument("--max-byte-growth", action=_SingleValue, type=int, metavar="N",
                   help="limitar o aumento total em bytes por orçamento frente a --baseline")
    p.add_argument("--max-token-growth", action=_SingleValue, type=int, metavar="N",
                   help="limitar o aumento total em tokens medidos por orçamento frente a --baseline")
    p.add_argument("--strict", action="store_true", help="retornar código 3 se algum controle ou limite falhar")


def _validate_list(args):
    if args.inspect is not None:
        raise ValueError("--inspect exige --from-report.")
    if args.failed_only:
        raise ValueError("--failed-only exige --repeat ou --from-report.")
    if args.format == "compact":
        raise ValueError("--format compact exige uma medição. Use --list com json, text ou html.")
    if args.baseline is not None or args.count_tokens or args.budget_bytes is not None:
        raise ValueError("--list não executa medições. Remova --baseline, --count-tokens e --budget-bytes.")
    if args.baseline_sha256 is not None or args.report_sha256 is not None:
        raise ValueError("--list não aceita --baseline-sha256 ou --report-sha256.")
    if args.breakdown or any(n is not None for n in (
        args.max_byte_growth, args.max_token_growth, args.max_pair_byte_growth, args.max_pair_token_growth,
    )):
        raise ValueError("--list não aceita --breakdown ou limites de custo (--max-...-growth).")


def run(args):
    from . import experiment_purple

    if args.keep_evidence and (args.list or args.format != "json"):
        raise ValueError("--keep-evidence exige uma medição com saída JSON completa.")
    if args.list:
        _validate_list(args)
        value = experiment_purple.catalog(args.suite or "core")
    else:
        value = experiment_purple.run(
            args.scenario, args.budget_bytes, args.count_tokens, args.baseline, suite=args.suite,
            baseline_sha256=args.baseline_sha256, from_report=args.from_report, report_sha256=args.report_sha256,
            max_byte_growth=args.max_byte_growth, max_token_growth=args.max_token_growth,
            breakdown=args.breakdown, max_pair_byte_growth=args.max_pair_byte_growth,
            max_pair_token_growth=args.max_pair_token_growth, repeat=args.repeat, failed_only=args.failed_only,
            keep_evidence=args.keep_evidence, inspect=args.inspect,
        )

    if args.format == "html":
        from .purple_html import format_html

        print(format_html(value, suite=args.suite or "core"))
    elif args.format == "compact":
        from .purple_summary import compact

        print(json.dumps(compact(value), ensure_ascii=True, separators=(",", ":"), allow_nan=False))
    elif args.format == "text":
        print(experiment_purple.format_text(value))
    else:
        print(json.dumps(value, ensure_ascii=True, indent=2, allow_nan=False))
    if args.strict and value.get("status") == "failed":
        return 3
    return 0
