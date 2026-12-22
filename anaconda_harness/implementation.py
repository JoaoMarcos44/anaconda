"""Prepare and validate a patch, then apply it after human review."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import sys

from . import claude_code, codex
from .ledger import patch_attempt, patch_record, patches, transition_patch, verify_patch
from .locking import audit_lock
from .patch_prompt import PATCH_SCHEMA, PatchResponse, extract_response, build_request
from .patching import Limits, Validation, applied_reasons, validate_patch
from .policy import ScopePolicy, policy_for
from .provenance import Reply, finish, require_identity
from .review import validate_settings
from .sandbox_git import Outcome, _git, apply_patch, execute_reviewed as execute, with_worktree
from .snapshot import _repository_location, inventory, read_inventory, repository_root


TEST_TIMEOUT_S = 300.0
BYTES_PER_TOKEN = 4  # Rough cost estimate before submission.
RECORD_OUTPUT_LIMIT = 4000
_TEST_TARGET = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*(?:::[A-Za-z0-9_\[\]-]+)*\Z")
_ID = re.compile(r"patch_[0-9a-f]{32}\Z")
_SHORT = re.compile(r"[0-9a-f]{8}\Z")


@dataclass(frozen=True)
class Preparation:
    root: Path
    commit: str
    request: str
    prompt: str
    targets: tuple[str, ...]
    inventory: frozenset[str]
    policy: ScopePolicy
    tests: tuple[str, ...]
    location: Path
    mapping: tuple[str, ...]

    @property
    def bytes(self) -> int:
        return len(self.prompt.encode("utf-8"))

    @property
    def estimated_tokens(self) -> int:
        return -(-self.bytes // BYTES_PER_TOKEN)


@dataclass(frozen=True)
class Result:
    patch_id: str
    state: str
    reasons: tuple[str, ...]
    diff: str
    response: PatchResponse | None
    tests: dict | None


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def short_id(patch_id: str) -> str:
    return patch_id[len("patch_"):len("patch_") + 8]


def _test_targets(tests) -> tuple[str, ...]:
    for target in tests:
        path = target.partition("::")[0]
        if not _TEST_TARGET.match(target) or ".." in path.split("/"):
            raise ValueError(f"Alvo de teste inválido: {target[:80]!r}. Use caminhos relativos do repositório.")
    return tuple(dict.fromkeys(tests))


def prepare(repo: Path, scope: str, data_dir: Path, request: str, tests=(), *,
             include_config: bool = False) -> Preparation:
    """Build a prompt from authorized targets at HEAD without sending it."""
    location = _repository_location(repo)
    root = repository_root(location)
    policy = policy_for(data_dir, root)
    if not policy.allow_send:
        raise ValueError("A política deste repositório bloqueia o envio ao provedor.")
    if not policy.includes(scope):
        raise ValueError("O escopo solicitado está fora da política deste repositório.")
    tests = _test_targets(tests)
    index = inventory(location, scope, permits=policy.includes, include_config=include_config)
    targets = read_inventory(index, sorted(index.entries)).files
    if not targets:
        raise ValueError("Nenhum arquivo legível no escopo autorizado.")
    overall = inventory(root, ".", permits=policy.includes, include_config=include_config)
    if overall.commit != index.commit:
        raise ValueError("O commit mudou durante a seleção. Repita o pedido.")
    # Keep the root-wide collision inventory local; only the selected directory may reach the provider.
    mapping = tuple(sorted(path for path in overall.entries if (root / path).is_relative_to(location)))
    prompt = build_request(request, targets, {}, "\n".join(mapping), True)
    return Preparation(root, index.commit, request, prompt, tuple(sorted(targets)), frozenset(overall.entries),
                   policy, tests, location, mapping)


def send(prompt: str, provider: str, model: str, blue: bool) -> Reply:
    """Use the conversation transport with tools disabled in Claude Code or the patch schema in Codex."""
    validate_settings(provider, model, blue, None)
    if provider == "claude-code":
        reply = claude_code.complete(prompt, model, authorized=True)
    else:
        native: dict = {}
        text, usage = codex.complete(prompt, model, blue, schema=PATCH_SCHEMA, execution=native)
        reply = Reply(text, usage, native)
    finish(reply, model)
    if reply.execution["identity_status"] == "mismatch":
        require_identity(model, reply.execution)
    return reply


def _new_test(path: str) -> bool:
    name = path.rpartition("/")[2]
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def _scope_reasons(validation: Validation, preparation: Preparation) -> list[str]:
    reasons = []
    for path in validation.files:
        if not (preparation.root / path).is_relative_to(preparation.location):
            reasons.append(f"arquivo fora do diretório autorizado: {path}")
        if path in preparation.inventory:
            if path not in preparation.targets:
                reasons.append(f"arquivo fora dos alvos do pedido: {path}")
        elif not _new_test(path):
            reasons.append(f"arquivo novo que não é teste: {path}")
    return reasons


def _outcome(d: Outcome, command=None) -> dict:
    # Keep the field names of previously stored patch receipts.
    record = {"codigo": d.code, "saida": d.output[-RECORD_OUTPUT_LIMIT:],
              "tempo": d.elapsed, "estourou_prazo": d.timed_out}
    return record if command is None else {"comando": list(command), **record}


def _blocks_of(diff: str, paths) -> str:
    """Select the requested diff blocks using the same path convention as _diff_files."""
    target, parts, include = set(paths), [], False
    for line in diff.splitlines(keepends=True):
        if line.startswith("diff --git "):
            head = line.rstrip("\r\n")
            include = head.startswith("diff --git a/") and head.split(" b/", 1)[1] in target
        if include:
            parts.append(line)
    return "".join(parts)


def _red_on_base(root: Path, commit: str, diff: str, new_tests: list[str]) -> tuple[list[str], dict]:
    """New tests alone must fail on the baseline (exit 1) or fail collection (exit 2)."""
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *new_tests]
    with with_worktree(root, commit) as worktree:
        applied = apply_patch(worktree, _blocks_of(diff, new_tests))
        if applied.code != 0 or applied.timed_out:
            return ["git apply dos testes novos falhou no worktree da base"], {"aplicacao_base": _outcome(applied)}
        base = execute(command, worktree, TEST_TIMEOUT_S)
    extras = {"testes_base": _outcome(base, command)}
    if base.timed_out:
        return [f"testes novos na base excederam o prazo de {TEST_TIMEOUT_S:.0f} s"], extras
    if base.code == 0:
        return ["teste novo não falha na base (sem RED)"], extras
    if base.code not in (1, 2):
        return [f"testes novos na base terminaram com código {base.code}, não com RED (1 ou 2)"], extras
    return [], extras


def _verification_targets(tests, new: list[str]) -> tuple[list[str], list[str]]:
    targets = [*tests, *(c for c in new if c not in tests)]
    return targets, [c for c in new if _new_test(c) and c not in tests]


def _verify_in_worktree(root: Path, commit: str, tests, diff: str,
                            new: list[str]) -> tuple[list[str], dict]:
    targets, new_tests = _verification_targets(tests, new)
    if not targets:
        return ["nenhum teste para executar: o patch não traz teste novo e nenhum --testes foi indicado"], {}
    extras_base: dict = {}
    if new_tests:
        reasons, extras_base = _red_on_base(root, commit, diff, new_tests)
        if reasons:
            return reasons, extras_base
    reasons, extras = _green_on_candidate(root, commit, diff, targets)
    return reasons, {**extras_base, **extras}


def _green_on_candidate(root: Path, commit: str, diff: str, targets: list[str]) -> tuple[list[str], dict]:
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *targets]
    with with_worktree(root, commit) as worktree:
        applied = apply_patch(worktree, diff)
        if applied.code != 0 or applied.timed_out:
            return ["git apply --check falhou no worktree descartável"], {"aplicacao": _outcome(applied)}
        if reasons := applied_reasons(worktree, diff):
            return reasons, {"aplicacao": _outcome(applied)}
        tests = execute(command, worktree, TEST_TIMEOUT_S)
    extras = {"testes": _outcome(tests, command)}
    if tests.timed_out:
        return [f"testes excederam o prazo de {TEST_TIMEOUT_S:.0f} s"], extras
    if tests.code != 0:
        return [f"testes reprovados (código {tests.code})"], extras
    return [], extras


def _evaluate(preparation: Preparation, text: str) -> tuple[list[str], str, PatchResponse | None, dict]:
    try:
        response = extract_response(text)
    except ValueError as exc:
        return [str(exc)], "", None, {}
    validation = validate_patch(response.patch, preparation.inventory, preparation.policy, Limits())
    reasons = [*validation.reasons, *_scope_reasons(validation, preparation)]
    if reasons:
        return reasons, response.patch, response, {}
    new = [c for c in validation.files if c not in preparation.inventory]
    targets, _ = _verification_targets(preparation.tests, new)
    if not targets:
        return (["nenhum teste para executar: o patch não traz teste novo e nenhum --testes foi indicado"],
                response.patch, response, {})
    return [], response.patch, response, {
        "testes_solicitados": list(preparation.tests),
        "arquivos_novos": new,
    }


def implement(preparation: Preparation, *, provider: str, model: str, blue: bool, data_dir: Path) -> Result:
    """Send the request and validate the diff without applying or executing provider output."""
    with audit_lock(data_dir):
        current_policy = policy_for(data_dir, preparation.root)
        if current_policy != preparation.policy:
            raise ValueError("A política mudou desde a preparação. Repita o pedido e a confirmação. Nada foi enviado.")
        return _implement_locked(preparation, provider, model, blue, data_dir)


def _implement_locked(preparation: Preparation, provider: str, model: str, blue: bool, data_dir: Path) -> Result:
    with patch_attempt(data_dir, commit_base=preparation.commit, request_sha256=_sha(preparation.request),
                       files=list(preparation.targets)) as patch_id:
        reply = send(preparation.prompt, provider, model, blue)
        reasons, diff, response, extras = _evaluate(preparation, reply.text)
        state = "REJEITADO" if reasons else "VALIDADO"
        outcomes = {"diff": diff, "motivos": reasons, "uso": reply.usage, **extras}
        if response is not None:
            outcomes["resposta"] = {"justificativa": response.justificativa, "testes_novos": list(response.testes_novos),
                                     "riscos": list(response.riscos)}
        fields = {"diff_sha256": _sha(diff)} if diff else {}
        if state == "VALIDADO":
            fields["files"] = _diff_files(diff)
        transition_patch(data_dir, patch_id, state, provider_receipt=reply.execution, outcomes=outcomes,
                           reason="; ".join(reasons)[:2000] or None, **fields)
    return Result(patch_id, state, tuple(reasons), diff, response, extras.get("testes"))


def verify_after_review(data_dir: Path, repo: Path, patch_id: str) -> tuple[list[str], dict]:
    """Run the candidate only after the user confirms review of this exact diff."""
    with audit_lock(data_dir):
        record, diff = validated_diff(data_dir, patch_id)
        root = repository_root(repo)
        if _head(root) != record["commit_base"]:
            raise ValueError("O HEAD mudou desde a validação. Revalide com /implementar antes de aplicar.")
        outcomes = record["desfechos"] or {}
        # Older records already contain results from tests run during /implementar.
        if "testes_solicitados" not in outcomes:
            return [], {}
        tests = outcomes.get("testes_solicitados")
        new = outcomes.get("arquivos_novos")
        if (not isinstance(tests, list) or not all(isinstance(c, str) for c in tests)
                or not isinstance(new, list) or not all(isinstance(c, str) for c in new)):
            raise ValueError("Falha de integridade: metadados de testes inválidos.")
        reasons, extras = _verify_in_worktree(root, record["commit_base"], tests, diff, new)
        if reasons:
            updated = {**outcomes, **extras, "motivos": reasons}
            transition_patch(data_dir, patch_id, "REJEITADO", expected_state="VALIDADO",
                               outcomes=updated, reason="; ".join(reasons)[:2000])
        return reasons, extras


def _diff_files(diff: str) -> list[str]:
    return [line.split(" b/", 1)[1] for line in diff.splitlines() if line.startswith("diff --git a/")]


def resolve_id(data_dir: Path, text: str) -> str:
    if _ID.match(text):
        return text
    if not _SHORT.match(text):
        raise ValueError("Informe o ID do patch (patch_…) ou o ID curto de 8 caracteres. Consulte /patches.")
    findings = [r["id"] for r in patches(data_dir, 1000) if short_id(r["id"]) == text]
    if not findings:
        raise ValueError("ID curto desconhecido. Consulte /patches.")
    if len(findings) > 1:
        raise ValueError(f"ID curto ambíguo ({len(findings)} patches). Use o ID completo.")
    return findings[0]


def _head(root: Path) -> str:
    result = _git(root, ["rev-parse", "--verify", "HEAD^{commit}"])
    if result.code != 0:
        raise ValueError("Não foi possível ler o HEAD do repositório.")
    return result.output.strip()


def validated_diff(data_dir: Path, patch_id: str) -> tuple[dict, str]:
    """Recheck the record seal and diff SHA-256 for a validated patch."""
    record = patch_record(data_dir, patch_id)
    verify_patch(record)
    if record["estado"] != "VALIDADO":
        raise ValueError(f"Só patches VALIDADO podem ser aplicados; este está {record['estado']}.")
    diff = (record["desfechos"] or {}).get("diff")
    if not isinstance(diff, str) or not diff or _sha(diff) != record["diff_sha256"]:
        raise ValueError("Falha de integridade: o diff registrado diverge do sha256 validado.")
    return record, diff


def _existing_in_head(root: Path, files: list[str]) -> list[str]:
    if not files:
        return []
    result = _git(root, ["ls-tree", "-r", "-z", "--name-only", "HEAD", "--", *files])
    if result.code != 0 or result.timed_out:
        raise ValueError("Não foi possível listar os arquivos tocados em HEAD. Nada foi aplicado.")
    return [c for c in result.output.split("\0") if c]


def _eol_mode(root: Path, existing: list[str]) -> list[str]:
    """A CRLF worktree with an LF index needs explicit autocrlf when system Git settings are ignored."""
    if not existing:
        return []
    result = _git(root, ["ls-files", "--eol", "-z", "--", *existing])
    if result.code != 0 or result.timed_out:
        raise ValueError("Não foi possível ler os fins de linha dos arquivos tocados. Nada foi aplicado.")
    eols = [entry.split("\t", 1)[0].split()[:2] for entry in result.output.split("\0") if entry]
    crlf = [w == "w/crlf" for _, w in eols]
    if not any(crlf):
        return []
    if not all(crlf):
        raise ValueError("Arquivos tocados misturam CRLF e LF na árvore; nada foi aplicado.")
    return ["-c", "core.autocrlf=true"] if all(i == "i/lf" for i, _ in eols) else []


def _check_tree(root: Path, extra: list[str], files: list[str], existing: list[str]) -> None:
    if existing:
        clean = _git(root, [*extra, "diff", "--quiet", "HEAD", "--", *existing])
        if clean.code == 1:
            raise ValueError("Arquivos tocados pelo patch têm alterações locais; faça commit ou stash antes. "
                             "Nada foi aplicado.")
        if clean.code != 0 or clean.timed_out:
            raise ValueError("Não foi possível conferir alterações locais nos arquivos tocados. Nada foi aplicado.")
    if any((root / c).exists() for c in files if c not in existing):
        raise ValueError("Arquivos novos do patch já existem na árvore; mova-os ou remova-os antes. "
                         "Nada foi aplicado.")


def apply(data_dir: Path, repo: Path, patch_id: str, *, verification: dict | None = None) -> dict:
    """Apply to the working tree and record APLICADO. Leave the index and commit history unchanged."""
    with audit_lock(data_dir):
        record, diff = validated_diff(data_dir, patch_id)
        root = repository_root(repo)
        if _head(root) != record["commit_base"]:
            raise ValueError("O HEAD mudou desde a validação. Revalide com /implementar antes de aplicar.")
        files = list(record["arquivos"])
        existing = _existing_in_head(root, files)
        extra = _eol_mode(root, existing)
        _check_tree(root, extra, files, existing)
        data = diff.encode("utf-8")
        for args in (["apply", "--check", "-"], ["apply", "-"]):
            done = _git(root, [*extra, *args], data)
            if done.code != 0 or done.timed_out:
                raise ValueError("git apply recusou o patch na árvore de trabalho: " + done.output[-500:].strip())
        try:
            fields = ({"outcomes": {**(record["desfechos"] or {}), **verification}}
                      if verification else {})
            record = transition_patch(data_dir, patch_id, "APLICADO", expected_state="VALIDADO", **fields)
        except BaseException as exc:
            if _git(root, [*extra, "apply", "-R", "-"], data).code != 0:
                exc.add_note("A aplicação não pôde ser desfeita automaticamente; revise com git diff.")
            raise
        if record is None:
            if _git(root, [*extra, "apply", "-R", "-"], data).code != 0:
                raise ValueError("O estado do patch mudou durante a aplicação e desfazê-la falhou; revise com git diff.")
            raise ValueError("O estado do patch mudou durante a aplicação; a aplicação foi desfeita.")
        return record


def discard(data_dir: Path, patch_id: str) -> dict:
    with audit_lock(data_dir):
        record = transition_patch(data_dir, patch_id, "DESCARTADO", expected_state="VALIDADO")
        if record is None:
            state = patch_record(data_dir, patch_id)["estado"]
            raise ValueError(f"Só patches VALIDADO podem ser descartados; este está {state}.")
    return record
