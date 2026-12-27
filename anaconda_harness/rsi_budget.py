"""Validate RSI limits and account for individual provider attempts."""
from dataclasses import dataclass, field
from fractions import Fraction
import math

from .provider_usage import CACHE_CREATION, CACHE_READ, ESTIMATED_COST, INPUT, OUTPUT, TOTAL, TOTAL_INPUT, token_counts


def _amount(value) -> bool:
    try:
        return type(value) in (int, float) and value >= 0 and math.isfinite(value)
    except OverflowError:
        return False


def _count(value) -> bool:
    return type(value) is int and _amount(value)


PROMPT_BUDGET_ERROR = "Use an A/B prompt budget from 1 to 2147483647 bytes."


def valid_prompt_budget(value) -> bool:
    """A positive UTF-8 prompt limit, independent of the provider's token allowance."""
    # Stay within ten digits so the CLI never mistakes a limit for a private identifier.
    return type(value) is int and 0 < value < 2**31


def validate_spending(tokens: int, cost: float) -> None:
    if not _count(tokens) or not _amount(cost):
        raise ValueError("O consumo exige tokens inteiros e custo finito, ambos não negativos.")


def validate_estimates(max_output: int, usd_per_mtok: float) -> None:
    if not (_count(max_output) and max_output > 0 and _amount(usd_per_mtok) and usd_per_mtok > 0):
        raise ValueError("--max-output and --usd-per-mtok must be positive and finite. Nothing was sent.")


@dataclass(frozen=True)
class Budget:
    max_cycles: int
    max_tokens: int
    max_cost_usd: float
    timeout_s: float

    def to_record(self) -> dict:
        """Preserve the journal format used by existing installations."""
        return {"max_ciclos": self.max_cycles, "max_tokens": self.max_tokens,
                "max_custo_usd": self.max_cost_usd, "prazo_s": self.timeout_s}

    def __post_init__(self):
        counts = (self.max_cycles, self.max_tokens)
        amounts = (self.max_cost_usd, self.timeout_s)
        if not all(_count(n) and n > 0 for n in counts) or not all(_amount(n) and n > 0 for n in amounts):
            raise ValueError("O orçamento exige ciclos, tokens, custo e prazo positivos e finitos.")

    def projection(self, reserve_tokens: int, reserve_cost_usd: float) -> dict:
        """Project the reserved cycles that fit, and the limits on the next one."""
        validate_spending(reserve_tokens, reserve_cost_usd)
        reserve_cost = Fraction(str(reserve_cost_usd))
        max_cost = Fraction(str(self.max_cost_usd))
        cycles = self.max_cycles
        if reserve_tokens:
            cycles = min(cycles, self.max_tokens // reserve_tokens)
        if reserve_cost:
            cycles = min(cycles, max_cost // reserve_cost)

        limits = []
        if cycles < self.max_cycles:
            if (cycles + 1) * reserve_tokens > self.max_tokens:
                limits.append("max_tokens_previsto")
            if (cycles + 1) * reserve_cost > max_cost:
                limits.append("max_custo_previsto")
        return {"cycles": cycles, "tokens": cycles * reserve_tokens,
                "cost_usd": float(cycles * reserve_cost), "limits": limits}


@dataclass(frozen=True)
class Proposal:
    diff: str = field(repr=False)
    tokens: int = 0
    cost_usd: float = 0.0
    source: str = field(default="recibo", repr=False)  # recibo | estimativa_tarifa | estimativa_bytes_4
    withheld: bool = field(default=False, kw_only=True)

    def __post_init__(self):
        validate_spending(self.tokens, self.cost_usd)


def estimated_cost(tokens: int, usd_per_mtok: float) -> float:
    """Round once, so that a reservation equal to the configured ceiling fits."""
    return float(tokens * Fraction(str(usd_per_mtok)) / 1_000_000)


def spending(reply, provider: str, usd_per_mtok: float, *,
             estimated_input: int = 0, max_output: int = 0) -> tuple[int, float, str]:
    """Keep complete counts exact. Only completed calls supply estimates for missing counters."""
    usage = getattr(reply, "usage", None)
    valid = {k: v for k, v in usage.items() if _count(v)} if isinstance(usage, dict) else {}
    execution = getattr(reply, "execution", None)
    partial = isinstance(execution, dict) and execution.get("usage_source") == "assistant_message"
    total = None if partial else token_counts(valid, provider)[TOTAL]
    # Included counters set lower bounds even when the provider omits or understates the enclosing total.
    if provider in ("claude-code", "claude-code-cli"):
        inputs = sum(valid.get(field, 0) for field in (INPUT, CACHE_READ, CACHE_CREATION))
    else:
        inputs = max(valid.get(field, 0) for field in (INPUT, CACHE_READ, "cache_write_input_tokens"))
    inputs = max(inputs, valid.get(TOTAL_INPUT, 0))
    outputs = max(valid.get(OUTPUT, 0), valid.get("reasoning_output_tokens", 0))
    if total is None:
        inputs, outputs = max(estimated_input, inputs), max(max_output, outputs)
    tokens = max(inputs + outputs, valid.get(TOTAL, 0))
    receipt = execution.get(ESTIMATED_COST) if isinstance(execution, dict) else None
    if _amount(receipt):
        return tokens, float(receipt), "recibo"
    return tokens, estimated_cost(tokens, usd_per_mtok), "estimativa_tarifa" if total is not None else "estimativa_bytes_4"
