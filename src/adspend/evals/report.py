"""The eval report: pass rates with their uncertainty, broken down, and every failure in full.

A rate comes with its 95% Wilson interval, because 19 passes of 20 fit a true rate anywhere from
76% to 99%: a difference smaller than the intervals is not an improvement. With several trials a
case counts as passed only when every trial passed, which is what a person asking twice sees.
"""

import statistics
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date

from adspend.evals.cases import Case
from adspend.evals.runner import Trial


@dataclass(frozen=True, slots=True)
class Run:
    """What the trials were run with, for the report's heading."""

    model: str
    prompt_version: str
    as_of: date
    split: str
    trials: int


def wilson(passed: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """The 95% Wilson score interval of a pass rate."""
    if total == 0:
        return 0.0, 1.0
    p = passed / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    half = z * ((p * (1 - p) / total + z * z / (4 * total * total)) ** 0.5) / denominator
    # Rounding can land a hair outside 0..1.
    return max(0.0, centre - half), min(1.0, centre + half)


def rate(passed: int, total: int) -> str:
    low, high = wilson(passed, total)
    share = passed / total if total else 0.0
    return f"{passed} of {total}, {share:.1%} (95% interval {low:.1%} to {high:.1%})"


def report(run: Run, cases: Sequence[Case], trials: Sequence[Trial]) -> str:
    by_case = {case.id: case for case in cases}
    kept = [trial for trial in trials if trial.case in by_case]
    lines = [
        f"# Assistant eval, {run.split} split",
        "",
        f"Model {run.model}, prompt {run.prompt_version}, warehouse as of {run.as_of}, "
        f"{run.trials} trial{'s' if run.trials != 1 else ''} per case.",
        "",
        f"**Trials passed: {rate(sum(t.passed for t in kept), len(kept))}.**",
    ]
    if run.trials > 1:
        every = _every_trial(kept)
        lines.append(f"Cases that passed every trial: {rate(sum(every.values()), len(every))}.")
    lines += _table("Category", kept, lambda t: by_case[t.case].category.value)
    lines += _table("Language", kept, lambda t: by_case[t.case].lang)
    lines += _table("Origin", kept, lambda t: by_case[t.case].origin)
    lines += _costs(kept)
    lines += _unsupported(kept)
    lines += _failures(kept, by_case)
    return "\n".join(lines) + "\n"


def _every_trial(trials: Sequence[Trial]) -> dict[str, bool]:
    every: dict[str, bool] = {}
    for trial in trials:
        every[trial.case] = every.get(trial.case, True) and trial.passed
    return every


def _table(title: str, trials: Sequence[Trial], key: Callable[[Trial], str]) -> list[str]:
    groups: dict[str, list[Trial]] = defaultdict(list)
    for trial in trials:
        groups[key(trial)].append(trial)
    lines = ["", f"## By {title.lower()}", "", f"| {title} | Passed | Rate | 95% interval |"]
    lines.append("|---|---|---|---|")
    for name in sorted(groups):
        group = groups[name]
        passed = sum(trial.passed for trial in group)
        low, high = wilson(passed, len(group))
        lines.append(
            f"| {name} | {passed} of {len(group)} | {passed / len(group):.0%} "
            f"| {low:.0%} to {high:.0%} |"
        )
    return lines


def _costs(trials: Sequence[Trial]) -> list[str]:
    answered = [trial for trial in trials if not trial.error]
    if not answered:
        return []
    seconds = sorted(trial.ms / 1000 for trial in answered)
    calls = [trial.model_calls for trial in answered]
    tokens = [trial.input_tokens + trial.output_tokens for trial in answered]
    return [
        "",
        "## What a question took",
        "",
        f"- Time: median {statistics.median(seconds):.1f} s, slowest {seconds[-1]:.1f} s.",
        f"- Model calls: median {statistics.median(calls):g}, most {max(calls)}.",
        f"- Tokens in and out: median {statistics.median(tokens):,.0f}, "
        f"in all {sum(tokens):,} ({sum(t.thinking_tokens for t in answered):,} of them thinking).",
    ]


def _unsupported(trials: Sequence[Trial]) -> list[str]:
    flagged = [trial for trial in trials if trial.unsupported]
    lines = [
        "",
        "## Figures not found in the tool results",
        "",
        f"{len(flagged)} of {len(trials)} answers state a figure that is neither in what the "
        "tools returned nor simple arithmetic on two of its numbers.",
    ]
    lines += [f"- {t.case} #{t.trial}: {', '.join(t.unsupported)}" for t in flagged]
    return lines


def _failures(trials: Sequence[Trial], cases: dict[str, Case]) -> list[str]:
    failed = [trial for trial in trials if not trial.passed]
    lines = ["", "## Failures", ""]
    if not failed:
        return [*lines, "None."]
    for trial in failed:
        case = cases[trial.case]
        tools = ", ".join(
            f"{tool['name']}{'' if tool.get('ok') else ' (error)'}" for tool in trial.tools
        )
        lines += [
            f"### {case.id} #{trial.trial} ({case.category.value}, {case.lang})",
            "",
            f"- Question: {case.question}",
            f"- Expected: {case.status.value}; got: {trial.status}",
            f"- Checks failed: {'; '.join(trial.failures)}",
            f"- Tools: {tools or 'none'}",
            "",
            *(f"> {line}" for line in (trial.text or trial.error or "(no reply)").splitlines()),
            "",
        ]
    return lines
