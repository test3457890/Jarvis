"""Open the HUD in a signed-in browser page.

The page address alone gives no access. Jarvis signs in a page only with a ticket that works once.
Another start of Jarvis gets a ticket by showing a key from a file that only this account can read."""
import http.client
import json
import secrets

from . import config, secure

OPENER_HEADER = "X-Jarvis-Opener"


def _key_path():
    return config.CONFIG_PATH.with_name("hud-opener.json")


def publish(port: int) -> str:
    """Save a new opener key for the HUD that is now running on this port."""
    key = secrets.token_urlsafe(32)
    _key_path().parent.mkdir(parents=True, exist_ok=True)
    secure.write_atomic(_key_path(), json.dumps({"port": port, "key": key}).encode())
    return key


def signed_in_url(port: int) -> str | None:
    """Ask the HUD on this port for a ticket. Returns None when none of this account's HUDs is running there."""
    try:
        saved = json.loads(_key_path().read_bytes())
        if saved["port"] != port:
            return None
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            connection.request("POST", "/api/open", headers={OPENER_HEADER: saved["key"], "Content-Length": "0"})
            reply = connection.getresponse()
            data = json.loads(reply.read(4096))
        finally:
            connection.close()
        return f"http://127.0.0.1:{port}/open?ticket={data['ticket']}" if reply.status == 200 else None
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return None
