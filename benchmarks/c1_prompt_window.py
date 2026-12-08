"""Local prompt-window measurements; execute only in a .tmp-c1-* sandbox."""
import cProfile
import json
import os
from pathlib import Path
import random
import statistics
import time
from types import SimpleNamespace

from anaconda_harness import conversation
from anaconda_harness.conversation import ChatSettings, Conversation, Prompt, _messages


def oracle(system, sources, history, question, budget):
    prefix = [system, *([sources.text] if sources else [])]
    for cut in range(len(history) + 1):
        messages = []
        for user, assistant in history[cut:]:
            messages += [{"role": "user", "content": user}, {"role": "assistant", "content": assistant}]
        messages += [{"role": "user", "content": question}]
        text = "\n".join([*prefix, *(json.dumps(message, ensure_ascii=False, separators=(",", ":")) for message in messages)])
        size = len(text.encode("utf-8"))
        if size <= budget:
            return history[cut:], text, messages, size
    return None


def baseline(system, sources, history, question, budget):
    history = history.copy()
    while True:
        prompt = Prompt(system, sources, _messages(history, question))
        size = prompt.size()
        if size <= budget:
            return history, prompt.text, prompt.messages, size
        if not history:
            return None
        history.pop(0)


def reuse_serialized(system, sources, history, question, budget):
    history = history.copy()
    prompt = Prompt(system, sources, _messages(history, question))
    size = prompt.size()
    if size > budget:
        prefix, *lines = prompt.text.rsplit("\n", len(prompt.messages))
        dropped = 0
        while history and size > budget:
            size -= sum(len(line.encode("utf-8")) + 1 for line in lines[dropped:dropped + 2])
            dropped += 2
            history.pop(0)
        if size > budget:
            return None
        prompt.messages = prompt.messages[dropped:]
        prompt.text = "\n".join([prefix, *lines[dropped:]])
    return history, prompt.text, prompt.messages, size


def measurements(values):
    return {"median_ms": statistics.median(values), "min_ms": min(values), "max_ms": max(values)}


def main():
    if not Path.cwd().name.startswith(".tmp-c1-"):
        raise ValueError("Execute esta sonda em um sandbox .tmp-c1-.")
    rng = random.Random(8012)
    system = ChatSettings().instructions
    question = 'Rever ônus no módulo? "total"'
    variants = {"baseline": baseline, "reuse_serialized": reuse_serialized}
    atoms = ["ótimo", "🌱", 't"b', "\n", "\\", "计算", " x ", "🔎", "\t", "{valor}"]
    boundaries = 0
    for sample in range(160):
        history = [("".join(rng.choices(atoms, k=rng.randrange(100))),
                    "".join(rng.choices(atoms, k=rng.randrange(100)))) for _ in range(rng.randrange(9))]
        sources = SimpleNamespace(text='Fontes Git em JSON\n{"src/a.py":"linha 1\\n🌱"}\n') if sample % 2 else None
        exact = oracle(system, sources, history[rng.randrange(len(history) + 1):], question, 2**63)[-1]
        for delta in (-1, 0, 1):
            expected = oracle(system, sources, history, question, exact + delta)
            for variant in variants.values():
                assert variant(system, sources, history, question, exact + delta) == expected
            boundaries += 1
    results = {}
    original_submit = Prompt.submit
    Prompt.submit = lambda self, *args, **kwargs: ("Resposta local.", {"cached_input_tokens": 0}, {})
    try:
        for name, count, units, keep in (("empty", 0, 1, 0), ("short_fit", 3, 8, 3), ("all_fit", 8, 250, 8),
                                         ("evict_one", 8, 250, 7), ("evict_half", 8, 250, 4), ("evict_all", 8, 550, 0)):
            history = [(f"Questão {i} " + "valor líquido. " * units,
                        f"Resposta {i} " + "texto para o cálculo. " * units) for i in range(count)]
            budget = oracle(system, None, history[count - keep:], question, 2**63)[-1]
            expected = oracle(system, None, history, question, budget)
            settings = ChatSettings(budget=budget)

            def ask():
                chat = Conversation(history=history.copy(), binding=(settings, None))
                result = chat.ask(question, settings)
                assert result["prompt_bytes"] == expected[-1]
                assert chat.history == [*expected[0], (question, "Resposta local.")][-conversation.MAX_PAIRS:]
                return result["prompt_bytes"]

            runs = {**{key: [] for key in variants}, "ask_stub": []}
            for variant in variants.values():
                assert variant(system, None, history, question, budget) == expected
            ask()
            for _ in range(7):
                order = list(runs)
                rng.shuffle(order)
                for key in order:
                    tick = time.perf_counter_ns()
                    for _ in range(5):
                        if key == "ask_stub":
                            output = ask()
                        else:
                            output = variants[key](system, None, history, question, budget)
                    elapsed = (time.perf_counter_ns() - tick) / 5e6
                    runs[key].append(elapsed)
                    assert output == (expected[-1] if key == "ask_stub" else expected)
            calls = 0
            original_json = conversation._json

            def counted_json(value):
                nonlocal calls
                calls += 1
                return original_json(value)

            conversation._json = counted_json
            try:
                ask()
            finally:
                conversation._json = original_json
            results[name] = {"retained_pairs": keep, "wire_bytes": expected[-1], "ask_json_calls": calls,
                             "timings": {key: measurements(values) for key, values in runs.items()}}
            if name == "evict_all":
                profiler = cProfile.Profile()
                profiler.runcall(baseline, system, None, history, question, budget)
                profile = [{"function": code.co_name, "calls": entry.callcount, "total_ms": entry.totaltime * 1000}
                           for entry in profiler.getstats() if hasattr((code := entry.code), "co_name")
                           and code.co_name in {"_json", "dumps", "iterencode", "text", "size"}]
    finally:
        Prompt.submit = original_submit
    return {"equivalent_utf8_boundaries": boundaries, "rounds_per_shape": 7, "calls_per_round": 5,
            "logical_cpus": os.cpu_count(), "fixtures": results, "untimed_profile_evict_all": profile,
            "provider_calls": 0, "errors": 0}


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False, sort_keys=True))
