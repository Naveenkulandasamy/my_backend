import json
import logging
import urllib.request
from typing import Iterable, List, Dict, Tuple


logger = logging.getLogger("push")


EXPO_PUSH_ENDPOINT = "https://exp.host/--/api/v2/push/send"


def chunked(iterable: Iterable, size: int) -> Iterable[List]:
    buf = []
    for item in iterable:
        buf.append(item)
        if len(buf) >= size:
            yield buf
            buf = []
    if buf:
        yield buf


def send_expo_push(messages: List[Dict]) -> Tuple[int, List[Tuple[str, str]]]:
    """
    Send a list of Expo push messages (max 100 per request).
    Each message is a dict: { to, title, body, sound, data, priority, channelId }
    Returns (ok_count, bad_tokens [(token, error)])
    """
    if not messages:
        return 0, []

    ok_total = 0
    bad_tokens: List[Tuple[str, str]] = []

    for batch in chunked(messages, 100):
        req = urllib.request.Request(EXPO_PUSH_ENDPOINT, method="POST")
        req.add_header("Content-Type", "application/json")
        payload = json.dumps(batch).encode("utf-8")

        try:
            with urllib.request.urlopen(req, data=payload, timeout=10) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                status = resp.status
                if not (200 <= status < 300):
                    logger.error("Expo returned HTTP %s: %s", status, body[:200])
                    # mark all tokens as failed with generic error
                    for m in batch:
                        bad_tokens.append((m.get("to", ""), f"HTTP {status}"))
                    continue

                try:
                    parsed = json.loads(body)
                except Exception:
                    logger.error("Invalid JSON from Expo: %s", body[:200])
                    for m in batch:
                        bad_tokens.append((m.get("to", ""), "InvalidJSON"))
                    continue

                data = parsed.get("data")
                if not isinstance(data, list):
                    logger.error("Unexpected Expo response: %s", body[:200])
                    for m in batch:
                        bad_tokens.append((m.get("to", ""), "BadResponse"))
                    continue

                for msg, res in zip(batch, data):
                    token = msg.get("to", "")
                    status = res.get("status")
                    if status == "ok":
                        ok_total += 1
                    else:
                        err = res.get("message") or res.get("details", {}).get("error") or "unknown"
                        bad_tokens.append((token, err))

        except Exception as e:
            logger.exception("Expo push send failed: %s", e)
            for m in batch:
                bad_tokens.append((m.get("to", ""), str(e)))

    return ok_total, bad_tokens

