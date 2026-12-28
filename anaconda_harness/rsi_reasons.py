"""Fixed RSI messages and the public decision codes shared by live and recorded cycles."""

# Rejection reasons enter the next request. Keep them fixed and independent of candidate output.
SCALE_CHANGED = "régua do avaliador alterada pelo candidato (braços de referência divergiram)"
PROMPT_BUDGET_MISMATCH = "The evaluator did not confirm the requested A/B prompt budget."
UNSTABLE_MEASUREMENT = "Repeated A/B measurements of the same revision disagree."
EVALUATOR_FAILED = "avaliador falhou no candidato"
METRICS_INCONSISTENT = "métricas do candidato incoerentes com os casos (agregados ou faixas)"
OUTSIDE_WORKTREE = "avaliador recusou o candidato: anaconda_harness fora do worktree ou código reservado"
SUITE_FAILED = "suíte reprovada no worktree descartável"
COMPLETE_CASE_LOST = "o candidato perdeu um caso que estava completo na base"
NEW_CASE_FAILURE = "o candidato introduziu uma falha em um caso que não falhava na base"
CASE_RECALL_LOST = "o candidato reduziu o recall essencial de um caso da base"
CASE_PRECISION_LOST = "o candidato reduziu a precisão de um caso da base"
CASE_RELEVANT_RECALL_LOST = "o candidato reduziu o recall das linhas relevantes de um caso da base"
NEW_TEST_REQUIRED = "a prova RED/GREEN exige um arquivo de teste pytest novo em tests/"
RED_UNPROVEN = "os testes novos não comprovaram uma falha na base (sem RED)"
GREEN_UNPROVEN = "os testes novos não comprovaram sucesso no candidato (sem GREEN)"
TEST_CASES_CHANGED = "os casos ou parâmetros dos testes novos mudaram entre RED e GREEN"
REVIEW_REJECTED = "execução do patch recusada na revisão humana do diff"
TIME_EXPIRED = "prazo do RSI esgotado antes de concluir a validação"
CASE_COUNT_CHANGED = "número de casos mudou"
MORE_FAILURES = "falhas do braço aumentaram"
FEWER_COMPLETE = "completos piorou"
LOWER_RECALL = "recall essencial piorou"
LOWER_PRECISION = "precisão média piorou"
NO_IMPROVEMENT = "sem melhora estrita em (completos, recall essencial, precisão, -bytes)"


REJECTION_CODES = {
    NEW_TEST_REQUIRED: "new_test_required", RED_UNPROVEN: "red_unproven",
    GREEN_UNPROVEN: "green_unproven", TEST_CASES_CHANGED: "test_cases_changed",
    SUITE_FAILED: "suite_failed", SCALE_CHANGED: "scale_changed", EVALUATOR_FAILED: "evaluator_failed",
    PROMPT_BUDGET_MISMATCH: "budget_mismatch",
    UNSTABLE_MEASUREMENT: "unstable_measurement",
    METRICS_INCONSISTENT: "inconsistent_metrics", OUTSIDE_WORKTREE: "outside_worktree",
    COMPLETE_CASE_LOST: "complete_case_lost", NEW_CASE_FAILURE: "new_case_failure",
    CASE_RECALL_LOST: "case_recall_lost", CASE_PRECISION_LOST: "case_precision_lost",
    CASE_RELEVANT_RECALL_LOST: "case_relevant_recall_lost",
    REVIEW_REJECTED: "review_rejected", TIME_EXPIRED: "deadline",
    CASE_COUNT_CHANGED: "guard_rejected", MORE_FAILURES: "guard_rejected", FEWER_COMPLETE: "guard_rejected",
    LOWER_RECALL: "guard_rejected", LOWER_PRECISION: "guard_rejected", NO_IMPROVEMENT: "guard_rejected",
}
