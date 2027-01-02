"""Creates two demo users. It uses the same HTTP endpoints and signatures as a real wearable,
so the demo data follows every rule that real data does."""

import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from uuid import UUID, uuid4

from gawah import security
from gawah.rules.time import find_dates

APP_URL = os.environ.get("GAWAH_URL", "http://app:8080")
INDIA = timezone(timedelta(hours=5, minutes=30))


def send(method: str, path: str, body: bytes, authorization: str | None = None) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if authorization:
        headers["Authorization"] = authorization
    request = urllib.request.Request(APP_URL + path, body, headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:
            content: dict[str, str] = json.load(reply)
            return content
    except urllib.error.HTTPError as error:
        sys.exit(f"seed: {method} {path} was refused with status {error.code}")
    except OSError:
        sys.exit('seed: the app does not answer. Start it first with "docker compose up"')


class DemoUser:
    """A new account with one wearable that is switched on."""

    def __init__(self, name: str) -> None:
        self.email = f"{name}-{secrets.token_hex(3)}@example.com"
        self.password = secrets.token_urlsafe(12)
        account = json.dumps({"email": self.email, "password": self.password}).encode()
        token = send("POST", "/v1/signup", account)["token"]
        device = send("POST", "/v1/devices", b"", f"Bearer {token}")
        self._device_id, self._secret = UUID(device["deviceId"]), device["secret"]
        self._sequence = 0
        switch_path = f"/v1/devices/{self._device_id}/switch"
        self._send_signed("PUT", switch_path, {"state": "on", "version": 0})

    def _send_signed(self, method: str, path: str, content: object) -> None:
        body, timestamp = json.dumps(content).encode(), str(int(time.time()))
        signature = security.sign_request(
            self._secret, method, path, self._device_id, timestamp, body
        )
        header = f"Gawah-HMAC device={self._device_id}, ts={timestamp}, sig={signature}"
        send(method, path, body, header)

    def say(self, *said: tuple[date, str]) -> None:
        """Sends one batch, in this order. Everything is said at 18:20 in India."""
        events = []
        for day, text in said:
            self._sequence += 1
            said_at = datetime(day.year, day.month, day.day, 18, 20, tzinfo=INDIA)
            events.append(
                {
                    "eventId": str(uuid4()),
                    "sequence": self._sequence,
                    "capturedAt": said_at.isoformat(),
                    "text": text,
                }
            )
        self._send_signed("POST", "/v1/events:batch", {"events": events})


def seed(today: date) -> None:
    def ago(days: int) -> date:
        return today - timedelta(days=days)

    # Counted back from today, so the example questions work whenever you run this.
    last_tuesday = find_dates("last Tuesday", today)[0][1].first
    asha, bilal = DemoUser("asha"), DemoUser("bilal")
    asha.say(
        (last_tuesday, "I decided to take the Pune job."),
        # Three days inside 30: a repeat.
        *((ago(days), "I should drink more water.") for days in (30, 18, 3)),
        # Three days that span 31: not a repeat.
        *((ago(days), "I need to stretch.") for days in (62, 48, 32)),
    )
    # A late event: said earlier, sent last.
    asha.say((ago(11), "I will call Ravi about the flat."))
    bilal.say((ago(4), "I decided to lend Ravi the camera."))
    print(f"""
Log in at http://localhost:8080

  Asha    {asha.email}    {asha.password}
  Bilal   {bilal.email}    {bilal.password}

Ask as Asha:
  What did I decide last Tuesday?      a cited answer
  What do I keep saying?               water, but not stretching
  What did I promise Ravi?             a line that was sent late
  Anything about the camera?           no support: only Bilal said that
""")
