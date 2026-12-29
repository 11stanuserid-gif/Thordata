"""Claim orchestration: ThorData account creation + proxy user, with points/refunds."""
import json
import secrets
import string
import time
import urllib.error
import urllib.request
import uuid

from email_api import EmailAPI
from solver import Solver, SolverError


def gen_password(n=14):
    alphabet = string.ascii_letters + string.digits
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(n))
        if (any(c.islower() for c in pw) and any(c.isupper() for c in pw)
                and any(c.isdigit() for c in pw)):
            return pw


def _fail(step, error, detail=None):
    return {"status": "fail", "step": step, "error": error, "detail": detail}


def _http(settings, solver, url, payload, country, state, method="POST", timeout=None):
    headers = {"Content-Type": "application/json", "Accept": "application/json",
               "User-Agent": "thor-proxy-bot/1.0"}
    if settings.get("use_proxy", True):
        return solver.proxy_fetch(url, method, headers, payload, country, state,
                                 timeout or int(settings.get("request_timeout", 30)))
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout or 30) as resp:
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


def _call(settings, solver, path, payload, country, state, progress=None):
    url = settings["thordata_base"].rstrip("/") + path
    if progress:
        progress(path)
    st, body = _http(settings, solver, url, payload, country, state)
    if st != 200:
        return st, body, f"HTTP {st}"
    if not isinstance(body, dict):
        return st, body, "unexpected non-JSON response"
    if "code" in body and body.get("code") not in (0, None):
        return st, body, str(body.get("msg") or body.get("code"))
    return st, body, None


def _data(body):
    if isinstance(body, dict):
        if isinstance(body.get("data"), dict):
            return body["data"]
        return body
    return {}


def create_account(settings, email_api, solver, country, state, progress=None):
    """Returns ok result or fail dict. Side effects: account may exist even on later failure."""
    def p(label):
        if progress:
            progress(label)

    p("email fetch")
    email = email_api.get_email()

    p("verification code send")
    st, body, err = _call(settings, solver, "/user/send_email_code",
                        {"email": email}, country, state, progress)
    if err:
        return _fail("send_email_code", err, body)

    p("OTP wait")
    otp = email_api.wait_for_otp(email, settings.get("otp_timeout", 120),
                               settings.get("otp_interval", 5))
    if not otp:
        return _fail("wait_for_otp", "OTP email par nahi aaya (timeout)")

    p("captcha solve")
    token = solver.get_token(country, state)

    password = gen_password()
    p("register")
    gmt = -time.localtime().tm_gmtoff // 3600
    payload = {
        "email": email,
        "password": password,
        "surname": settings.get("last_name", "Thor"),
        "name": settings.get("first_name", "User"),
        "invitation_code": settings.get("invitation_code", "") or "",
        "request_id": str(uuid.uuid4()),
        "gmt": gmt,
        "request_p": "",
        "captcha": "",
        "cf_token": token,
        "platform": "web",
        "phone": "",
        "phone_area": "",
    }
    st, body, err = _call(settings, solver, "/user/register", payload,
                       country, state, progress)
    if err:
        return _fail("register", err, body)

    p("login")
    st, body, err = _call(settings, solver, "/user/login",
                        {"email": email, "password": password,
                         "request_id": str(uuid.uuid4())}, country, state, progress)
    if err:
        return _fail("login", err, body)
    data = _data(body)
    token2 = data.get("token") or data.get("access_token") or body.get("token")
    if not token2:
        return _fail("login", "login response mein token nahi mila", body)

    p("proxy user create")
    proxy_user = proxy_pass = None
    last_body = body
    for attempt in range(2):
        payload2 = {} if attempt == 0 else {
            "username": "u" + uuid.uuid4().hex[:8],
            "password": gen_password(),
        }
        st, body, err = _call(settings, solver, "/proxy-users/create-user",
                           payload2, country, state, progress)
        last_body = body
        if err:
            continue
        pd = _data(body)
        proxy_user = (pd.get("username") or pd.get("user")
                      or pd.get("proxy_user") or pd.get("login"))
        proxy_pass = (pd.get("password") or pd.get("pwd")
                     or pd.get("proxy_pass") or pd.get("pass"))
        if proxy_user and proxy_pass:
            break
    if not proxy_user or not proxy_pass:
        return _fail("create_proxy_user",
                    "proxy user credentials nahi mile (account ban chuka hai)",
                    last_body)

    gateway = settings.get("proxy_gateway", "pr.thordata.net:9999")
    scheme = settings.get("proxy_scheme", "http")
    return {
        "status": "ok",
        "email": email,
        "password": password,
        "token": token2,
        "proxy_user": proxy_user,
        "proxy_pass": proxy_pass,
        "proxy_url": f"{scheme}://{proxy_user}:{proxy_pass}@{gateway}",
        "country": country,
        "state": state,
    }


def solver_ready(settings):
    s = settings.get("solver", {})
    mode = str(s.get("mode", "frontdoor")).lower()
    if mode == "arkose":
        return bool(s.get("arkose_base_url") and s.get("arkose_api_key")
                    and s.get("surl") and s.get("public_key"))
    return bool(s.get("frontdoor_base_url") and s.get("frontdoor_api_key")
                and not str(s.get("frontdoor_api_key")).startswith("PASTE_"))


def email_ready(settings):
    e = settings.get("email_api", {})
    return bool(e.get("base_url")
                and not str(e.get("base_url")).startswith("https://your-email-api")
                and e.get("api_key")
                and not str(e.get("api_key")).startswith("PASTE_"))


def ready(settings):
    return bool(settings.get("thordata_base")) and solver_ready(settings) and email_ready(settings)


def claim(store, settings, uid, country, state, progress=None, skip_points=False):
    """Reserve points, create account, complete/refund. Returns result dict.

    skip_points=True (admin): no cost check, no reserve, no refund — unlimited.
    """
    uid = str(uid)
    user = store.user(uid)
    if user.get("active_claim"):
        return {"status": "fail", "error": "Ek claim pehle se chal raha hai"}
    cost = int(settings.get("claim_cost_points", 1))
    if not skip_points and int(user.get("points", 0)) < cost:
        return {"status": "fail",
                "error": f"Points kam: {user.get('points', 0)} available, {cost} chahiye"}

    cid = uuid.uuid4().hex
    if store.create_claim(cid, uid, country, state) is None:
        return {"status": "fail", "error": "claim create nahi ho paya"}
    if not skip_points:
        store.add_point(uid, -cost, "reserve", claim_id=cid)

    try:
        if not ready(settings):
            raise RuntimeError("config incomplete: email API / solver set nahi hai")
        email_api = EmailAPI(settings.get("email_api", {}))
        solver = Solver(settings.get("solver", {}))
        result = create_account(settings, email_api, solver, country, state, progress)
    except Exception as exc:
        result = _fail("exception", str(exc))

    if result.get("status") == "ok":
        store.complete_claim(cid, result)
        return {"status": "ok", "claim_id": cid, **result}

    store.fail_claim(cid, result.get("step"), result.get("error"), result.get("detail"))
    if not skip_points:
        store.add_point(uid, cost, "refund", claim_id=cid)
    return {"status": "fail", "claim_id": cid, **result}