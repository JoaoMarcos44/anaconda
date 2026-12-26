"""Measure local case-resume journeys inside an owned, disposable sandbox."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from anaconda_harness import cli, investigations
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.i18n import language
from anaconda_harness.terminal import Session


def _summary(text):
    english = language() == "en"
    return {
        "output_chars": len(text),
        "localized_hypothesis": ("Hypothesis:" if english else "Hipótese:") in text,
        "localized_next_action": ("Next action:" if english else "Próxima ação:") in text,
    }


def _measure(root):
    repo = root / "fixture"
    fixture_repository(repo, {"src/app.py": "value = 1\n"}, "UX1 local control")
    seed = root / "seed-profile"
    case = investigations.create(seed, repo, "src", authorized=True,
                                 hypothesis="A soma pode ignorar taxas", contract="A soma inclui as taxas")
    case_id = case["id"]
    investigations.update(seed, repo, case_id, {
        "type": "pause", "stop_reason": "Aguardar contrato",
        "next_action": "Conferir arredondamento no contrato",
    }, request_id="pause-ux1")
    before = investigations.get(seed, case_id)
    backup = root / "seed-backup"
    shutil.copytree(seed, backup)
    records, outcomes = {}, []
    for route in ("tui-two-step", "tui-by-id", "cli-case-id"):
        assert seed.resolve().parent == root and seed.name == "seed-profile"
        shutil.rmtree(seed)
        shutil.copytree(backup, seed)
        output, error = StringIO(), StringIO()
        status, selected = "ok", None
        if route.startswith("tui"):
            session = Session(repo=repo, scope="src", data_dir=seed)
            commands = [f"/caso {case_id}", "/caso-retomar"] if route == "tui-two-step" else [f"/caso-retomar {case_id}"]
            with redirect_stdout(output), redirect_stderr(error):
                try:
                    for command in commands:
                        session.execute(command)
                except ValueError as exc:
                    status = str(exc)
            selected = session.investigation_id == case_id
        else:
            commands = [["caso-retomar", "--repo", str(repo), "--ledger-dir", str(seed), "--case-id", case_id]]
            with redirect_stdout(output), redirect_stderr(error):
                if cli.main(commands[0]):
                    status = error.getvalue().strip()
        after = investigations.get(seed, case_id)
        text = output.getvalue()
        records[route] = {
            "commands": len(commands), "result": status, "case_status": after["status"],
            "revision_delta": len(after["revisions"]) - len(before["revisions"]), "selected": selected,
            **_summary(text),
            "details_hint": ("Case details: /case" if language() == "en" else "Detalhes do caso: /caso") in text,
        }
        if status == "ok":
            outcomes.append({key: after[key] for key in (
                "status", "hypothesis", "contract", "next_action", "scope", "commit", "policy", "targets", "configs",
            )})
            active_output = StringIO()
            with redirect_stdout(active_output):
                if route.startswith("tui"):
                    session.execute("/caso-retomar")
                else:
                    cli.main(commands[0])
            records[route]["already_active"] = {
                **_summary(active_output.getvalue()),
                "revision_delta": len(investigations.get(seed, case_id)["revisions"]) - len(after["revisions"]),
            }
    return {"journeys": records,
            "successful_journeys_same_outcome": bool(outcomes) and all(item == outcomes[0] for item in outcomes)}


def main():
    root = Path(__file__).resolve().parents[1]
    with TemporaryDirectory(prefix=".tmp-ux1-", dir=root) as temporary:
        sandbox = Path(temporary).resolve()
        assert sandbox.parent == root
        return _measure(sandbox)


if __name__ == "__main__":
    result = main()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    raise SystemExit(0 if result["successful_journeys_same_outcome"] else 1)
