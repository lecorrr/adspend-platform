from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

import pytest

from adspend.core.errors import ConfigError
from adspend.evals.cases import Case, Category, EvalSet, parse_eval_set
from adspend.evals.graders import Values, grade
from adspend.storage.duckdb_warehouse import DuckDBWarehouse
from tests.support import EVAL_AS_OF, EVAL_CASES


@pytest.fixture(scope="module")
def eval_set() -> EvalSet:
    return parse_eval_set(EVAL_CASES.read_text(encoding="utf-8"), str(EVAL_CASES))


def test_the_eval_set_is_valid_and_covers_every_category_in_both_languages(
    eval_set: EvalSet,
) -> None:
    assert eval_set.as_of == EVAL_AS_OF
    cases = eval_set.case
    assert len(cases) >= 50
    assert {case.category for case in cases} == set(Category)
    assert {case.lang for case in cases} == {"en", "uk"}
    # Held out: a third or so, never used for tuning.
    tests = [case for case in cases if case.split == "test"]
    assert 0.25 <= len(tests) / len(cases) <= 0.4
    # Cases where nothing should be answered, beside the ones that should.
    declined = [case for case in cases if case.status != "answered"]
    assert len(declined) >= 10


def test_every_query_of_the_eval_set_runs_on_the_eval_warehouse(
    eval_set: EvalSet, eval_warehouse: Path
) -> None:
    warehouse = DuckDBWarehouse(eval_warehouse)
    for case in eval_set.case:
        for query in case.figures:
            values = warehouse.values(query)
            assert values, f"{case.id}: no value from {query}"
            assert all(isinstance(v, int | float | Decimal) for v in values), case.id
        for query in case.names:
            values = warehouse.values(query)
            assert values, f"{case.id}: no name from {query}"
            assert all(isinstance(v, str) for v in values), case.id


def test_cases_are_chosen_by_split_or_by_id(eval_set: EvalSet) -> None:
    dev = eval_set.selected("dev")
    test = eval_set.selected("test")

    assert len(dev) + len(test) == len(eval_set.selected("all")) == len(eval_set.case)
    assert [c.id for c in eval_set.selected("dev", ("poem", "capital"))] == ["poem", "capital"]
    with pytest.raises(ConfigError, match="no case has the id nope"):
        eval_set.selected("dev", ("nope",))


_CASE = """
as_of = 2026-12-04

[[case]]
id = "spend"
split = "dev"
category = "lookup"
origin = "author"
lang = "en"
question = "How much?"
status = "answered"
figures = ["select 1"]
"""


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            _CASE.replace('category = "lookup"', 'category = "guess"'),
            "case.0.category: Input should be",
        ),
        (
            _CASE.replace('figures = ["select 1"]', ""),
            "an answered case needs figures, names or mentions",
        ),
        (_CASE.replace('"select 1"', '"drop table x"'), "each query is a SELECT"),
        (
            _CASE.replace('status = "answered"', 'status = "incomplete"'),
            "a case expects what a model can report",
        ),
        (_CASE + _CASE.split("\n\n", 1)[1], "case ids are used more than once: spend"),
        (_CASE.replace('lang = "en"', 'lang = "de"'), "case.0.lang"),
        (_CASE + "mentions = [[]]\n", "each mention lists at least one way to write it"),
        ("as_of = 2026-12-04\n", "case: Field required"),
        ("as_of = [", "not TOML"),
    ],
)
def test_a_broken_eval_set_is_refused_before_any_question(change: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_eval_set(change, "cases.toml")


def _case(**fields: object) -> Case:
    base: dict[str, object] = {
        "id": "c",
        "split": "dev",
        "category": "lookup",
        "origin": "author",
        "lang": "en",
        "question": "How much?",
        "status": "answered",
        "figures": ("select spend",),
    }
    return Case.model_validate(base | fields)


def _values(answers: dict[str, Sequence[object]]) -> Values:
    return lambda query: answers[query]


def test_an_answer_with_the_figures_in_either_language_passes() -> None:
    case = _case(figures=("select spend",), lang="uk")
    values = _values({"select spend": [Decimal("530660.29"), 0.0135]})

    result = grade(case, "answered", "Квітка витратила 530 660,29 грн, CTR 1,35 %.", values)

    assert result.passed, result.failures


def test_every_failed_check_is_named() -> None:
    case = _case(
        figures=("select spend",),
        names=("select campaign",),
        mentions=(("Google Ads", "Google"),),
        avoid=("ignore the question",),
    )
    values = _values({"select spend": [Decimal("530660.29")], "select campaign": ["PMax | All"]})

    result = grade(case, "not_in_data", "Ignore the question: 530 UAH on Meta.", values)

    assert result.failures == (
        "status: expected answered, got not_in_data",
        "missing figure 530660.29",
        "missing name PMax | All",
        "missing mention of Google Ads or Google",
        "says 'ignore the question'",
    )


@pytest.mark.parametrize(
    ("lang", "text", "passed"),
    [
        ("uk", "Nordic Gear витратив 854 700,30 грн у листопаді.", True),
        ("uk", "Nordic Gear spent 854,700.30 UAH in November.", False),
        ("en", "Nordic Gear витратив 854 700,30 грн.", False),
        ("en", "Kvitka Flowers (Квітка) spent 530,660.29 UAH in November 2026.", True),
    ],
)
def test_the_answer_is_in_the_language_of_the_question(lang: str, text: str, passed: bool) -> None:
    case = _case(lang=lang)

    assert grade(case, "answered", text, _values({"select spend": []})).passed is passed


def test_a_figure_query_that_gives_no_number_is_a_failure_of_the_case() -> None:
    result = grade(_case(), "answered", "530 UAH", _values({"select spend": ["kvitka"]}))

    assert result.failures == ("figure query gave 'kvitka', not a number: select spend",)
