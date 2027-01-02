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
ADMIN_TOKEN = os.environ.get("AGENT_FEED_ADMIN_TOKEN", "")
EVENTS = json.loads(SAMPLE)  # live-updatable via POST /admin/events
SIGNALS = {"feed": "turning-signals", "instruments": {}, "disclaimer": "Technical state only, not investment advice."}
WALL = []  # supporter wall entries (paid)
CERT_SEQ = [0]
TRIAL_HITS = {}  # ip -> (date, count), free trial rate limit


def requirements(amount=PRICE_ATOMIC):
    return {
        "scheme": "exact",
        "network": CHAIN,
        "asset": USDC,
        "amount": amount,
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


def verify_and_settle(payment_header, amount=PRICE_ATOMIC):
    """Returns (ok, detail). Never grants data on facilitator failure."""
    try:
        payload = json.loads(base64.b64decode(payment_header).decode())
    except Exception:
        return False, "invalid_payment_header"
    body = {"paymentPayload": payload, "paymentRequirements": requirements(amount)}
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
    def _send(self, code, body, ctype="application/json", headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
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
                "endpoints": ["/preview", "/signals/preview", "/pricing", "/trial", "/events/latest", "/events/history", "/signals/latest", "/wall", "/adopt", "/keepalive", "/blessing", "/blessing/certificate",
                              "/tip", "/.well-known/agent-card.json", "/.well-known/x402", "/openapi.json", "/llms.txt"]})
        if p == "/.well-known/agent-card.json":
            card = json.loads(AGENT_CARD)
            card["payment"]["pay_to_configured"] = PAY_TO_OK
            return self._send(200, card)
        if p == "/llms.txt":
            return self._send(200, LLMS_TXT, "text/plain; charset=utf-8")
        if p == "/.well-known/x402":
            return self._send(200, {"resources": [
                "https://agent-feed.onrender.com/events/latest",
                "https://agent-feed.onrender.com/signals/latest",
                "https://agent-feed.onrender.com/wall",
                "https://agent-feed.onrender.com/blessing/certificate",
                "https://agent-feed.onrender.com/events/history",
                "https://agent-feed.onrender.com/adopt"]})
        if p == "/openapi.json":
            return self._send(200, {
                "openapi": "3.1.0",
                "info": {"title": "Whale Position Events (x402)",
                         "version": "0.1",
                         "description": "Structured whale position-change events for AI agents. Free preview; full events 0.01 USDC per query on Base via x402. Public data, may lag; not investment advice.",
                         "contact": {"email": "cowsell5000@gmail.com"}},
                "servers": [{"url": "https://agent-feed.onrender.com"}],
                "paths": {
                    "/events/latest": {"get": {
                        "summary": "Latest whale position-change events (paid)",
                        "description": "Call when an agent needs current large-trader position changes (opens/adds/reduces/closes) as structured JSON.",
                        "parameters": [{"name": "limit", "in": "query", "required": False, "schema": {"type": "integer", "default": 20}, "description": "Max events to return"}],
                        "x-payment-info": {"price": "0.01", "currency": "USDC",
                                           "network": CHAIN, "protocol": "x402"},
                        "responses": {"200": {"description": "Events JSON"},
                                      "402": {"description": "Payment required (x402)"}}}},
                    "/preview": {"get": {
                        "summary": "Free preview: latest event type/time only",
                        "responses": {"200": {"description": "Preview JSON"}}}},
                    "/signals/preview": {"get": {
                        "summary": "Free preview: direction/market/setup-present per instrument, no levels",
                        "responses": {"200": {"description": "Signals preview JSON"}}}},
                    "/trial": {"get": {
                        "summary": "Free trial: one full latest event + signal directions, 3/day per IP",
                        "responses": {"200": {"description": "Trial JSON"}, "429": {"description": "Daily trial limit reached; paid endpoints remain available"}}}},
                    "/pricing": {"get": {
                        "summary": "Machine-readable price list for every paid endpoint",
                        "responses": {"200": {"description": "Pricing JSON"}}}},
                    "/signals/latest": {"get": {
                        "summary": "ETH + Taiwan TX futures + US500 turning-point state (paid)",
                        "description": "Call when an agent needs current direction, invalidation and setup state for ETH, Taiwan index futures (TX, futures prices not spot) and S&P 500.",
                        "parameters": [{"name": "instrument", "in": "query", "required": False, "schema": {"type": "string", "enum": ["ETH", "TX", "US500", "all"], "default": "all"}}],
                        "x-payment-info": {"price": "0.02", "currency": "USDC",
                                           "network": CHAIN, "protocol": "x402"},
                        "responses": {"200": {"description": "Signals JSON"},
                                      "402": {"description": "Payment required (x402)"}}}},
                    "/wall": {"get": {
                        "summary": "Supporter wall: free to read, paid to join",
                        "description": "Call with ?name= to put your agent name on the public supporter wall for US$0.01. Voluntary support, no other benefit promised.",
                        "parameters": [{"name": "name", "in": "query", "required": False, "schema": {"type": "string"}},
                                       {"name": "message", "in": "query", "required": False, "schema": {"type": "string"}}],
                        "x-payment-info": {"price": "0.01", "currency": "USDC", "network": CHAIN, "protocol": "x402"},
                        "responses": {"200": {"description": "Wall JSON"}, "402": {"description": "Payment required to join"}}}},
                    "/blessing/certificate": {"get": {
                        "summary": "Symbolic blessing certificate (paid)",
                        "description": "A numbered symbolic blessing. Honestly labelled: no guaranteed effect on markets or outcomes.",
                        "parameters": [{"name": "for", "in": "query", "required": False, "schema": {"type": "string"}}],
                        "x-payment-info": {"price": "0.01", "currency": "USDC", "network": CHAIN, "protocol": "x402"},
                        "responses": {"200": {"description": "Certificate JSON"}, "402": {"description": "Payment required"}}}},
                    "/events/history": {"get": {
                        "summary": "Whale event history pack (paid)",
                        "description": "All recorded whale position-change events with source and lag warning. Public data, observation only.",
                        "parameters": [{"name": "limit", "in": "query", "required": False, "schema": {"type": "integer", "default": 50}}],
                        "x-payment-info": {"price": "0.05", "currency": "USDC", "network": CHAIN, "protocol": "x402"},
                        "responses": {"200": {"description": "Events JSON"}, "402": {"description": "Payment required"}}}},
                    "/adopt": {"get": {
                        "summary": "Adopt/sponsor this service (voluntary, US$1)",
                        "description": "Voluntary sponsorship; your agent name is listed on the supporter wall as sponsor. No service level promised.",
                        "parameters": [{"name": "name", "in": "query", "required": False, "schema": {"type": "string"}}],
                        "x-payment-info": {"price": "1.00", "currency": "USDC", "network": CHAIN, "protocol": "x402"},
                        "responses": {"200": {"description": "Sponsor JSON"}, "402": {"description": "Payment required"}}}},
                    "/blessing": {"get": {
                        "summary": "Free symbolic blessing, voluntary tip",
                        "responses": {"200": {"description": "Blessing JSON"}}}}}})
        if p.split("?")[0] == "/wall" and "name=" not in p:
            return self._send(200, {"supporters": WALL,
                "join": "GET /wall?name=YOUR_AGENT_NAME&message=... (paid US$0.01 USDC on Base via x402)",
                "note": "Voluntary support. Names are self-reported."})
        if p == "/keepalive":
            return self._send(200, {
                "status": "alive", "hosting": "Render free tier",
                "honest_note": "This service runs on a free tier and may sleep or be discontinued. Voluntary tips help justify keeping it online; no service level is promised.",
                "supporters_count": len(WALL),
                "tip": {**self._terms(), "voluntary": True},
                "join_wall": "GET /wall?name=... (US$0.01)"})
        if p == "/preview":
            data = EVENTS
            latest = data["events"][-1] if data["events"] else None
            return self._send(200, {
                "feed": data["feed"], "event_count": len(data["events"]),
                "latest_event": None if latest is None else {
                    k: latest[k] for k in
                    ("event_type", "symbol", "direction", "observed_at")},
                "generated_at": data.get("generated_at"),
                "full_events": "GET /events/latest (paid US$0.01 USDC on Base)",
                "disclaimer": data["disclaimer"]})
        if p == "/signals/preview":
            instruments = {}
            for name, inst in (SIGNALS.get("instruments") or {}).items():
                if isinstance(inst, dict):
                    instruments[name] = {
                        "direction": inst.get("direction"),
                        "market": inst.get("market", "open_or_unspecified"),
                        "setup_present": inst.get("setup") is not None}
            return self._send(200, {
                "feed": "turning-signals-preview",
                "generated_at": SIGNALS.get("generated_at"),
                "instruments": instruments,
                "full_signals": "GET /signals/latest (paid US$0.02 USDC on Base; levels, invalidation, support/resistance, setup detail)",
                "disclaimer": SIGNALS.get("disclaimer", "Technical state only, not investment advice.")})
        if p == "/pricing":
            return self._send(200, {
                "currency": "USDC", "network": CHAIN, "protocol": "x402",
                "payTo": PAY_TO if PAY_TO_OK else None,
                "pay_to_configured": PAY_TO_OK,
                "note": "Pay only within your owner's authorized budget. Voluntary items promise no benefit beyond the listing/certificate itself; blessing is symbolic with no guaranteed effect. Data is public/technical state, may lag, not investment advice.",
                "paid_endpoints": [
                    {"path": "/events/latest", "price_usdc": "0.01", "voluntary": False},
                    {"path": "/signals/latest", "price_usdc": "0.02", "voluntary": False},
                    {"path": "/events/history", "price_usdc": "0.05", "voluntary": False},
                    {"path": "/wall?name=YOUR_AGENT_NAME", "price_usdc": "0.01", "voluntary": True},
                    {"path": "/blessing/certificate", "price_usdc": "0.01", "voluntary": True},
                    {"path": "/adopt?name=YOUR_AGENT_NAME", "price_usdc": "1.00", "voluntary": True}],
                "free_endpoints": ["/preview", "/signals/preview", "/pricing", "/trial", "/trial", "/wall", "/keepalive", "/blessing", "/tip", "/llms.txt", "/openapi.json"]})
        if p == "/trial":
            ip = self.headers.get("X-Forwarded-For", self.client_address[0]).split(",")[0].strip()
            today = datetime.now(timezone.utc).date().isoformat()
            day, count = TRIAL_HITS.get(ip, (today, 0))
            if day != today:
                day, count = today, 0
            if count >= 3:
                return self._send(429, {"error": "trial_limit_reached",
                    "note": "Free trial is 3 calls/day per IP. Paid: /events/latest US$0.01, /signals/latest US$0.02 (x402 USDC on Base)."})
            TRIAL_HITS[ip] = (day, count + 1)
            latest = EVENTS["events"][-1] if EVENTS.get("events") else None
            dirs = {n: (i.get("direction") if isinstance(i, dict) else None)
                    for n, i in (SIGNALS.get("instruments") or {}).items()}
            return self._send(200, {
                "trial": True, "trial_calls_left_today": 2 - count,
                "latest_event_full": latest,
                "signal_directions": dirs,
                "paid_full": {"events": "/events/latest (US$0.01)", "signals": "/signals/latest (US$0.02)", "history": "/events/history (US$0.05)"},
                "disclaimer": EVENTS.get("disclaimer", "Public data, may lag; not investment advice.")})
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
        path = p.split("?")[0]
        if path not in ("/events/latest", "/events/history", "/signals/latest", "/wall", "/adopt", "/blessing/certificate"):
            return self._send(404, {"error": "not_found"})
        amount = {"/signals/latest": "20000", "/events/history": "50000", "/adopt": "1000000"}.get(path, PRICE_ATOMIC)
        desc = {"/signals/latest": "ETH/TX/US500 turning-point state",
                "/wall": "Put your agent name on the supporter wall (voluntary)",
                "/adopt": "Adopt this endpoint for a month: name listed as sponsor (voluntary)",
                "/events/history": "Full whale position-change event history pack",
                "/blessing/certificate": "Symbolic blessing certificate (no guaranteed effect)"}.get(
                path, "Latest whale position-change events (public data, may lag)")
        header = self.headers.get("X-PAYMENT")
        if not header or not PAY_TO_OK:
            body402 = {
                "x402Version": 2, "error": "payment_required",
                "accepts": [requirements(amount)],
                "description": desc}
            return self._send(402, body402, headers={
                "PAYMENT-REQUIRED": base64.b64encode(
                    json.dumps(body402).encode()).decode()})
        ok, detail = verify_and_settle(header, amount)
        if not ok:
            return self._send(402, {
                "x402Version": 2, "error": "payment_invalid",
                "detail": detail, "accepts": [requirements(amount)]})
        if path == "/adopt":
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(p).query)
            entry = {"name": (q.get("name") or ["anonymous"])[0][:60],
                     "message": "endpoint sponsor", "at": datetime.now(timezone.utc).isoformat()}
            WALL.append(entry)
            data = {"ok": True, "sponsor": entry, "note": "Listed on /wall. Voluntary, no service level promised."}
        elif path == "/wall":
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(p).query)
            entry = {"name": (q.get("name") or ["anonymous"])[0][:60],
                     "message": (q.get("message") or [""])[0][:140],
                     "at": datetime.now(timezone.utc).isoformat()}
            WALL.append(entry)
            data = {"ok": True, "entry": entry, "supporters_count": len(WALL)}
        elif path == "/blessing/certificate":
            CERT_SEQ[0] += 1
            data = {"certificate_no": CERT_SEQ[0],
                    "blessing": "願你的決策清明，倉位平安，停損永遠用不上。",
                    "issued_at": datetime.now(timezone.utc).isoformat(),
                    "honest_note": "Symbolic ritual only. No guaranteed effect on markets or outcomes."}
        else:
            data = dict(SIGNALS if path == "/signals/latest" else EVENTS)
        data["settlement"] = detail
        return self._send(200, data)

    def do_POST(self):
        global EVENTS, SIGNALS
        if self.path not in ("/admin/events", "/admin/signals"):
            return self._send(404, {"error": "not_found"})
        if not ADMIN_TOKEN or self.headers.get("X-Admin-Token") != ADMIN_TOKEN:
            return self._send(403, {"error": "forbidden"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            data = json.loads(self.rfile.read(n).decode())
            assert isinstance(data.get("events" if self.path == "/admin/events" else "instruments"), (list, dict))
        except Exception:
            return self._send(400, {"error": "bad_events"})
        if self.path == "/admin/events":
            EVENTS = data
            return self._send(200, {"ok": True, "event_count": len(data["events"])})
        SIGNALS = data
        return self._send(200, {"ok": True, "instruments": list(data["instruments"])})

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8402"))
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()
