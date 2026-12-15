"""Token pricing and cost calculation.

Prices are illustrative and live in ``data/pricing.json``. Real costs come from
the provider's usage numbers; the scripted provider reports estimates.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ModelPrice:
    input_per_million: float
    output_per_million: float

    def cost(self, prompt_tokens: int, completion_tokens: int) -> float:
        return (
            prompt_tokens * self.input_per_million
            + completion_tokens * self.output_per_million
        ) / 1_000_000


class PriceTable:
    def __init__(self, prices: dict[str, ModelPrice]) -> None:
        self._prices = prices

    @classmethod
    def from_file(cls, path: Path) -> "PriceTable":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        models = {
            name: ModelPrice(
                input_per_million=float(row["input"]),
                output_per_million=float(row["output"]),
            )
            for name, row in raw.get("models", {}).items()
        }
        return cls(models)

    def cost(self, model: str, prompt_tokens: int, completion_tokens: int) -> float:
        price = self._prices.get(model)
        if price is None:
            return 0.0
        return round(price.cost(prompt_tokens, completion_tokens), 8)

    def knows(self, model: str) -> bool:
        return model in self._prices
