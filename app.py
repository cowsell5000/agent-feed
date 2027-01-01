"""Production server for Agent Feed (x402 paid API).

Payment verification/settlement goes through a facilitator:
- mainnet: Coinbase CDP facilitator (needs CDP_API_KEY_ID / CDP_API_KEY_SECRET)
- testnet: public facilitator on Base Sepolia (no key, no real money)

Env:
  AGENT_FEED_PAY_TO   Base USDC receiving address (public)
  X402_NETWORK        "mainnet" (default) or "testnet"
  FACILITATOR_URL     override facilitator base URL
  CDP_API_KEY_ID / CDP_API_KEY_SECRET   for CDP mainnet facilitator
  PORT                listen port (Render sets this)
"""
import base64
import json
import os
import re
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).parent
SAMPLE = (HERE / "sample-events.json").read_text(encoding="utf-8")
AGENT_CARD = (HERE / "agent-card.json").read_text(encoding="utf-8")
LLMS_TXT = (HERE / "llms.txt").read_text(encoding="utf-8")

NETWORK = os.environ.get("X402_NETWORK", "mainnet")
CHAIN = "eip155:8453" if NETWORK == "mainnet" else "eip155:84532"
USDC = ("0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913" if NETWORK == "mainnet"
        else "0x036CbD53842c5426634e7929541eC2318fAbC852")
FACILITATOR = os.environ.get(
    "FACILITATOR_URL",
    "https://api.cdp.coinbase.com/platform/v2/x402" if NETWORK == "mainnet"
    else "https://x402.org/facilitator")
PAY_TO = os.environ.get("AGENT_FEED_PAY_TO", "")
PAY_TO_OK = bool(re.fullmatch(r"0x[0-9a-fA-F]{40}", PAY_TO))
PRICE_ATOMIC = "10000"  # 0.01 USDC (6 decimals)


def requirements():
    return {
        "scheme": "exact",
        "network": CHAIN,
        "asset": USDC,
        "amount": PRICE_ATOMIC,
        "payTo": PAY_TO if PAY_TO_OK else None,
        "maxTimeoutSeconds": 60,
        "extra": {"name": "USD Coin", "version": "2"},
    }


def facilitator_call(path, payload):
    req = urllib.request.Request(
        FACILITATOR.rstrip("/") + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"})
    key_id = os.environ.get("CDP_API_KEY_ID")
    if key_id:
        req.add_header("Authorization", f"Bearer {key_id}")
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def verify_and_settle(payment_header):
    """Returns (ok, detail). Never grants data on facilitator failure."""
    try:
        payload = json.loads(base64.b64decode(payment_header).decode())
    except Exception:
        return False, "invalid_payment_header"
    body = {"paymentPayload": payload, "paymentRequirements": requirements()}
    try:
        v = facilitator_call("/verify", body)
        if not v.get("isValid"):
            return False, v.get("invalidReason", "verify_failed")
        s = facilitator_call("/settle", body)
        if not s.get("success"):
            return False, s.get("errorReason", "settle_failed")
        return True, s.get("transaction", "settled")
    except Exception as e:
        return False, f"facilitator_error:{type(e).__name__}"


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(body)

    def _terms(self, amount="0.01"):
        return {"scheme": "exact", "network": CHAIN, "asset": "USDC",
                "amount": amount, "payTo": PAY_TO if PAY_TO_OK else None,
                "pay_to_configured": PAY_TO_OK}

    def do_GET(self):
        p = self.path
        if p in ("/", "/health"):
            return self._send(200, {
                "service": "whale-position-events", "network": NETWORK,
                "pay_to_configured": PAY_TO_OK,
                "endpoints": ["/preview", "/events/latest", "/blessing",
                              "/tip", "/.well-known/agent-card.json", "/llms.txt"]})
        if p == "/.well-known/agent-card.json":
            card = json.loads(AGENT_CARD)
            card["payment"]["pay_to_configured"] = PAY_TO_OK
            return self._send(200, card)
        if p == "/llms.txt":
            return self._send(200, LLMS_TXT, "text/plain; charset=utf-8")
        if p == "/preview":
            data = json.loads(SAMPLE)
            latest = data["events"][-1] if data["events"] else None
            return self._send(200, {
                "feed": data["feed"], "event_count": len(data["events"]),
                "latest_event": None if latest is None else {
                    k: latest[k] for k in
                    ("event_type", "symbol", "direction", "observed_at")},
                "full_events": "GET /events/latest (paid US$0.01 USDC on Base)",
                "disclaimer": data["disclaimer"]})
        if p == "/blessing":
            return self._send(200, {
                "blessing": "願你的決策清明，倉位平安，停損永遠用不上。",
                "blessing_en": "May your decisions be clear and your stops never trigger.",
                "issued_at": datetime.now(timezone.utc).isoformat(),
                "honest_note": "Symbolic ritual only. No guaranteed effect on markets or outcomes.",
                "tip": {**self._terms(), "voluntary": True}})
        if p == "/tip":
            return self._send(200, {
                "tip_jar": True,
                "message": "Free to preview. A voluntary tip is welcome; no obligation.",
                "accepts": [self._terms()]})
        if p != "/events/latest":
            return self._send(404, {"error": "not_found"})
        header = self.headers.get("X-PAYMENT")
        if not header or not PAY_TO_OK:
            return self._send(402, {
                "x402Version": 2, "error": "payment_required",
                "accepts": [requirements()],
                "description": "Latest whale position-change events (public data, may lag)"})
        ok, detail = verify_and_settle(header)
        if not ok:
            return self._send(402, {
                "x402Version": 2, "error": "payment_invalid",
                "detail": detail, "accepts": [requirements()]})
        data = json.loads(SAMPLE)
        data["settlement"] = detail
        return self._send(200, data)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8402"))
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()
