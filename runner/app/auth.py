"""Shared-secret check for the API, the runner's only client."""

import hmac

from app.config import runner_token


def token_is_valid(presented: str | None) -> bool:
    expected = runner_token()
    # An unset token locks the runner rather than opening it.
    if not expected or presented is None:
        return False
    return hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8"))
