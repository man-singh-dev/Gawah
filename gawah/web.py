"""Serves the page in web/ and adds the security headers to every reply."""

from pathlib import Path

from fastapi import FastAPI
from starlette.datastructures import MutableHeaders
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

WEB_FOLDER = Path(__file__).parent.parent / "web"
HEADERS = {
    # Only our own files may load or run. Even if somebody's words got into the page
    # as HTML, a script in them would not start.
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self';"
        " connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


class SecurityHeaders:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.update(HEADERS)
                # The browser must not keep private words on the disk. Our own page files
                # may be kept, but are checked again each time.
                private = scope["path"].startswith("/v1/")
                headers["Cache-Control"] = "no-store" if private else "no-cache"
            await send(message)

        await self.app(scope, receive, send_with_headers)


def install(app: FastAPI) -> None:
    """Call this after all endpoints are added, because "/" matches everything."""
    app.mount("/", StaticFiles(directory=WEB_FOLDER, html=True))
    app.add_middleware(SecurityHeaders)
