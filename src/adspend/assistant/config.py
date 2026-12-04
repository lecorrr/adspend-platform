"""What the Gemini adapter is configured with, apart from the adapter: the settings read it
without loading the HTTP client, which only the assistant's extras install."""

from dataclasses import dataclass, field
from typing import Final, Literal

BASE_URL: Final = "https://generativelanguage.googleapis.com"
# Free of charge on the free tier, with the most requests a day of the current models there.
DEFAULT_MODEL: Final = "gemini-3.5-flash-lite"
type Thinking = Literal["", "minimal", "low", "medium", "high"]


@dataclass(frozen=True, slots=True)
class GeminiConfig:
    api_key: str = field(repr=False)
    model: str = DEFAULT_MODEL
    # Gemini 3 models take a thinking level; an empty one sends none, for older models.
    thinking: Thinking = "low"
    max_output_tokens: int = 4096
    base_url: str = BASE_URL
