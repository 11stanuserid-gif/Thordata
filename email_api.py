"""Coinivo email API: X-API-Key header, /email/new + /email/otp."""
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request


_OTP_RE = re.compile(r"\b(\d{6})\b")


class EmailAPI:
    def __init__(self, settings):
        s = settings or {}
        self.base_url = (s.get("base_url") or "").rstrip("/")
        self.api_key = s.get("api_key") or ""
        self.new_email_endpoint = s.get("new_email_endpoint") or "/email/new"
        self.otp_endpoint = s.get("otp_endpoint") or "/email/otp"
        self.messages_endpoint = s.get("messages_endpoint") or "/api/messages"
        self.timeout = int(s.get("timeout", 20))

    def _headers(self):
        return {"Accept": "application/json",
                "User-Agent": "thor-proxy-bot/1.0",
                "X-API-Key": self.api_key}

    def _get(self, url, params=None):
        if params:
            url = url + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers=self._headers(), method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
        return json.loads(raw) if raw.strip() else {}

    def ready(self):
        return bool(self.base_url
                    and not self.base_url.startswith("https://your-email-api")
                    and self.api_key
                    and not str(self.api_key).startswith("PASTE_"))

    def get_email(self):
        data = self._get(self.base_url + self.new_email_endpoint)
        email = data.get("email") or data.get("address")
        if not email and isinstance(data.get("emails"), list) and data["emails"]:
            email = data["emails"][0]
        if not email:
            raise RuntimeError(f"no email returned: {json.dumps(data)[:300]}")
        return email

    @staticmethod
    def _extract_otp(payload):
        candidates = []
        if isinstance(payload, list):
            candidates.extend(payload)
        elif isinstance(payload, dict):
            candidates.append(payload)
            for key in ("messages", "items", "data", "result"):
                value = payload.get(key)
                if isinstance(value, list):
                    candidates.extend(value)
        for msg in candidates:
            if not isinstance(msg, dict):
                continue
            for key in ("latestotp", "latest_otp", "otp", "code",
                        "otp_code", "verification_code"):
                val = msg.get(key)
                if val is not None:
                    m = _OTP_RE.search(str(val))
                    if m:
                        return m.group(1)
            for text_key in ("text", "snippet", "body", "message", "content"):
                text = msg.get(text_key)
                if text:
                    m = _OTP_RE.search(str(text))
                    if m:
                        return m.group(1)
        return None

    def _poll_once(self, email):
        """Return 6-digit OTP or None. Primary: /email/otp, fallback: /api/messages."""
        try:
            data = self._get(self.base_url + self.otp_endpoint,
                             {"email": email})
            if str(data.get("ok", "")) == "True" or data.get("ok") is True:
                otp = data.get("otp")
                if otp:
                    m = _OTP_RE.search(str(otp))
                    if m:
                        return m.group(1)
        except Exception:
            pass
        try:
            data = self._get(self.base_url + self.messages_endpoint,
                             {"email": email})
            return self._extract_otp(data)
        except Exception:
            return None

    def wait_for_otp(self, email, timeout=120, interval=5):
        deadline = time.time() + int(timeout)
        last_error = None
        while time.time() < deadline:
            try:
                otp = self._poll_once(email)
                if otp:
                    return otp
            except Exception as exc:
                last_error = exc
            time.sleep(int(interval))
        print(f"[email] OTP timeout for {email}; last_error={last_error!r}")
        return None
