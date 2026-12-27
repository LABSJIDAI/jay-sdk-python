"""What `rows` asks of a pydantic class, `model_validate`, with no pydantic here."""

from typing import Any


class Order:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data

    @classmethod
    def model_validate(cls, data: dict[str, Any]) -> "Order":
        return cls(data)
