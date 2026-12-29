"""JSON persistence for the ThorData proxy bot.

Data:
  users    -> {uid: {user_id, username, referral_code, referred_by, points,
                    claims, last_claim_at, active_claim, created_at}}
  claims   -> {claim_id: {claim_id, user_id, country, state, status, step, error,
                    detail, account: {...}, created_at, updated_at}}
  ledger   -> [{ts, user_id, delta, reason, ref, claim_id}]
  settings -> live settings (admin panel can update)
"""
import json
import os
import threading
import time
import uuid


def _new_referral_code():
    return uuid.uuid4().hex[:8].upper()


class Store:
    def __init__(self, path, defaults_settings):
        self.path = path
        self._lock = threading.RLock()
        self.data = {
            "users": {},
            "claims": {},
            "ledger": [],
            "proxy_pool": [],
            "settings": defaults_settings,
            "meta": {"created_at": time.time()},
        }
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                for key in ("users", "claims", "ledger", "proxy_pool"):
                    if isinstance(loaded.get(key), (dict, list)):
                        self.data[key] = loaded[key]
                if isinstance(loaded.get("settings"), dict):
                    self.data["settings"].update(loaded["settings"])
                if isinstance(loaded.get("meta"), dict):
                    self.data["meta"].update(loaded["meta"])
            except Exception as exc:
                print(f"[store] load failed, starting fresh: {exc}")
        self._save()

    def _save(self):
        with self._lock:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2, ensure_ascii=False)
            os.replace(tmp, self.path)

    # ---------- settings ----------
    def get_settings(self):
        with self._lock:
            return json.loads(json.dumps(self.data["settings"]))

    def update_settings(self, new_settings):
        with self._lock:
            self.data["settings"].update(new_settings)
            self._save()

    # ---------- users ----------
    def user(self, uid, username=None, first_name=None):
        uid = str(uid)
        with self._lock:
            u = self.data["users"].get(uid)
            if u is None:
                u = {
                    "user_id": int(uid),
                    "username": username or "",
                    "referral_code": _new_referral_code(),
                    "referred_by": None,
                    "points": 0,
                    "claims": 0,
                    "successful_claims": 0,
                    "active_claim": None,
                    "created_at": time.time(),
                    "last_claim_at": None,
                }
                self.data["users"][uid] = u
                self._save()
            if username is not None and not u.get("username"):
                u["username"] = username
                self._save()
            return u

    def get_user(self, uid):
        with self._lock:
            return self.data["users"].get(str(uid))

    def find_user_by_referral_code(self, code):
        code = (code or "").strip().upper()
        if not code:
            return None
        with self._lock:
            for u in self.data["users"].values():
                if (u.get("referral_code") or "").upper() == code:
                    return u
            return None

    def set_referrer(self, uid, code, referrer_uid):
        """Return True if a referral was accepted (and referrer awarded)."""
        uid = str(uid)
        with self._lock:
            u = self.data["users"].get(uid)
            ref = self.find_user_by_referral_code(code)
            if u is None or ref is None:
                return False
            if str(ref.get("user_id")) == uid:
                return False
            if u.get("referred_by"):
                return False
            u["referred_by"] = str(ref.get("user_id"))
            u["referred_at"] = time.time()
            ref_uid = str(ref.get("user_id"))
            ref_u = self.data["users"].get(ref_uid)
            if ref_u is not None:
                ref_u["points"] = int(ref_u.get("points", 0)) + int(
                    self.data["settings"].get("points_per_referral", 1))
                self.data["ledger"].append({
                    "ts": time.time(), "user_id": ref_uid,
                    "delta": int(self.data["settings"].get("points_per_referral", 1)),
                    "reason": "referral", "ref": uid, "claim_id": None,
                })
            self._save()
            return True

    # ---------- points ----------
    def add_point(self, uid, delta, reason, ref=None, claim_id=None):
        uid = str(uid)
        with self._lock:
            u = self.data["users"].get(uid)
            if u is None:
                return None
            u["points"] = int(u.get("points", 0)) + int(delta)
            self.data["ledger"].append({
                "ts": time.time(),
                "user_id": uid,
                "delta": int(delta),
                "reason": reason,
                "ref": ref,
                "claim_id": claim_id,
            })
            self._save()
            return u["points"]

    def points(self, uid):
        u = self.get_user(uid)
        return int(u.get("points", 0)) if u else 0

    # ---------- claims ----------
    def create_claim(self, cid, uid, country, state):
        with self._lock:
            u = self.data["users"].get(str(uid))
            if u is None:
                return None
            cid = str(cid)
            self.data["claims"][cid] = {
                "claim_id": cid,
                "user_id": str(uid),
                "country": country,
                "state": state,
                "status": "processing",
                "step": None,
                "error": None,
                "detail": None,
                "account": None,
                "created_at": time.time(),
                "updated_at": time.time(),
            }
            u["active_claim"] = cid
            u["claims"] = int(u.get("claims", 0)) + 1
            u["last_claim_at"] = time.time()
            self._save()
            return self.data["claims"][cid]

    def complete_claim(self, cid, account):
        with self._lock:
            c = self.data["claims"].get(str(cid))
            if c is None:
                return None
            c["status"] = "completed"
            c["account"] = account
            c["step"] = "done"
            c["updated_at"] = time.time()
            u = self.data["users"].get(c["user_id"])
            if u is not None:
                u["active_claim"] = None
                u["successful_claims"] = int(u.get("successful_claims", 0)) + 1
            self._save()
            return c

    def fail_claim(self, cid, step=None, error=None, detail=None):
        with self._lock:
            c = self.data["claims"].get(str(cid))
            if c is None:
                return None
            c["status"] = "failed"
            c["step"] = step
            c["error"] = error
            c["detail"] = detail
            c["updated_at"] = time.time()
            u = self.data["users"].get(c["user_id"])
            if u is not None:
                u["active_claim"] = None
            self._save()
            return c

    def get_claim(self, cid):
        with self._lock:
            return self.data["claims"].get(str(cid))

    def active_claim(self, uid):
        u = self.get_user(uid)
        if not u or not u.get("active_claim"):
            return None
        return self.get_claim(u["active_claim"])

    def recent_claims(self, limit=20):
        with self._lock:
            items = list(self.data["claims"].values())
        items.sort(key=lambda x: x.get("created_at", 0), reverse=True)
        return items[:limit]

    def recent_users(self, limit=20):
        with self._lock:
            items = list(self.data["users"].values())
        items.sort(key=lambda x: x.get("created_at", 0), reverse=True)
        return items[:limit]

    # ---------- proxy pool ----------
    def add_proxy(self, line, ip=None):
        with self._lock:
            item = {"id": uuid.uuid4().hex[:8], "line": line,
                    "ip": ip, "added_at": time.time()}
            self.data.setdefault("proxy_pool", []).append(item)
            self._save()
            return item

    def list_proxies(self):
        with self._lock:
            return list(self.data.get("proxy_pool", []))

    def pop_proxy(self):
        with self._lock:
            pool = self.data.get("proxy_pool", [])
            if not pool:
                return None
            item = pool.pop(0)
            self._save()
            return item

    def remove_proxy(self, pid):
        with self._lock:
            pool = self.data.get("proxy_pool", [])
            for i, item in enumerate(pool):
                if item.get("id") == pid:
                    pool.pop(i)
                    self._save()
                    return True
            return False

    # ---------- stats ----------
    def stats(self):
        with self._lock:
            claims = list(self.data["claims"].values())
            users = list(self.data["users"].values())
            referrals = sum(1 for u in users if u.get("referred_by"))
            return {
                "users": len(users),
                "referrals": referrals,
                "claims": len(claims),
                "claims_completed": sum(1 for c in claims if c.get("status") == "completed"),
                "claims_failed": sum(1 for c in claims if c.get("status") == "failed"),
                "claims_processing": sum(1 for c in claims if c.get("status") == "processing"),
                "points_in_circulation": sum(int(u.get("points", 0)) for u in users),
                "ledger_entries": len(self.data["ledger"]),
            }