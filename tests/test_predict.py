import pytest

from pg_stallcheck.errors import StallcheckError
from pg_stallcheck.predict import NOISE_MS, Scale


def test_production_is_at_most_twenty_times_the_larger_size():
    assert Scale.choose({"orders": 50_000_000, "customers": 9}, None).large == 1 / 20
    assert Scale.choose({"orders": 5_000_000}, None).rows({"orders": 5_000_000}) == (
        {"orders": 50_000},
        {"orders": 250_000},
    )


def test_a_table_that_fits_is_measured_at_production_size():
    scale = Scale.choose({"orders": 100_000}, None)
    assert scale.rows({"orders": 100_000}) == ({"orders": 20_000}, {"orders": 100_000})
    assert scale.predict(10, 50) == 50
    assert scale.resolution_ms == NOISE_MS


def test_every_table_shrinks_by_the_same_fraction_except_small_ones():
    production = {"orders": 10_000_000, "customers": 1_000_000, "tags": 300, "countries": 7}
    small, large = Scale.choose(production, 1_000_000).rows(production)
    assert small == {"orders": 200_000, "customers": 20_000, "tags": 200, "countries": 7}
    assert large == {"orders": 1_000_000, "customers": 100_000, "tags": 300, "countries": 7}


def test_the_line_through_both_waits_is_extended_to_production():
    scale = Scale(0.05)
    assert scale.predict(10, 50) == pytest.approx(1000)
    assert scale.predict(30, 50) == pytest.approx(50 + 20 / 0.04 * 0.95)


def test_a_wait_that_does_not_grow_is_never_predicted_to_shrink():
    assert Scale(0.05).predict(8, 3) == 8


def test_a_budget_finer_than_the_noise_is_refused_with_the_size_that_would_do():
    production = {"orders": 5_000_000}
    scale = Scale.choose(production, None)
    assert scale.resolution_ms == pytest.approx(118.75)
    scale.check_budget(119, production)
    with pytest.raises(
        StallcheckError, match=r"only good to 119 ms, coarser than the budget of 50 ms\. Use --rows 555_556"
    ):
        scale.check_budget(50, production)
    Scale.choose(production, 555_556).check_budget(50, production)
