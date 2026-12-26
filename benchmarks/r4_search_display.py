"""Measure local search presentation on three synthetic, committed repositories."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from anaconda_harness import providers
from anaconda_harness import cli, conversation
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.i18n import language
from anaconda_harness.terminal import Session


def run():
    def unexpected(*args, **kwargs):
        raise AssertionError("unexpected provider call")

    portuguese = language() == "pt"
    origin = "  chamada " if portuguese else "  call "
    unresolved = "Chamadas sem alvo" if portuguese else "Unresolved calls"
    measured = []
    with tempfile.TemporaryDirectory(prefix=".tmp-r4-probe-", dir=Path.cwd()) as folder, \
         patch.object(providers.codex, "review", side_effect=unexpected), \
         patch.object(conversation.Prompt, "submit", side_effect=unexpected):
        root = Path(folder)
        for count in (1, 4, 24):
            repo = root / f"repo-{count}"
            source = "from .wallet import settle as finish\n\n"
            source += "".join(
                f"def route_needle_{number:02}():\n    finish()\n    unknown()\n"
                for number in range(count)
            )
            fixture_repository(repo, {
                "src/charge.py": source,
                "src/wallet.py": "def settle():\n    return 1\nraise RuntimeError('must stay static')\n",
                "private/needle.py": "raise RuntimeError('outside scope')\n",
            }, "search display")
            profile = root / f"profile-{count}"
            results = []
            code = cli.main(["--repo", str(repo), "--scope", "src", "--authorized",
                             "--search", "needle", "--ledger-dir", str(profile)], on_json=results.append)
            if code != 0 or len(results) != 1:
                raise AssertionError("synthetic search did not produce one result")
            result = results[0]
            output = io.StringIO()
            with patch.object(Session, "repository_action", return_value=result), redirect_stdout(output):
                Session(repo=repo, scope="src", data_dir=profile).execute("/buscar needle")
            text = output.getvalue()
            coverage = result["coverage"]
            measured.append({
                "callers": count, "examined_calls": coverage["examined_calls"],
                "confirmed_relations": coverage["relations"],
                "returned_relations": sum(len(hit["relations"]) for hit in result["results"]),
                "reported_omitted_relations": coverage["omitted_relations"],
                "shown_origins": sum(line.startswith(origin) for line in text.splitlines()),
                "unresolved_visible": f"{unresolved}: {coverage['unresolved_calls']}" in text,
                "logical_lines": len(text.splitlines()),
                "target_visible": any(line.startswith("src/wallet.py:1 ") for line in text.splitlines()),
                "outside_scope_visible": "private/" in text,
                "order": [[hit["path"], hit["start_line"]] for hit in result["results"]],
            })
    return {"provider_calls": 0, "cases": measured}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
