"""Shared semantics for the counters and estimated cost in provider receipts."""

INPUT = "input_tokens"
OUTPUT = "output_tokens"
CACHE_READ = "cached_input_tokens"
CACHE_CREATION = "cache_creation_input_tokens"
TOTAL_INPUT = "total_input_tokens"
TOTAL = "total_tokens"
ESTIMATED_COST = "estimated_cost_usd"
RAW_TOKENS = (INPUT, OUTPUT, CACHE_READ, CACHE_CREATION)
TOKEN_FIELDS = (*RAW_TOKENS, TOTAL_INPUT, TOTAL)


def token_counts(usage, provider):
    counts = {field: (usage or {}).get(field) for field in RAW_TOKENS}
    input_fields = (INPUT,)
    if provider in ("claude-code", "claude-code-cli"):
        input_fields = (INPUT, CACHE_READ, CACHE_CREATION)
    elif provider not in ("codex", "codex-exec"):
        input_fields = ()
    inputs = [counts[field] for field in input_fields]
    total_input = sum(inputs) if inputs and None not in inputs else None
    output = counts[OUTPUT]
    return {**counts, TOTAL_INPUT: total_input,
            TOTAL: total_input + output if total_input is not None and output is not None else None}


def cost_sum(values):
    """Use the decimal values in the receipts until the final JSON number is needed."""
    from fractions import Fraction

    return sum(Fraction(str(value)) for value in values)


def measurement_totals(values, expected, *, count_key, partial=False, decimal_cost=False):
    observed = [value for value in values if value is not None]
    total = None
    if observed:
        total = float(cost_sum(observed)) if decimal_cost else sum(observed)
    return {count_key: len(observed), "observed_sum": total,
            "total": total if len(observed) == expected and not partial else None}
