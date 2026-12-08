"""Measure local case-resume journeys; run only inside a disposable UX1 sandbox."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil

from anaconda_harness import cli, investigations
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.terminal import Session


def main():
    root = Path.cwd().resolve()
    if not root.name.startswith(".tmp-ux1-"):
        raise ValueError("Execute esta sonda dentro de um sandbox temporário .tmp-ux1-.")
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
        assert seed.parent == root and seed.name == "seed-profile"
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
            "output_chars": len(text), "localized_hypothesis": "Hipótese:" in text,
            "localized_next_action": "Próxima ação:" in text, "details_hint": "/caso" in text,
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
            active_text = active_output.getvalue()
            records[route]["already_active"] = {
                "output_chars": len(active_text), "localized_hypothesis": "Hipótese:" in active_text,
                "localized_next_action": "Próxima ação:" in active_text,
                "revision_delta": len(investigations.get(seed, case_id)["revisions"]) - len(after["revisions"]),
            }
    return {"journeys": records, "successful_journeys_same_outcome": all(item == outcomes[0] for item in outcomes)}


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False, sort_keys=True))
