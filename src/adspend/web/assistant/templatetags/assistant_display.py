"""How the assistant's page shows a tool call and a time."""

import json

from django import template

register = template.Library()


@register.filter
def arguments(pairs: list[tuple[str, object]]) -> str:
    """A tool call's arguments as the model gave them: client_ids=["kvitka"], limit=3."""
    return ", ".join(f"{name}={json.dumps(value, ensure_ascii=False)}" for name, value in pairs)


@register.filter
def seconds(ms: int) -> str:
    """Milliseconds as seconds to a tenth: 4234 is "4.2 s"."""
    return f"{ms / 1000:.1f}\N{NO-BREAK SPACE}s"
