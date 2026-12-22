# Python names and compatibility

Use English names for Python modules, functions, parameters and tests. Keep the spelling of existing command arguments, database columns, dataset fields and versioned prompts at the boundary where they are read or written.

## Updating scripts

| Previous name | Current name |
| --- | --- |
| `anaconda_harness.verificador_guardas` | `anaconda_harness.guard_verifier` |
| `anaconda_harness.verificador_lentes` | `anaconda_harness.lens_verifier` |
| `lenses.selecionar` | `lenses.select` |
| `lenses.foco` | `lenses.focus` |
| `rsi.selar_conjunto` | `rsi.seal_dataset` |
| `rsi.IntegridadeViolada` | `rsi.IntegrityViolation` |
| `rsi.REGUA_ALTERADA` | `rsi.SCALE_CHANGED` |

The three RSI names from the previous runbook still work as aliases. Update imports of the other internal modules and functions. Keep the evaluator path `benchmarks/ab_contexto.py` when reproducing a recorded experiment.

To check an existing dataset without writing a new manifest, use the following code.

```python
from pathlib import Path
from anaconda_harness.rsi import verify_seal

digest = verify_seal(Path("dev-set"))
print(digest)
```

## Stored records

Existing profiles require no migration. `Budget.to_record()` and `Metrics.to_record()` map the English attributes to the keys used by the sealed journal. Patch receipts keep `codigo`, `saida`, `tempo` and `estourou_prazo`. The response fields declared in `patch_schema.json` keep their original spelling.

Run the compatibility checks with a local test installation.

```sh
python -m pytest -q tests/test_docs_auto_rsi.py tests/test_rsi.py
python -m pytest -q tests/test_implementation.py tests/test_ledger_patches.py tests/test_patch_prompt.py
```
