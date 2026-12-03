"""Validation errors in words a person can act on."""

from pydantic import ValidationError


def describe(error: ValidationError, whole: str = "file") -> str:
    """Each problem with where it is, joined: "clients.0.id: client ids are ...; ...".

    `whole` names the place when a problem is about the input as a whole.
    """
    problems = []
    for item in error.errors():
        where = ".".join(str(part) for part in item["loc"]) or whole
        problems.append(f"{where}: {item['msg']}")
    return "; ".join(problems)
