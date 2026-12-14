from __future__ import annotations

import random

from ... import __version__
from ...core.models import Request
from .base import BaseMiddleware

#: The identity otakrawl sends unless told otherwise: a named bot with a link to its home page.
DEFAULT_USER_AGENT: str = f"otakrawl/{__version__} (+https://github.com/HilthonTT/otakrawl)"


class DefaultHeadersMiddleware(BaseMiddleware):
    """Fill in User-Agent, Accept and Accept-Language unless the request set them.

    The User-Agent is ``user_agent`` if given, else :data:`DEFAULT_USER_AGENT`,
    which tells site owners who is crawling and where to read about it. With
    ``rotate=True`` (and no ``user_agent``) a common desktop browser identity is
    picked per request instead; use that only where the site allows it.
    """

    USER_AGENTS = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0 Safari/537.36",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) "
        "Version/17.5 Safari/605.1.15",
        "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0",
    )

    def __init__(self, user_agent: str | None = None, rotate: bool = False) -> None:
        self.user_agent = user_agent
        self.rotate = rotate

    def _user_agent(self) -> str:
        if self.user_agent:
            return self.user_agent
        return random.choice(self.USER_AGENTS) if self.rotate else DEFAULT_USER_AGENT

    async def process_request(self, request: Request) -> None:
        defaults = {
            "User-Agent": self._user_agent(),
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        # Header names are case-insensitive: a request's "user-agent" must not get a second one.
        present = {k.lower() for k in request.headers}
        for name, value in defaults.items():
            if name.lower() not in present:
                request.headers[name] = value
