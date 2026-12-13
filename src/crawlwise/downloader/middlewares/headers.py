from __future__ import annotations

import random

from ...core.models import Request
from .base import BaseMiddleware


class DefaultHeadersMiddleware(BaseMiddleware):
    """Fill in User-Agent, Accept and Accept-Language unless the request set them.

    With ``user_agent=None`` a common desktop browser identity is rotated.
    Prefer an honest one (``"MyBot/1.0 (+https://me.example)"``) where a site
    or API asks for it.
    """

    USER_AGENTS = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0 Safari/537.36",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) "
        "Version/17.5 Safari/605.1.15",
        "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0",
    )

    def __init__(self, user_agent: str | None = None) -> None:
        self.user_agent = user_agent

    async def process_request(self, request: Request) -> None:
        defaults = {
            "User-Agent": self.user_agent or random.choice(self.USER_AGENTS),
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        # Header names are case-insensitive: a request's "user-agent" must not get a second one.
        present = {k.lower() for k in request.headers}
        for name, value in defaults.items():
            if name.lower() not in present:
                request.headers[name] = value
