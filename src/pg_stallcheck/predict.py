from dataclasses import dataclass

from .errors import StallcheckError

ROWS = 250_000
EXTENSION = 20
RATIO = 5
NOISE_MS = 5


@dataclass(frozen=True)
class Scale:
    large: float

    @classmethod
    def choose(cls, production: dict[str, int], rows: int | None) -> "Scale":
        largest = max(production.values())
        return cls(min(1.0, (rows or max(ROWS, largest / EXTENSION)) / largest))

    @property
    def small(self) -> float:
        return self.large / RATIO

    def rows(self, production: dict[str, int]) -> tuple[dict[str, int], dict[str, int]]:
        small = {table: min(count, max(200, round(count * self.small))) for table, count in production.items()}
        large = {table: min(count, max(1000, round(count * self.large))) for table, count in production.items()}
        return small, large

    @property
    def resolution_ms(self) -> float:
        return max(NOISE_MS, NOISE_MS * (1 - self.large) / (self.large - self.small))

    def predict(self, small_ms: float, large_ms: float) -> float:
        growth = max(0.0, large_ms - small_ms) / (self.large - self.small)
        return max(small_ms, large_ms) + growth * (1 - self.large)

    def check_budget(self, budget_ms: float, production: dict[str, int]) -> None:
        if self.resolution_ms <= budget_ms:
            return
        needed = NOISE_MS / (NOISE_MS + budget_ms * (1 - 1 / RATIO)) * max(production.values())
        raise StallcheckError(
            f"at these sizes a prediction is only good to {self.resolution_ms:.0f} ms, coarser than the budget of "
            f"{budget_ms:g} ms. Use --rows {round(needed + 0.5):_} or more."
        )
