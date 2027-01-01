"""Loophole 4: an error reply must not repeat what the user typed."""

from tests.conftest import running_app


async def test_log_canary(app_connection_string: str) -> None:
    async with running_app(app_connection_string) as client:
        # The email is missing, so the sign-up is refused.
        reply = await client.post("/v1/signup", json={"password": "CANARY-password"})
    assert reply.status_code == 422
    assert "CANARY" not in reply.text, f"the reply repeated the password: {reply.text}"
    # The reply must still say what to fix.
    assert reply.json()["code"] == "INVALID_REQUEST"
    assert "email" in reply.json()["message"]
