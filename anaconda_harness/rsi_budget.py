"""Validate RSI limits and account for individual provider attempts."""
from dataclasses import dataclass, field
from decimal import Decimal
import math

from .provider_usage import CACHE_CREATION, CACHE_READ, ESTIMATED_COST, INPUT, OUTPUT, TOTAL, token_counts


def _amount(value) -> bool:
    try:
        return type(value) in (int, float) and value >= 0 and math.isfinite(value)
    except OverflowError:
        return False


def _count(value) -> bool:
    return type(value) is int and _amount(value)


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
    return float(Decimal(tokens) * Decimal(str(usd_per_mtok)) / 1_000_000)


def spending(reply, provider: str, usd_per_mtok: float, *,
             estimated_input: int = 0, max_output: int = 0) -> tuple[int, float, str]:
    """Keep complete counts exact. Only completed calls supply estimates for missing counters."""
    usage = getattr(reply, "usage", None)
    valid = {k: v for k, v in usage.items() if _count(v)} if isinstance(usage, dict) else {}
    total = token_counts(valid, provider)[TOTAL]
    if total is not None:
        tokens = total
    else:
        # Claude bills cache reads and writes separately. Codex includes cached tokens in its input.
        if provider in ("claude-code", "claude-code-cli"):
            inputs = sum(valid.get(field, 0) for field in (INPUT, CACHE_READ, CACHE_CREATION))
        else:
            inputs = max(valid.get(INPUT, 0), valid.get(CACHE_READ, 0))
        tokens = max(estimated_input, inputs) + max(max_output, valid.get(OUTPUT, 0))
    execution = getattr(reply, "execution", None)
    receipt = execution.get(ESTIMATED_COST) if isinstance(execution, dict) else None
    if _amount(receipt):
        return tokens, float(receipt), "recibo"
    return tokens, estimated_cost(tokens, usd_per_mtok), "estimativa_tarifa" if total is not None else "estimativa_bytes_4"
