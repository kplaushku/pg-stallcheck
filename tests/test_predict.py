import pytest

from pg_stallcheck.errors import StallcheckError
from pg_stallcheck.predict import NOISE_MS, Scale


def test_extrapolation_is_at_most_twenty_times():
    assert Scale.choose({"orders": 50_000_000, "customers": 9}, None).large == 1 / 20
    assert Scale.choose({"orders": 5_000_000}, None).rows({"orders": 5_000_000}) == (
        {"orders": 50_000},
        {"orders": 250_000},
    )


def test_small_tables_are_measured_at_production_size():
    scale = Scale.choose({"orders": 100_000}, None)
    assert scale.rows({"orders": 100_000}) == ({"orders": 20_000}, {"orders": 100_000})
    assert scale.predict(10, 50) == 50
    assert scale.resolution_ms == NOISE_MS


def test_tables_shrink_by_the_same_fraction():
    production = {"orders": 10_000_000, "customers": 1_000_000, "tags": 300, "countries": 7}
    small, large = Scale.choose(production, 1_000_000).rows(production)
    assert small == {"orders": 200_000, "customers": 20_000, "tags": 200, "countries": 7}
    assert large == {"orders": 1_000_000, "customers": 100_000, "tags": 300, "countries": 7}


def test_linear_prediction():
    scale = Scale(0.05)
    assert scale.predict(10, 50) == pytest.approx(1000)
    assert scale.predict(30, 50) == pytest.approx(50 + 20 / 0.04 * 0.95)


def test_prediction_never_shrinks():
    assert Scale(0.05).predict(8, 3) == 8


def test_budget_below_the_resolution_is_refused():
    production = {"orders": 5_000_000}
    scale = Scale.choose(production, None)
    assert scale.resolution_ms == pytest.approx(118.75)
    scale.check_budget(119, production)
    with pytest.raises(
        StallcheckError, match=r"only good to 119 ms, coarser than the budget of 50 ms\. Use --rows 555_556"
    ):
        scale.check_budget(50, production)
    Scale.choose(production, 555_556).check_budget(50, production)
