"""Captcha-token + proxy clients for the ThorData bot.

Two solver modes:
  frontdoor -> POST {frontdoor_base_url}{frontdoor_endpoint}  (returns a token)
  arkose    -> POST {arkose_base_url}/v1/solve {surl, public_key} -> job_id
               GET  {arkose_base_url}/v1/result/<job_id>      -> token

Proxy:
  POST {arkose_base_url}/v1/proxy  with X-API-Key
  {url, method, headers, body_base64/body, country, state, timeout}
  -> {status, headers, body, proxy_country, proxy_ip, ...}
"""
import base64
import json
import time
import urllib.error
import urllib.request


class SolverError(Exception):
    pass


class Solver:
    def __init__(self, settings):
        self.s = settings or {}

    # ---------- low level ----------
    def _request(self, url, payload=None, key=None, header="X-API-Key",
                timeout=30, method="POST"):
        data = None
        headers = {"Accept": "application/json",
                   "User-Agent": "thor-proxy-bot/1.0"}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if key:
            headers[header] = key
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
                return resp.status, (json.loads(raw) if raw.strip() else {})
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="ignore")
            try:
                body = json.loads(raw) if raw.strip() else {}
            except Exception:
                body = {"raw": raw}
            return e.code, body
        except Exception as e:
            return None, {"error": str(e)}

    def _get(self, url, key=None, header="X-API-Key", timeout=30):
        return self._request(url, None, key, header, timeout, method="GET")

    # ---------- tokens ----------
    def get_token(self, country="", state=""):
        mode = str(self.s.get("mode", "frontdoor")).lower()
        if mode == "arkose":
            return self._arkose_token(country, state)
        return self._frontdoor_token(country, state)

    def _frontdoor_token(self, country="", state=""):
        s = self.s
        url = s.get("frontdoor_base_url", "").rstrip("/") + s.get("frontdoor_endpoint", "/solve")
        payload = {"country": country, "state": state}
        if s.get("surl"):
            payload["surl"] = s["surl"]
        if s.get("public_key"):
            payload["public_key"] = s["public_key"]
        st, body = self._request(url, payload, s.get("frontdoor_api_key", ""),
                               s.get("frontdoor_header", "X-API-Key"),
                               int(s.get("timeout", 180)))
        if st != 200:
            raise SolverError(f"frontdoor HTTP {st}: {json.dumps(body)[:300]}")
        if not isinstance(body, dict):
            raise SolverError(f"frontdoor odd response: {str(body)[:200]}")
        token = body.get("token") or body.get("cf_token") or body.get("result")
        if not token and isinstance(body.get("data"), dict):
            token = body["data"].get("token") or body["data"].get("cf_token")
        if not token:
            raise SolverError(f"no token in frontdoor response: {json.dumps(body)[:300]}")
        return token

    def _arkose_token(self, country="", state=""):
        s = self.s
        if not s.get("surl") or not s.get("public_key"):
            raise SolverError("arkose mode needs surl + public_key")
        url = s["arkose_base_url"].rstrip("/") + s.get("arkose_solve_endpoint", "/v1/solve")
        st, body = self._request(url, {"surl": s["surl"], "public_key": s["public_key"]},
                               s.get("arkose_api_key", ""), "X-API-Key", 30)
        if st != 200:
            raise SolverError(f"arkose solve HTTP {st}: {json.dumps(body)[:300]}")
        if not isinstance(body, dict):
            raise SolverError(f"arkose odd response: {str(body)[:200]}")
        job = body.get("job_id") or body.get("id")
        if not job:
            raise SolverError(f"no job_id from arkose: {json.dumps(body)[:300]}")
        result_url = (s["arkose_base_url"].rstrip("/")
                      + s.get("arkose_result_endpoint", "/v1/result") + "/" + job)
        deadline = time.time() + int(s.get("timeout", 180))
        while time.time() < deadline:
            st, body = self._get(result_url, s.get("arkose_api_key", ""), "X-API-Key", 30)
            if st == 200:
                status = str(body.get("status", "")).lower()
                if status in ("solved", "success"):
                    token = (body.get("token") or body.get("cf_token")
                             or (body.get("data") or {}).get("token"))
                    if token:
                        return token
                if status in ("failed", "error"):
                    raise SolverError(f"arkose solve failed: {json.dumps(body)[:300]}")
            time.sleep(2)
        raise SolverError("arkose solve timeout")

    # ---------- proxy fetch ----------
    def proxy_fetch(self, url, method="POST", headers=None, payload=None,
                   country="", state="", timeout=60):
        s = self.s
        base = s.get("arkose_base_url", "").rstrip("/")
        if not base:
            raise SolverError("arkose_base_url not set")
        endpoint = s.get("arkose_proxy_endpoint", "/v1/proxy")
        if isinstance(payload, (dict, list)):
            raw = json.dumps(payload)
        elif payload is None:
            raw = None
        else:
            raw = str(payload)
        out = {
            "url": url,
            "method": method,
            "headers": headers or {},
            "country": country,
            "state": state,
            "timeout": int(timeout),
        }
        if raw is not None:
            out["body_base64"] = base64.b64encode(raw.encode()).decode()
        st, body = self._request(base + endpoint, out, s.get("arkose_api_key", ""),
                               "X-API-Key", int(timeout) + 15)
        if st != 200:
            raise SolverError(f"proxy HTTP {st}: {json.dumps(body)[:300]}")
        if not isinstance(body, dict):
            raise SolverError(f"proxy odd response: {str(body)[:200]}")
        up = int(body.get("status", 0) or 0)
        raw_body = body.get("body", "")
        if isinstance(raw_body, str):
            stripped = raw_body.strip()
            if stripped.startswith("{") or stripped.startswith("["):
                try:
                    raw_body = json.loads(stripped)
                except Exception:
                    pass
        elif isinstance(raw_body, str) and raw_body.startswith("{"):
            pass
        return up, raw_body