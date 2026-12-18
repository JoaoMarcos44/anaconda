# Python module guide

Use the public modules below as entry points. Their internal components keep different kinds of changes separate. The regular source reader enforces `snapshot.MAX_FILE_BYTES` (48 KiB) per file before pagination. An explicitly targeted conversation has different limits. Splitting a file lets the regular reader open one responsibility without increasing either budget.

## Review lenses

Use `anaconda_harness.lenses` for catalog lookup, selection and rendering. The catalog remains in `anaconda_harness/lenses.json`. The private package `anaconda_harness/_lenses/` contains the implementation.

| Task | Starting point |
| --- | --- |
| Check catalog structure and model fields | `catalog.py` |
| Understand line joins, masks and call boundaries | `syntax.py`, `operands.py` |
| Trace an assignment, scope or constant | `scopes.py`, `constants.py` |
| Inspect work accounting and cached file summaries | `index.py`, `summaries.py` |
| Follow one file through selection | `scan.py`, `prefilter.py`, `controls.py` |
| Trace helper results | `value_flow.py`, `helpers.py` |
| Track path expressions | `path_values.py`, `path_checks.py`, `path_joins.py`, `containment.py` |
| Track fields and presentation | `response_fields.py`, `field_types.py`, `redaction.py` |

The public selector builds one index per selection and passes it through the file scans. Keep state on that index. The modules use explicit imports. Two function-local imports in `helpers.py` let nested return expressions reuse the normal statement and value checks. They run only after module initialization.

The selection tests compare ordered evidence and enforce work budgets. Run them sequentially. For example, with the test dependencies installed, run the following from the repository root.

```sh
python -m pytest -q tests/test_lenses.py tests/test_lenses_controls.py
python -m pytest -q tests/test_lenses_recall_7b.py tests/test_lenses_cycle8_helper.py
```
