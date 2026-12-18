"""Render the offline Purple Team catalog or a measured run as a standalone page."""
from __future__ import annotations

from html import escape

from .purple_report import preview_rows
from .purple_scenarios import SIGNALS
from .purple_summary import budget_notes


_STYLE = """
* { box-sizing: border-box }
body { margin: 0; background: #f4f5f9; color: #202238; font: 16px/1.5 system-ui, sans-serif;
       overflow-wrap: anywhere; font-variant-numeric: tabular-nums }
main { max-width: 62rem; margin: auto; padding: 2rem 1.3rem 3rem }
header, section, article { padding: 1.4rem; background: white; border: 1px solid #dedfea;
                           border-radius: 1rem; margin-bottom: 1rem }
header { background: #241d41; color: white; border: 0; padding: 2rem }
header p { color: #e1dcfb }
header strong { color: #d7cbff; letter-spacing: .11em; font-size: .8rem }
h1, h2, h3, p { margin: 0 }
h1 { font-size: 2rem; letter-spacing: -.03em; line-height: 1.2; margin: .8rem 0 }
h2 { font-size: 1.2rem }
h3 { font-size: 1rem }
p, h3, table, details, .roles, .metrics { margin-top: .65rem }
code { font: .88rem/1.5 ui-monospace, monospace; white-space: pre-wrap }
pre { background: #f3f2fa; padding: .8rem; white-space: pre-wrap; border-radius: .5rem }
summary { cursor: pointer; font-weight: 650; color: #513897; padding: .35rem 0 }
summary:focus-visible { outline: 3px solid #8166ca; outline-offset: 3px }
.flex, .roles, .metrics { display: flex; align-items: center; flex-wrap: wrap; gap: .75rem }
.flex { justify-content: space-between }
.roles { align-items: stretch }
.roles p { flex: 1 1 17rem; margin: 0; padding: .75rem 1rem; border-left: 3px solid }
.red { background: #fff2ef; color: #852c2a }
.blue { background: #ecf5ff; color: #134d7d }
.roles b, .metrics b, td span { display: block }
.metrics { color: #555a71; gap: 1rem 2rem; padding: .8rem 0 }
.metrics b { color: #242542; font-size: 1.25rem }
.ok, .issue, .bad, .good, .neutral { font-weight: 650 }
.ok, .issue, .neutral { padding: .28rem .75rem; border-radius: 2rem; font-size: .9rem }
.ok { background: #d3f7e9 }
.good, .ok { color: #056348 }
.issue { background: #ffe4d9 }
.bad, .issue { color: #982f14 }
.neutral { color: #432d7a; background: #e8e1fc }
table { width: 100%; border-collapse: collapse; text-align: right; font-size: .95rem }
th, td { border-top: 1px solid #e2e3eb; padding: .55rem .4rem }
th:first-child { text-align: left }
thead th, .note { color: #545973; font-size: .9rem }
td span { font-size: .87rem }
tr { break-inside: avoid }
details code, footer code { display: block; margin: .3rem 0 }
.costs { table-layout: fixed }
.costs th:first-child { width: 45% }
@media (max-width: 37rem) {
 main { padding: .75rem }
 header, section, article { padding: 1rem }
 h1 { font-size: 1.65rem }
 th, td { font-size: .85rem; padding: .48rem .14rem }
 .metrics { gap: .6rem 1rem }
}
@media print {
 body { background: white }
 main { padding: 0 }
 header, header strong, header p { background: white; color: #202238 }
 h2, summary { break-after: avoid }
 .roles, .metrics, pre { break-inside: avoid }
}
"""


def _e(value):
    return escape(str(value))


def _badge(text, style):
    return f'<span class="{style}">{_e(text)}</span>'


def _roles(case):
    return ('<div class="roles">'
            f'<p class="red"><b>Red · Variation</b>{_e(case["red"])}</p>'
            f'<p class="blue"><b>Blue · Expected result</b>{_e(case["blue"])}</p></div>')


def _header(suite, label, badge, description):
    return ('<header><div class="flex"><strong>ANACONDA / PURPLE TEAM</strong>'
            f'{badge}</div><h1>{_e(label)}</h1><p>{_e(suite)} · {_e(description)}</p></header>')


def _catalog(report, suite):
    cases = report["scenarios"]
    yield _header(suite, "Scenario catalog", _badge("Offline", "neutral"),
                  f'{len(cases)} pairs · Requires {", ".join(report["prerequisites"])}')
    for name, case in cases.items():
        yield f'<article><h2><code>{_e(name)}</code></h2>{_roles(case)}</article>'
    yield f'<footer>{_e(report["cleanup"])}</footer>'


def _signals(group, prefix="", style="bad"):
    for key, label in SIGNALS.items():
        if ids := group.get(key):
            title = prefix + label if prefix else label.capitalize()
            if prefix == "Recovered " and key in ("false_positives", "extra_evidence"):
                title = "Removed " + label
            yield f'<p><b class="{style}">{title}</b> · {_e(", ".join(ids))}</p>'


def _changes(changes):
    for kind, group in changes.items():
        if kind == "recoveries":
            yield from _signals(group, "Recovered ", "good")
        elif kind == "regressions":
            yield from _signals(group, "New ")


def _scores(rows):
    yield ('<table><thead><tr><th scope="col">Check</th>'
           + "".join(f'<th scope="col">{key.upper()}</th>' for key in ("tp", "fp", "fn", "tn"))
           + '</tr></thead><tbody>')
    for name, group in rows:
        yield f'<tr><th scope="row">{_e(name)}</th>'
        for key in ("tp", "fp", "fn", "tn"):
            cls = ' class="bad"' if key in ("fn", "fp") and group[key] else ""
            yield f'<td{cls}>{_e(group[key])}</td>'
        yield "</tr>"
    yield "</tbody></table>"
    rates = {}
    for name, group in rows:
        rates.setdefault((group["precision"], group["recall"]), []).append(name)
    for (precision, recall), names in rates.items():
        prefix = _e(", ".join(names)) + " · " if len(rates) > 1 else ""
        accuracy = "n/a" if precision is None else f"{precision:.1%}"
        yield f'<p class="note">{prefix}Precision {accuracy} · Recall {recall:.1%}</p>'


def _cost(value, delta, exceeded):
    change = f'<span>{delta:+,}</span>' if delta is not None else ""
    issue = '<span class="bad">Over limit</span>' if exceeded else ""
    return f"<td>{value:,}{change}{issue}</td>"


def _pair_costs(report, key, comparison):
    pairs = report["pair_costs"][key]
    diffs = comparison.get("pair_cost_delta", {}).get(key, {})
    over = comparison.get("pairs_exceeded", {}).get(key, {})
    metrics = ["prompt_bytes"]
    if "token_method" in report:
        metrics.append("prompt_tokens")
    yield f'<details{" open" if over else ""}><summary>Pair costs · {len(pairs)}</summary>'
    yield '<table class="costs"><thead><tr><th scope="col">Scenario</th>'
    for metric in metrics:
        yield f'<th scope="col">{metric.removeprefix("prompt_").title()}</th>'
    yield '</tr></thead><tbody>'
    for name in sorted(pairs, key=lambda n: n not in over):
        yield f'<tr><th scope="row"><code>{_e(name)}</code></th>'
        for metric in metrics:
            yield _cost(pairs[name][metric], diffs.get(name, {}).get(metric), metric in over.get(name, ()))
        yield "</tr>"
    yield "</tbody></table></details>"


def _limits(comparison):
    for key, label in (("limits", "per budget"), ("pair_limits", "per pair and budget")):
        if limits := comparison.get(key):
            values = ", ".join(f"{n:,} {k.removeprefix('prompt_')}" for k, n in limits.items())
            yield f'<p>Allowed growth {label} · {_e(values)}</p>'


def _preview(evidence, budget):
    for role, cost, locations, notes in preview_rows(evidence, str(budget)):
        yield f'<h3>{_e(role.title())} · {_e(cost)}</h3><code>{_e(locations)}</code>'
        for label, paths in notes:
            yield f'<p class="bad">{_e(label)} · <code>{_e(paths)}</code></p>'


def _budget(report, budget, comparison):
    key = f"prompt_{budget}"
    group = report["groups"][key]
    exceeded = comparison.get("exceeded", {}).get(key, ())
    pairs = comparison.get("pairs_exceeded", {}).get(key)
    failed = any(group.get(k) for k in SIGNALS) or exceeded or pairs
    tag = _badge("Review", "issue") if failed else _badge("Passed", "ok")
    yield f'<article><div class="flex"><h2>{budget:,} bytes per prompt</h2>{tag}</div>'
    yield '<div class="metrics">'
    tokens = "Estimated tokens" if report.get("tokens_estimated") else "Total tokens"
    for metric, label in (("prompt_bytes", "Total bytes"), ("prompt_tokens", tokens)):
        if metric not in group:
            continue
        delta = comparison.get("cost_delta", {}).get(key, {}).get(metric)
        diff = f" ({delta:+,})" if delta is not None else ""
        yield f'<span>{label}<b>{group[metric]:,}{diff}</b></span>'
        if metric in exceeded:
            yield f'<span class="bad">Over limit · {label.lower()}</span>'
    yield "</div>"
    yield from _scores([("Preview", group)])
    yield from _signals(group)
    yield from _changes(comparison.get("changes", {}).get(key, {}))
    for change in report["budget_changes"]:
        if change["to_bytes"] == budget:
            yield f'<h3>Compared with {change["from_bytes"]:,} bytes</h3>'
            yield from _changes(change)
    if "evidence" in report:
        yield from _preview(report["evidence"], budget)
    if "pair_costs" in report:
        yield from _pair_costs(report, key, comparison)
    yield "</article>"


def _run(report):
    suite = report.get("suite", "core")
    comparison = report.get("comparison", {})
    cases = report["scenarios"]
    title = cases[0] if len(cases) == 1 else "Context selection"
    status = report["status"]
    badge = _badge(status.title(), "ok" if status == "passed" else "issue")
    count = f"{len(cases)} pairs" if len(cases) != 1 else "1 pair"
    size = len(report["budgets"])
    budgets = f"{size} budgets" if size != 1 else "1 budget"
    yield _header(suite, title, badge, f'{count} · {budgets} · {report["model_calls"]} model calls')
    if "evidence" in report:
        evidence = report["evidence"]
        yield f'<section><h2>Control pair</h2><p>{_e(evidence["question"])}</p>{_roles(evidence)}'
        for role, case in evidence["controls"].items():
            site = f'{evidence["caller_path"]}:{case["caller_line"]}'
            yield f'<p><b>{_e(role.title())}</b> · <code>{_e(site)}  {_e(case["call"])}</code></p>'
        yield "</section>"
    yield '<section><h2>Search results</h2>'
    search = [(name, group) for name, group in report["groups"].items() if "prompt_bytes" not in group]
    yield from _scores(search)
    notes = {}
    for name, group in search:
        changes = comparison.get("changes", {}).get(name, {})
        messages = (*_signals(group), *_changes(changes))
        if messages:
            notes.setdefault(messages, []).append(name)
    for messages, names in notes.items():
        yield f'<h3>{_e(" · ".join(names))}</h3>'
        yield from messages
    yield ('<p class="note">TP and TN count correct matches and exclusions. '
           'FP counts unrelated calls. FN counts missed calls.</p></section>')
    yield ('<section><h2>Prompt budgets</h2><p>Each total includes both controls of every pair '
           'at one budget. The limit on prompt size applies to each preview separately.</p>')
    if "token_method" in report:
        method = "Estimated tokens" if report["tokens_estimated"] else "Token count"
        yield f'<p><b>{method}</b> · {_e(report["token_method"])}</p>'
    for note in budget_notes(report):
        yield f'<p><b>{_e(note)}</b></p>'
    if comparison:
        yield '<p>Signed changes are relative to the saved baseline.</p>'
        yield from _limits(comparison)
    yield "</section>"
    for budget in report["budgets"]:
        yield from _budget(report, budget, comparison)
    if report["replay"]:
        yield '<section><h2>Repeat selection failures</h2>'
        for command in report["replay"].values():
            yield f'<pre><code>{_e(command)}</code></pre>'
        yield "</section>"
    yield '<footer><details><summary>Scenarios and report identity</summary>'
    yield f'<p>{_e(", ".join(cases))}</p><p>Protocol · {_e(report["protocol"])}</p>'
    for label, fingerprint in (("Inputs", report["inputs_sha256"]), ("JSON report", report["report_sha256"]),
                               ("Baseline", comparison.get("baseline_sha256"))):
        if fingerprint:
            yield f'<p>{label} SHA-256</p><code>{_e(fingerprint)}</code>'
    yield '</details></footer>'


def format_html(report, *, suite="core"):
    """No file access or scripts. ASCII character references survive redirected output on Windows."""
    body = _run(report) if "groups" in report else _catalog(report, suite)
    content = "\n".join(body)
    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Anaconda · Purple Team</title>
<style>{_STYLE}</style>
</head>
<body><main>
{content}
</main></body>
</html>"""
    return page.encode("ascii", "xmlcharrefreplace").decode("ascii")
