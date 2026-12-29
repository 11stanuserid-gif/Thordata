"""ThorData proxy bot: inline/admin Telegram UX, referral points, claims.

Improvements (v2):
  - Setup wizard: /setemailapi, /setsolver, /setsitekey, /setgateway without
    args ask value-by-value instead of slash-args.
  - Panel inline buttons: Test Email / Test Solver / Test Proxy / Export.
  - Proxy export: admin-only .txt file with all proxy credentials.
  - Errors are clean (step + error + detail).
"""
import asyncio
import io
import json
import logging
import os
import re
import time
import urllib.request
import uuid

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup
from telegram.error import BadRequest, Forbidden, RetryAfter
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, ConversationHandler,
    ContextTypes, MessageHandler, filters,
)

import service
from storage import Store

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("thor-bot")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.environ.get("THOR_CONFIG", os.path.join(BASE_DIR, "config.json"))

with open(CONFIG_PATH, "r", encoding="utf-8") as f:
    CONFIG = json.load(f)

DATA_FILE = CONFIG.get("data_file", "thor_data.json")
if not os.path.isabs(DATA_FILE):
    DATA_FILE = os.path.join(BASE_DIR, DATA_FILE)

STORE = Store(DATA_FILE, CONFIG.get("settings", {}))

ADMIN_IDS = {int(CONFIG.get("admin_user_id", 0))}
ADMIN_IDS.update(int(x) for x in CONFIG.get("admin_ids", []) if str(x).isdigit())
ADMIN_IDS.discard(0)

# Conversation states
(ASK_COUNTRY, ASK_STATE, CONFIRM,
 ASK_EMAIL_URL, ASK_EMAIL_KEY,
 ASK_SOLVER_MODE, ASK_SOLVER_URL, ASK_SOLVER_KEY,
 ASK_SITEKEY_SURL, ASK_SITEKEY_PUBLIC,
 ASK_GATEWAY) = range(11)


def is_admin(uid):
    return int(uid) in ADMIN_IDS


def mask_key(key):
    key = key or ""
    if len(key) <= 8:
        return "***"
    return f"{key[:4]}...{key[-4:]}"


def main_keyboard():
    return ReplyKeyboardMarkup([["🚀 Claim Proxy", "👤 My Account"],
                               ["🔗 Referral", "💰 Points"],
                               ["📖 Help"]], resize_keyboard=True)


def admin_keyboard():
    return ReplyKeyboardMarkup([["🚀 Claim Proxy", "👤 My Account"],
                               ["🔗 Referral", "💰 Points"],
                               ["➕ Add Proxy", "👑 Admin Panel"],
                               ["📖 Help"]], resize_keyboard=True)


def claim_keyboard():
    return ReplyKeyboardMarkup([["❌ Cancel"]], resize_keyboard=True)


def menu_for(uid):
    return admin_keyboard() if is_admin(uid) else main_keyboard()


MENU_ACTIONS = {
    "🚀 Claim Proxy": "claim_start",
    "👤 My Account": "myaccounts_cmd",
    "🔗 Referral": "referral_cmd",
    "💰 Points": "points_cmd",
    "➕ Add Proxy": "addproxy_cmd",
    "👑 Admin Panel": "panel_cmd",
    "📖 Help": "help_cmd",
}

# ThorData-style country list (India first) + states per country
COUNTRIES = [
    ("IN", "🇮🇳 India"), ("US", "🇺🇸 USA"), ("GB", "🇬🇧 UK"),
    ("DE", "🇩🇪 Germany"), ("SG", "🇸🇬 Singapore"), ("CA", "🇨🇦 Canada"),
    ("AU", "🇦🇺 Australia"), ("FR", "🇫🇷 France"), ("NL", "🇳🇱 Netherlands"),
    ("BR", "🇧🇷 Brazil"), ("JP", "🇯🇵 Japan"), ("KR", "🇰🇷 South Korea"),
    ("AE", "🇦🇪 UAE"), ("SA", "🇸🇦 Saudi Arabia"), ("TR", "🇹🇷 Turkey"),
    ("ID", "🇮🇩 Indonesia"), ("VN", "🇻🇳 Vietnam"), ("TH", "🇹🇭 Thailand"),
    ("MY", "🇲🇾 Malaysia"), ("PH", "🇵🇭 Philippines"), ("PK", "🇵🇰 Pakistan"),
    ("BD", "🇧🇩 Bangladesh"), ("RU", "🇷🇺 Russia"), ("IT", "🇮🇹 Italy"),
    ("ES", "🇪🇸 Spain"), ("PL", "🇵🇱 Poland"), ("UA", "🇺🇦 Ukraine"),
    ("MX", "🇲🇽 Mexico"), ("ZA", "🇿🇦 South Africa"), ("NG", "🇳🇬 Nigeria"),
    ("EG", "🇪🇬 Egypt"), ("AR", "🇦🇷 Argentina"),
]

STATES = {
    "IN": ["Delhi", "Maharashtra", "Uttar Pradesh", "Karnataka", "Tamil Nadu",
           "Gujarat", "Rajasthan", "West Bengal", "Punjab", "Haryana", "Bihar",
           "Kerala", "Telangana", "Andhra Pradesh", "Madhya Pradesh", "Odisha",
           "Assam", "Jharkhand", "Chhattisgarh", "Uttarakhand",
           "Himachal Pradesh", "Goa", "Jammu & Kashmir", "Chandigarh"],
    "US": ["California", "Texas", "New York", "Florida", "Illinois",
           "Washington", "Virginia", "Georgia", "New Jersey",
           "Massachusetts", "Colorado", "Arizona"],
    "GB": ["England", "Scotland", "Wales", "London"],
    "CA": ["Ontario", "Quebec", "British Columbia", "Alberta"],
    "AU": ["New South Wales", "Victoria", "Queensland", "Western Australia"],
    "DE": ["Berlin", "Bavaria", "Hesse", "Hamburg"],
    "AE": ["Dubai", "Abu Dhabi", "Sharjah"],
    "BR": ["Sao Paulo", "Rio de Janeiro"],
    "JP": ["Tokyo", "Osaka"],
    "RU": ["Moscow", "Saint Petersburg"],
    "FR": ["Paris", "Ile-de-France"],
    "NL": ["North Holland", "South Holland"],
    "PK": ["Punjab", "Sindh", "Karachi"],
    "BD": ["Dhaka", "Chittagong"],
    "ZA": ["Gauteng", "Western Cape"],
    "MX": ["Mexico City", "Jalisco"],
}

COUNTRY_PER_PAGE = 4
STATE_PER_PAGE = 6


def country_keyboard(page=0, search=False):
    if search:
        return ReplyKeyboardMarkup([["❌ Cancel"]], resize_keyboard=True)
    chunk = COUNTRIES[page * COUNTRY_PER_PAGE:(page + 1) * COUNTRY_PER_PAGE]
    rows = []
    for i in range(0, len(chunk), 2):
        rows.append([name for _, name in chunk[i:i + 2]])
    nav = []
    if page > 0:
        nav.append("⬅️ Back")
    if (page + 1) * COUNTRY_PER_PAGE < len(COUNTRIES):
        nav.append("➡️ Next")
    if nav:
        rows.append(nav)
    rows.append(["🔍 Search", "❌ Cancel"])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def state_keyboard(country, page=0, search=False):
    if search:
        return ReplyKeyboardMarkup([["❌ Cancel"]], resize_keyboard=True)
    states = STATES.get(country, [])
    rows = [["🌍 Any State"]]
    chunk = states[page * STATE_PER_PAGE:(page + 1) * STATE_PER_PAGE]
    for i in range(0, len(chunk), 2):
        rows.append(chunk[i:i + 2])
    nav = []
    if page > 0:
        nav.append("⬅️ Back")
    if (page + 1) * STATE_PER_PAGE < len(states):
        nav.append("➡️ Next")
    if nav:
        rows.append(nav)
    rows.append(["🔍 Search", "❌ Cancel"])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def resolve_country(text):
    t = (text or "").strip()
    tl = t.lower()
    for code, name in COUNTRIES:
        if t.upper() == code or tl == name.lower():
            return code, name
    for code, name in COUNTRIES:
        if tl and (tl in name.lower() or tl == code.lower()):
            return code, name
    return None, None


def resolve_state(country, text):
    t = (text or "").strip().lower()
    for sname in STATES.get(country, []):
        if sname.lower() == t:
            return sname
    return None


async def _menu_escape(update, context, uid):
    """If user tapped a menu button mid-claim, cancel claim and route there.
    Returns True if handled."""
    text = (update.message.text or "").strip()
    if text not in MENU_ACTIONS:
        return False
    for key in ("country", "state", "country_page", "state_page",
                "country_search", "state_search"):
        context.user_data.pop(key, None)
    await update.message.reply_text("Claim cancel — menu khul gaya.",
                                    reply_markup=menu_for(uid))
    handlers = {
        "claim_start": claim_start,
        "myaccounts_cmd": myaccounts_cmd,
        "referral_cmd": referral_cmd,
        "points_cmd": points_cmd,
        "panel_cmd": panel_cmd,
        "help_cmd": help_cmd,
        "addproxy_cmd": addproxy_cmd,
    }
    fn = handlers.get(MENU_ACTIONS[text])
    if fn:
        await fn(update, context)
    return True


def panel_inline():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Stats", callback_data="admin:stats"),
         InlineKeyboardButton("Users", callback_data="admin:users")],
        [InlineKeyboardButton("Claims", callback_data="admin:claims"),
         InlineKeyboardButton("Refresh", callback_data="admin:refresh")],
        [InlineKeyboardButton("Solver Settings", callback_data="admin:solver"),
         InlineKeyboardButton("Email Settings", callback_data="admin:email")],
        [InlineKeyboardButton("Gateway", callback_data="admin:gateway"),
         InlineKeyboardButton("Adjust Points", callback_data="admin:addpoints")],
        [InlineKeyboardButton("🧪 Test Email", callback_data="admin:testemail"),
         InlineKeyboardButton("🧪 Test Solver", callback_data="admin:testsolver")],
        [InlineKeyboardButton("🧪 Test Proxy", callback_data="admin:testproxy"),
         InlineKeyboardButton("📤 Export", callback_data="admin:export")],
    ])


def mask_settings(s):
    sol = s.get("solver", {})
    email = s.get("email_api", {})
    return (
        f"Solver mode: {sol.get('mode')}\n"
        f"Frontdoor: {sol.get('frontdoor_base_url', '-')}\n"
        f"  key: {mask_key(sol.get('frontdoor_api_key'))}\n"
        f"Arkose: {sol.get('arkose_base_url', '-')}\n"
        f"  key: {mask_key(sol.get('arkose_api_key'))}\n"
        f"  surl: {sol.get('surl') or '-'}  public_key: {sol.get('public_key') or '-'}\n"
        f"Email API: {email.get('base_url', '-')}\n"
        f"  key: {mask_key(email.get('api_key'))}\n"
        f"Gateway: {s.get('proxy_gateway')}\n"
        f"Claim cost: {s.get('claim_cost_points')} pt\n"
        f"Proxy mode: {'proxy' if s.get('use_proxy') else 'direct'}"
    )


def ready_text(s=None):
    s = s or STORE.get_settings()
    return "\n".join([
        "Email API: " + ("OK" if service.email_ready(s) else "NOT SET (/setemailapi)"),
        "Solver: " + (s.get("solver", {}).get("mode", "frontdoor")
                    + (" OK" if service.solver_ready(s) else " NOT READY")),
        "ThorData API: " + ("OK" if s.get("thordata_base") else "NOT SET"),
        "Proxy pool: " + str(len(STORE.list_proxies())) + " lines",
    ])


def mask_proxy_line(line):
    try:
        scheme, rest = line.split("://", 1)
        if "@" in rest:
            creds, host = rest.rsplit("@", 1)
            user = creds.split(":", 1)[0]
            return f"{scheme}://{user}:***@{host}"
        return line
    except Exception:
        return (line or "")[:24] + "..."


def _test_proxy_line(line):
    """Live-test a proxy line. Returns (ok, info) where info is IP or error."""
    try:
        handler = urllib.request.ProxyHandler({"http": line, "https": line})
        opener = urllib.request.build_opener(handler)
        req = urllib.request.Request("https://api.ipify.org?format=json",
                                     headers={"User-Agent": "thor-proxy-bot/1.0"})
        with opener.open(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
        try:
            ip = json.loads(raw).get("ip")
        except Exception:
            ip = raw[:60]
        return True, ip
    except Exception as exc:
        return False, str(exc)[:200]


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    u = STORE.user(uid, update.effective_user.username,
                   update.effective_user.first_name)
    try:
        bot_username = (await context.bot.get_me()).username
    except Exception:
        bot_username = "your_bot"
    text = (f"Welcome {update.effective_user.first_name or 'bhai'}!\n\n"
            f"Tera referral code: {u['referral_code']}\n"
            f"Link: https://t.me/{bot_username}?start={u['referral_code']}\n"
            f"Points: {u['points']}\n\n")
    payload = context.args[0] if context.args else ""
    if payload.startswith("ref_"):
        code = payload[4:]
        if STORE.set_referrer(uid, code, u["user_id"]):
            text += "\n✅ Referral confirm: referrer ko 1 point mila."
        else:
            text += "\nℹ️ Referral code invalid/self ya pehle se linked ho."
    text += "\n\nReady status:\n" + ready_text()
    text += "\n\nButtons neeche hain — claim/button se karo."
    await update.message.reply_text(text, reply_markup=menu_for(uid))


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    text = (
        "📖 Commands:\n"
        "/claim — 100MB proxy claim (1 point)\n"
        "/myaccount — aapka latest account/proxy\n"
        "/referral — referral code + link\n"
        "/points — balance aur claims\n"
        "/panel — admin panel (admin only)\n\n"
        "Claim flow: /claim → country code → state → confirm.\n"
        "Point claim ke waqt reserve hota hai; fail par refund.\n"
    )
    if is_admin(uid):
        text += ("\nAdmin:\n"
                 "/addproxy — proxy line add (live test + confirm)\n"
                 "/proxies — pool list\n/delproxy <id> — remove\n"
                 "/setemailapi — Email API wizard\n"
                 "/setsolver — Solver wizard\n"
                 "/setsitekey — Sitekey wizard\n"
                 "/setgateway <host:port> — Gateway\n"
                 "/addpoints <user_id> <delta> <reason>\n"
                 "Admin claim = unlimited (no points)\n")
    await update.message.reply_text(text, reply_markup=menu_for(uid))


async def points_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    u = STORE.user(uid)
    await update.message.reply_text(
        f"Points: {u['points']}\nCost per claim: {STORE.get_settings().get('claim_cost_points', 1)}\n"
        f"Claims: {u.get('claims', 0)}\nActive claim: {u.get('active_claim') or 'none'}",
        reply_markup=menu_for(uid))


async def referral_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    u = STORE.user(uid)
    referrals = [x for x in STORE.recent_users(500)
                if str(x.get("referred_by")) == str(uid)]
    try:
        bot_username = (await context.bot.get_me()).username
    except Exception:
        bot_username = "your_bot"
    text = (f"Tera referral code: {u['referral_code']}\n"
            f"Link: https://t.me/{bot_username}?start={u['referral_code']}\n"
            f"Referrals: {len(referrals)}\nPoints: {u['points']}\n\n"
            "Ek referral confirm hone par referrer ko 1 point milta hai.")
    await update.message.reply_text(text, reply_markup=menu_for(uid))


async def myaccounts_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    completed = [c for c in STORE.recent_claims(200)
                if c["user_id"] == str(uid) and c.get("status") == "completed"]
    if not completed:
        await update.message.reply_text("Abhi koi successful claim nahi.",
                                        reply_markup=menu_for(uid))
        return
    c = completed[0]
    a = c.get("account") or {}
    text = (f"Latest account:\n\nEmail: {a.get('email')}\n"
            f"Password: {a.get('password')}\n"
            f"Proxy: {a.get('proxy_url')}\n"
            f"Country/State: {a.get('country')}/{a.get('state')}\n"
            f"Claim: {time.strftime('%Y-%m-%d %H:%M', time.localtime(c.get('created_at', 0)))}\n\n"
            "Credentials save kar lo.")
    await update.message.reply_text(text, reply_markup=menu_for(uid))


# ---------- claim flow ----------
async def begin_claim(update, context, message):
    uid = update.effective_user.id
    s = STORE.get_settings()
    admin = is_admin(uid)
    user = STORE.user(uid)
    if user.get("active_claim"):
        await message.reply_text("Ek claim pehle se chal raha hai.\nUske baad dobara try karo.")
        return ConversationHandler.END
    pool_count = len(STORE.list_proxies())
    if not admin:
        cost = int(s.get("claim_cost_points", 1))
        if int(user.get("points", 0)) < cost:
            await message.reply_text(
                f"Points kam: {user.get('points', 0)} available, {cost} chahiye.\n"
                f"Referral se point lo: /referral")
            return ConversationHandler.END
        if pool_count == 0 and not service.ready(s):
            await message.reply_text(
                "Abhi proxy pool khali hai aur account creation config incomplete hai.\n\n"
                + ready_text(s))
            return ConversationHandler.END
    context.user_data.pop("country_page", None)
    context.user_data.pop("state_page", None)
    context.user_data.pop("country_search", None)
    context.user_data.pop("state_search", None)
    await message.reply_text("🌍 Country chuno (India sabse upar):",
                             reply_markup=country_keyboard(0))
    return ASK_COUNTRY


async def claim_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    return await begin_claim(update, context, update.effective_message)


async def claim_entry(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    return await begin_claim(update, context, q.message)


async def got_country(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return ConversationHandler.END
    uid = update.effective_user.id
    if await _menu_escape(update, context, uid):
        return ConversationHandler.END
    text = (update.message.text or "").strip()

    if text == "❌ Cancel":
        for key in ("country", "state", "country_page", "state_page",
                    "country_search", "state_search"):
            context.user_data.pop(key, None)
        await update.message.reply_text("Claim cancel ho gaya.", reply_markup=menu_for(uid))
        return ConversationHandler.END

    page = int(context.user_data.get("country_page", 0))
    search = bool(context.user_data.get("country_search"))

    if text == "➡️ Next":
        context.user_data["country_page"] = min(page + 1,
            (len(COUNTRIES) - 1) // COUNTRY_PER_PAGE)
        await update.message.reply_text("Country chuno:",
            reply_markup=country_keyboard(context.user_data["country_page"]))
        return ASK_COUNTRY
    if text == "⬅️ Back":
        context.user_data["country_page"] = max(page - 1, 0)
        await update.message.reply_text("Country chuno:",
            reply_markup=country_keyboard(context.user_data["country_page"]))
        return ASK_COUNTRY
    if text == "🔍 Search":
        context.user_data["country_search"] = True
        await update.message.reply_text(
            "Country ka code ya naam type karo (jaise IN / India):",
            reply_markup=country_keyboard(search=True))
        return ASK_COUNTRY

    code, name = resolve_country(text) if not search else (None, None)
    if code is None and search:
        code, name = resolve_country(text)
    if code is None:
        await update.message.reply_text(
            "❌ List se country chuno ya 🔍 Search me code/naam likho:",
            reply_markup=country_keyboard(page, search))
        return ASK_COUNTRY

    for key in ("country_search", "country_page"):
        context.user_data.pop(key, None)
    context.user_data["country"] = code
    context.user_data["state_page"] = 0
    label = name or code
    await update.message.reply_text(
        f"✅ Country: {label}\n\nAb state chuno (ya 🌍 Any State):",
        reply_markup=state_keyboard(code))
    return ASK_STATE


async def got_state(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return ConversationHandler.END
    uid = update.effective_user.id
    if await _menu_escape(update, context, uid):
        return ConversationHandler.END
    text = (update.message.text or "").strip()
    country = context.user_data.get("country", "IN")

    if text == "❌ Cancel":
        for key in ("country", "state", "state_page", "state_search"):
            context.user_data.pop(key, None)
        await update.message.reply_text("Claim cancel ho gaya.", reply_markup=menu_for(uid))
        return ConversationHandler.END

    page = int(context.user_data.get("state_page", 0))
    search = bool(context.user_data.get("state_search"))

    if text == "➡️ Next":
        n = len(STATES.get(country, []))
        context.user_data["state_page"] = min(page + 1, max((n - 1) // STATE_PER_PAGE, 0))
        await update.message.reply_text("State chuno:",
            reply_markup=state_keyboard(country, context.user_data["state_page"]))
        return ASK_STATE
    if text == "⬅️ Back":
        context.user_data["state_page"] = max(page - 1, 0)
        await update.message.reply_text("State chuno:",
            reply_markup=state_keyboard(country, context.user_data["state_page"]))
        return ASK_STATE
    if text == "🔍 Search":
        context.user_data["state_search"] = True
        await update.message.reply_text("State ka naam type karo (jaise Delhi):",
            reply_markup=state_keyboard(country, search=True))
        return ASK_STATE
    if text == "🌍 Any State":
        state = "Any"
    else:
        state = resolve_state(country, text) if not search else None
        if state is None and search:
            state = text[:80] if len(text) >= 2 else None
        if state is None:
            await update.message.reply_text(
                "❌ List se state chuno, 🌍 Any State, ya 🔍 Search likho:",
                reply_markup=state_keyboard(country, page, search))
            return ASK_STATE

    for key in ("state_search", "state_page"):
        context.user_data.pop(key, None)
    context.user_data["state"] = state
    cost = STORE.get_settings().get("claim_cost_points", 1)
    keyboard = ReplyKeyboardMarkup([["✅ Confirm"], ["❌ Cancel"]],
                                  one_time_keyboard=True, resize_keyboard=True)
    await update.message.reply_text(
        f"Country: {country}\nState: {state}\nCost: {cost} point(s)\n\nConfirm karo ya cancel.",
        reply_markup=keyboard)
    return CONFIRM


async def confirm_claim(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return ConversationHandler.END
    uid = update.effective_user.id
    if await _menu_escape(update, context, uid):
        return ConversationHandler.END
    text = (update.message.text or "").strip().lower()
    if text in ("cancel", "❌ cancel", "nahi", "no"):
        await update.message.reply_text("Cancel ho gaya.", reply_markup=menu_for(uid))
        return ConversationHandler.END
    if text not in ("confirm", "✅ confirm", "haan", "yes", "ok"):
        await update.message.reply_text(
            "Neeche Confirm ya Cancel button dabao.",
            reply_markup=ReplyKeyboardMarkup([["✅ Confirm"], ["❌ Cancel"]],
                                            one_time_keyboard=True, resize_keyboard=True))
        return CONFIRM
    country = context.user_data.get("country")
    state = context.user_data.get("state")
    if not country or not state:
        await update.message.reply_text(
            "Claim data missing — /claim se dobara shuru karo.", reply_markup=menu_for(uid))
        return ConversationHandler.END
    admin = is_admin(uid)
    s = STORE.get_settings()

    # 1) Proxy pool se seedha line do (fast path)
    pool_item = STORE.pop_proxy()
    if pool_item is not None:
        cid = uuid.uuid4().hex
        STORE.create_claim(cid, uid, country, state)
        account = {"proxy_url": pool_item["line"], "proxy_id": pool_item["id"],
                   "ip": pool_item.get("ip"), "source": "pool",
                   "country": country, "state": state}
        cost = int(s.get("claim_cost_points", 1))
        if not admin:
            STORE.add_point(uid, -cost, "claim", claim_id=cid)
        STORE.complete_claim(cid, account)
        out = (f"✅ Proxy claim ho gaya!\n\n"
               f"Proxy: {account['proxy_url']}\n"
               f"IP: {account.get('ip') or '-'}\n"
               f"Country/State: {country}/{state}\n")
        if not admin:
            out += f"\nPoint baaki: {STORE.user(uid).get('points', 0)}\n"
        out += "\nCredentials save kar lo."
        await update.message.reply_text(out, reply_markup=menu_for(uid))
        return ConversationHandler.END

    # 2) Pool khali -> account creation flow (admin = unlimited, no points)
    await update.message.reply_text(
        f"Claim chal raha hai (account creation)...\n{country}/{state}\n\nThoda time lagega.",
        reply_markup=menu_for(uid))
    result = await asyncio.to_thread(
        service.claim, STORE, s, uid, country, state, None, admin)
    if result.get("status") == "ok":
        a = result
        out = (f"✅ Claim ho gaya!\n\n"
               f"Email: {a.get('email')}\n"
               f"Password: {a.get('password')}\n"
               f"Proxy: {a.get('proxy_url')}\n"
               f"Country/State: {a.get('country')}/{a.get('state')}\n\n")
        if not admin:
            out += f"Point baaki: {STORE.user(uid).get('points', 0)}\n"
        out += "Credentials save kar lo."
    else:
        out = (f"❌ Claim fail.\nStep: {result.get('step') or '?'}\n"
               f"Error: {result.get('error') or 'unknown'}\n\n")
        if not admin:
            out += "Point refund ho gaya. Baad mein dobara try karo."
        if result.get("detail"):
            out += "\n\nDetail: " + json.dumps(result["detail"])[:300]
    await update.message.reply_text(out, reply_markup=menu_for(uid))
    return ConversationHandler.END


async def cancel_claim(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.callback_query:
        await update.callback_query.answer()
        try:
            await update.callback_query.message.edit_text("Cancel ho gaya.")
        except BadRequest:
            pass
    else:
        await update.message.reply_text("Cancel ho gaya.")
    return ConversationHandler.END


# ---------- admin ----------

async def _admin_reply(update, text):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("Sirf admin ke liye.")
        return
    await update.message.reply_text(text)


async def panel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_admin(uid):
        await update.message.reply_text("Sirf admin ke liye.")
        return
    s = STORE.get_settings()
    text = ("👑 Admin Panel\n\n" + ready_text(s) + "\n\n" + mask_settings(s) +
            "\n\nProxy pool:\n"
            "/addproxy — proxy line add (live test + confirm)\n"
            "/proxies — pool list\n/delproxy <id> — remove\n\n"
            "Other:\n"
            "/setsolver — solver wizard\n"
            "/setsitekey — sitekey wizard\n"
            "/setemailapi — email API wizard\n"
            "/setgateway — gateway wizard\n"
            "/addpoints <user_id> <delta> <reason>\n"
            "/setcost <points>\n"
            "/testproxy /testsolver /testemail\n"
            "/export — data export\n\n"
            "Admin claim = unlimited (no points)")
    await update.message.reply_text(text, reply_markup=admin_keyboard())


async def admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    uid = q.from_user.id
    data = q.data or ""
    if not is_admin(uid):
        await q.answer("Sirf admin ke liye", show_alert=True)
        return
    await q.answer()

    if data == "admin:stats":
        s = STORE.get_settings()
        st = STORE.stats()
        text = (f"📊 Stats\n\nUsers: {st['users']}\nReferrals: {st['referrals']}\n"
                f"Claims: {st['claims']} (done {st['claims_completed']}, "
                f"fail {st['claims_failed']}, running {st['claims_processing']})\n"
                f"Points in circulation: {st['points_in_circulation']}\n"
                f"Ledger entries: {st['ledger_entries']}\n\n"
                f"Ready:\n{ready_text(s)}")
        await q.message.edit_text(text, reply_markup=panel_inline())
    elif data == "admin:users":
        lines = []
        for u in STORE.recent_users(20):
            lines.append(
                f"• {u['user_id']} @{u.get('username') or '-'} | "
                f"pts {u['points']} | claims {u['claims']} | "
                f"ref {u.get('referred_by') or '-'}")
        await q.message.edit_text("👥 Users:\n\n" + "\n".join(lines),
                                  reply_markup=panel_inline())
    elif data == "admin:claims":
        lines = []
        for c in STORE.recent_claims(20):
            lines.append(
                f"• {c['claim_id'][:8]} user {c['user_id']} "
                f"{c.get('country')}/{c.get('state')} — {c.get('status')} "
                f"step={c.get('step') or '-'} err={c.get('error') or '-'}")
        await q.message.edit_text("🧾 Claims:\n\n" + "\n".join(lines),
                                  reply_markup=panel_inline())
    elif data == "admin:refresh":
        await q.message.edit_text("Refreshed...\n\n/panel se stats dekho.",
                                  reply_markup=panel_inline())
    elif data == "admin:solver":
        s = STORE.get_settings()
        text = ("⚙️ Solver settings\n\n" + mask_settings(s) +
                "\n\n/setsolver <frontdoor|arkose> <base_url> <api_key>\n"
                "/setsitekey <surl> <public_key>")
        await q.message.edit_text(text, reply_markup=panel_inline())
    elif data == "admin:email":
        s = STORE.get_settings()
        text = ("📧 Email API settings\n\nBase: "
                f"{s.get('email_api', {}).get('base_url', '-')}\n"
                f"Key: {mask_key(s.get('email_api', {}).get('api_key'))}\n\n"
                "/setemailapi <base_url> <api_key>")
        await q.message.edit_text(text, reply_markup=panel_inline())
    elif data == "admin:gateway":
        s = STORE.get_settings()
        text = (f"🌐 Proxy gateway: {s.get('proxy_gateway')}\n\n"
                "/setgateway <host:port>\n"
                "Proxy format: http://<user>:<pass>@<gateway>")
        await q.message.edit_text(text, reply_markup=panel_inline())
    elif data == "admin:addpoints":
        s = STORE.get_settings()
        text = ("💰 Adjust points\n\n/addpoints <user_id> <delta> <reason>\n"
                "Example: /addpoints 123456789 1 referral")
        await q.message.edit_text(text, reply_markup=panel_inline())
    elif data == "admin:testemail":
        await _do_test_email(q.message)
    elif data == "admin:testsolver":
        await _do_test_solver(q.message)
    elif data == "admin:testproxy":
        await _do_test_proxy(q.message)
    elif data == "admin:export":
        await _do_export(q.message)
    else:
        try:
            await q.message.edit_text("Admin panel", reply_markup=panel_inline())
        except BadRequest:
            pass


async def _do_test_email(message):
    from email_api import EmailAPI
    s = STORE.get_settings()

    def run():
        return EmailAPI(s.get("email_api", {})).get_email()
    try:
        email = await asyncio.to_thread(run)
        await message.reply_text(f"✅ Email API OK — test email: {email}")
    except Exception as e:
        await message.reply_text(f"❌ Email API FAIL: {e}")


async def _do_test_solver(message):
    from solver import Solver
    s = STORE.get_settings()

    def run():
        return Solver(s.get("solver", {})).get_token("IN", "Delhi")
    try:
        token = await asyncio.to_thread(run)
        await message.reply_text(f"✅ Solver OK — token len={len(token)}")
    except Exception as e:
        await message.reply_text(f"❌ Solver FAIL: {e}")


async def _do_test_proxy(message):
    from solver import Solver
    s = STORE.get_settings()

    def run():
        return Solver(s.get("solver", {})).proxy_fetch(
            "https://api.github.com/zen", "GET", {}, None, "IN", "Delhi", 30)
    try:
        st, body = await asyncio.to_thread(run)
        await message.reply_text(f"✅ Proxy OK — HTTP {st}\n{str(body)[:500]}")
    except Exception as e:
        await message.reply_text(f"❌ Proxy FAIL: {e}")


async def _do_export(message):
    claims = STORE.recent_claims(1000)
    gateway = STORE.get_settings().get("proxy_gateway", "pr.thordata.net:9999")
    scheme = STORE.get_settings().get("proxy_scheme", "http")
    lines = [f"# ThorData proxies — {len(claims)} claims",
             f"# Gateway: {gateway}", ""]
    for c in claims:
        if c.get("status") != "completed":
            continue
        a = c.get("account") or {}
        u = a.get("proxy_user") or "-"
        p = a.get("proxy_pass") or "-"
        lines.append(f"{scheme}://{u}:{p}@{gateway}")
    data = "\n".join(lines).encode("utf-8")
    fname = f"thor_proxies_{len(lines)}.txt"
    try:
        await message.reply_document(document=io.BytesIO(data), filename=fname)
    except Exception as e:
        await message.reply_text(f"Export fail: {e}")


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data or ""
    if data == "u:claim":
        await q.answer()
        return
    if data.startswith("u:"):
        action = data.split(":", 1)[1]
        uid = q.from_user.id
        await q.answer()
        if action == "my":
            text = "Latest account:\n"  # placeholder, replaced below
            completed = [c for c in STORE.recent_claims(200)
                        if c["user_id"] == str(uid) and c.get("status") == "completed"]
            if not completed:
                text = "Abhi koi successful claim nahi."
            else:
                a = completed[0].get("account") or {}
                text = (f"Email: {a.get('email')}\nPassword: {a.get('password')}\n"
                        f"Proxy: {a.get('proxy_url')}\n"
                        f"Country/State: {a.get('country')}/{a.get('state')}")
        elif action == "ref":
            u = STORE.user(uid)
            refs = [x for x in STORE.recent_users(500)
                   if str(x.get("referred_by")) == str(uid)]
            try:
                bot_username = (await context.bot.get_me()).username
            except Exception:
                bot_username = "your_bot"
            text = (f"Referral code: {u['referral_code']}\n"
                    f"Link: https://t.me/{bot_username}?start={u['referral_code']}\n"
                    f"Referrals: {len(refs)}\nPoints: {u['points']}")
        elif action == "pts":
            u = STORE.user(uid)
            text = (f"Points: {u['points']}\nCost: "
                    f"{STORE.get_settings().get('claim_cost_points', 1)}\n"
                    f"Claims: {u.get('claims', 0)}")
        elif action == "help":
            text = "/claim — claim\n/myaccount — latest account\n/referral — code/link\n/points — balance"
        elif action == "panel":
            if not is_admin(uid):
                await q.message.edit_text("Sirf admin ke liye.")
                return
            s = STORE.get_settings()
            text = "👑 Admin Panel\n\n" + ready_text(s) + "\n\n" + mask_settings(s)
            try:
                await q.message.edit_text(text, reply_markup=panel_inline())
            except BadRequest:
                await q.message.reply_text(text, reply_markup=panel_inline())
            return
        else:
            text = "Option nahi mila."
        try:
            await q.message.edit_text(text)
        except BadRequest:
            await q.message.reply_text(text)
        return

    if data.startswith("admin:"):
        await admin_callback(update, context)
        return

    await q.answer()


# ---------- admin settings commands (wizard-friendly) ----------

async def setsolver_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args or []
    if len(args) < 3:
        # wizard mode
        await update.message.reply_text(
            "⚙️ Solver Setup\nMode chunein:\n/setsolver frontdoor <url> <key>\n"
            "/setsolver arkose <url> <key>\n\nYa abhi mode bhejein (frontdoor/arkose):",
            reply_markup=claim_keyboard())
        context.user_data["wizard"] = "solver_mode"
        return ASK_SOLVER_MODE
    mode, base, key = args[0].lower(), args[1], args[2]
    if mode not in ("frontdoor", "arkose"):
        await _admin_reply(update, "Mode frontdoor ya arkose hona chahiye.")
        return
    s = STORE.get_settings()
    solver = dict(s.get("solver", {}))
    solver["mode"] = mode
    if mode == "frontdoor":
        solver["frontdoor_base_url"] = base
        solver["frontdoor_api_key"] = key
    else:
        solver["arkose_base_url"] = base
        solver["arkose_api_key"] = key
    STORE.update_settings({"solver": solver})
    await _admin_reply(update, f"✅ Solver set: {mode}\nBase: {base}\nKey: {mask_key(key)}")


async def setsitekey_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "🔑 Sitekey Setup\nsurl bhejein:", reply_markup=claim_keyboard())
        context.user_data["wizard"] = "sitekey_surl"
        return ASK_SITEKEY_SURL
    s = STORE.get_settings()
    solver = dict(s.get("solver", {}))
    solver["surl"] = args[0]
    solver["public_key"] = args[1]
    STORE.update_settings({"solver": solver})
    await _admin_reply(update, "✅ Sitekey set.")


async def setemailapi_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "📧 Email API Setup\nbase_url bhejein:", reply_markup=claim_keyboard())
        context.user_data["wizard"] = "email_url"
        return ASK_EMAIL_URL
    s = STORE.get_settings()
    email = dict(s.get("email_api", {}))
    email["base_url"] = args[0]
    email["api_key"] = args[1]
    STORE.update_settings({"email_api": email})
    await _admin_reply(update, f"✅ Email API set.\nBase: {args[0]}\nKey: {mask_key(args[1])}")


async def setgateway_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args or []
    if not args:
        await update.message.reply_text(
            "🌐 Gateway Setup\ngateway bhejein (jaise pr.thordata.net:9999):",
            reply_markup=claim_keyboard())
        context.user_data["wizard"] = "gateway"
        return ASK_GATEWAY
    s = STORE.get_settings()
    s["proxy_gateway"] = args[0]
    STORE.update_settings({"proxy_gateway": args[0]})
    await _admin_reply(update, f"✅ Gateway: {args[0]}")


async def addpoints_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args or []
    if len(args) < 3:
        await _admin_reply(update, "Usage: /addpoints <user_id> <delta> <reason>")
        return
    try:
        uid = int(args[0])
        delta = int(args[1])
    except ValueError:
        await _admin_reply(update, "User id aur delta numeric hona chahiye.")
        return
    u = STORE.user(uid)
    new = STORE.add_point(uid, delta, args[2])
    await _admin_reply(update, f"✅ {uid} ke points {u.get('points', 0)} → {new}")


async def setcost_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args or []
    if len(args) < 1:
        await _admin_reply(update, "Usage: /setcost <points>")
        return
    try:
        cost = int(args[0])
    except ValueError:
        await _admin_reply(update, "Numeric point value do.")
        return
    if cost < 1:
        await _admin_reply(update, "Cost 1 se kam nahi ho sakti.")
        return
    STORE.update_settings({"claim_cost_points": cost})
    await _admin_reply(update, f"✅ Claim cost: {cost} points")


# ---------- proxy pool (admin) ----------

async def addproxy_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("Sirf admin ke liye.")
        return
    context.user_data["awaiting_proxy"] = True
    await update.message.reply_text(
        "➕ Proxy line bhejo (ek message = ek line):\n"
        "Format: http://user:pass@host:port\n\n"
        "Bhejne par live test hoga — pass hua to pool me add + confirmation.",
        reply_markup=claim_keyboard())


async def cancelproxy_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("awaiting_proxy", None)
    await update.message.reply_text("❌ Proxy add cancel.", reply_markup=menu_for(update.effective_user.id))


async def handle_proxy_line(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    text = (update.message.text or "").strip()
    if text in ("❌ Cancel", "cancel", "/cancelproxy"):
        context.user_data.pop("awaiting_proxy", None)
        await update.message.reply_text("❌ Proxy add cancel.", reply_markup=menu_for(uid))
        return
    line = text
    if not line.startswith(("http://", "https://")):
        line = "http://" + line
    if "@" not in line or ":" not in line.split("://", 1)[1].split("@", 1)[0]:
        await update.message.reply_text(
            "❌ Format galat. Sahi: http://user:pass@host:port\nDobara bhejo ya ❌ Cancel.",
            reply_markup=claim_keyboard())
        return
    await update.message.reply_text("🔎 Proxy test ho raha hai...")
    ok, info = await asyncio.to_thread(_test_proxy_line, line)
    if ok:
        item = STORE.add_proxy(line, ip=info)
        context.user_data.pop("awaiting_proxy", None)
        await update.message.reply_text(
            f"✅ Proxy added & tested OK\n"
            f"IP: {info or '-'}\n"
            f"Line: {mask_proxy_line(line)}\n"
            f"Pool: {len(STORE.list_proxies())} lines",
            reply_markup=menu_for(uid))
    else:
        await update.message.reply_text(
            f"❌ Proxy test FAIL: {info}\n"
            f"Line save nahi hui. Dobara bhejo ya ❌ Cancel.",
            reply_markup=claim_keyboard())


async def proxies_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("Sirf admin ke liye.")
        return
    pool = STORE.list_proxies()
    if not pool:
        await update.message.reply_text("Proxy pool khali hai. /addproxy se add karo.",
                                        reply_markup=menu_for(update.effective_user.id))
        return
    lines = [f"{i+1}. [{p['id']}] {mask_proxy_line(p['line'])}  ip={p.get('ip') or '-'}"
             for i, p in enumerate(pool)]
    await update.message.reply_text(
        f"🌐 Proxy pool ({len(pool)}):\n\n" + "\n".join(lines[:30]),
        reply_markup=menu_for(update.effective_user.id))


async def delproxy_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("Sirf admin ke liye.")
        return
    args = context.args or []
    if not args:
        await _admin_reply(update, "Usage: /delproxy <id>  (id /proxies me dikhta hai)")
        return
    if STORE.remove_proxy(args[0].strip()):
        await _admin_reply(update, f"✅ Proxy removed. Pool: {len(STORE.list_proxies())} lines")
    else:
        await _admin_reply(update, "❌ Ye id nahi mili. /proxies dekho.")


# ---------- wizard message handlers ----------

async def wizard_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    wizard = context.user_data.get("wizard")
    text = (update.message.text or "").strip()

    if wizard == "email_url":
        if not text.startswith("http"):
            await update.message.reply_text(
                "❌ Ye URL nahi lag raha. https:// se shuru karo, dobara bhejo.\n"
                "Agar ye API key hai to pehle base URL bhejo, phir key.")
            return ASK_EMAIL_URL
        context.user_data["email_base_url"] = text.rstrip("/")
        context.user_data["wizard"] = "email_key"
        await update.message.reply_text("✅ Step 1/2: base_url set\n\nAb API key bhejo:")
        return ASK_EMAIL_KEY

    if wizard == "email_key":
        if text.startswith("http"):
            await update.message.reply_text(
                "Ye lagta hai base URL hai — ab API key bhejo:")
            return ASK_EMAIL_KEY
        if len(text) < 4:
            await update.message.reply_text("❌ Key bahut chhoti hai. Dobara bhejo:")
            return ASK_EMAIL_KEY
        url = context.user_data.get("email_base_url")
        s = STORE.get_settings()
        email = dict(s.get("email_api", {}))
        email["base_url"] = url
        email["api_key"] = text
        STORE.update_settings({"email_api": email})
        await update.message.reply_text(
            f"✅ Email API set (live):\nbase_url: {url}\napi_key: {text[:4]}...{text[-4:]}",
            reply_markup=menu_for(update.effective_user.id))
        context.user_data.pop("wizard", None)
        return ConversationHandler.END

    if wizard == "solver_mode":
        mode = text.lower()
        if mode not in ("frontdoor", "arkose"):
            await update.message.reply_text("❌ Mode frontdoor ya arkose hona chahiye, dobara bhejo:")
            return ASK_SOLVER_MODE
        context.user_data["solver_mode"] = mode
        context.user_data["wizard"] = "solver_url"
        await update.message.reply_text("✅ Mode set\n\nAb base_url bhejein:")
        return ASK_SOLVER_URL

    if wizard == "solver_url":
        if not text.startswith("http"):
            await update.message.reply_text(
                "❌ URL https:// se shuru hona chahiye, dobara bhejo.\n"
                "Agar ye key hai to pehle URL bhejo, phir key.")
            return ASK_SOLVER_URL
        context.user_data["solver_url"] = text.rstrip("/")
        context.user_data["wizard"] = "solver_key"
        await update.message.reply_text("✅ Step 2/3: base_url set\n\nAb api_key bhejein:")
        return ASK_SOLVER_KEY

    if wizard == "solver_key":
        if text.startswith("http"):
            await update.message.reply_text(
                "Ye lagta hai base URL hai — ab API key bhejo:")
            return ASK_SOLVER_KEY
        mode = context.user_data.get("solver_mode", "frontdoor")
        s = STORE.get_settings()
        solver = dict(s.get("solver", {}))
        solver["mode"] = mode
        if mode == "frontdoor":
            solver["frontdoor_base_url"] = context.user_data.get("solver_url", "")
            solver["frontdoor_api_key"] = text
        else:
            solver["arkose_base_url"] = context.user_data.get("solver_url", "")
            solver["arkose_api_key"] = text
        STORE.update_settings({"solver": solver})
        await update.message.reply_text(
            f"✅ Solver set (live):\nmode: {mode}\nbase_url: {context.user_data.get('solver_url','')}\n"
            f"api_key: {text[:4]}...{text[-4:]}",
            reply_markup=menu_for(update.effective_user.id))
        context.user_data.pop("wizard", None)
        return ConversationHandler.END

    if wizard == "sitekey_surl":
        context.user_data["sitekey_surl"] = text
        context.user_data["wizard"] = "sitekey_public"
        await update.message.reply_text("✅ surl set\n\nAb public_key bhejein:")
        return ASK_SITEKEY_PUBLIC

    if wizard == "sitekey_public":
        s = STORE.get_settings()
        solver = dict(s.get("solver", {}))
        solver["surl"] = context.user_data.get("sitekey_surl", "")
        solver["public_key"] = text
        STORE.update_settings({"solver": solver})
        await update.message.reply_text("✅ Sitekey set (live).",
                                        reply_markup=menu_for(update.effective_user.id))
        context.user_data.pop("wizard", None)
        return ConversationHandler.END

    if wizard == "gateway":
        s = STORE.get_settings()
        s["proxy_gateway"] = text
        STORE.update_settings({"proxy_gateway": text})
        await update.message.reply_text(f"✅ Gateway set: {text}",
                                        reply_markup=menu_for(update.effective_user.id))
        context.user_data.pop("wizard", None)
        return ConversationHandler.END

    # unknown wizard state
    await update.message.reply_text("Wizard state galat hai. /help dekho.")
    context.user_data.pop("wizard", None)
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("wizard", None)
    await update.message.reply_text("❌ Cancel ho gaya.", reply_markup=menu_for(update.effective_user.id))
    return ConversationHandler.END


async def route_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return
    text = (update.message.text or "").strip()
    if context.user_data.get("awaiting_proxy"):
        if text in MENU_ACTIONS:
            context.user_data.pop("awaiting_proxy", None)
        else:
            await handle_proxy_line(update, context)
            return
    action = MENU_ACTIONS.get(text)
    if not action:
        return
    handlers = {
        "claim_start": claim_start,
        "myaccounts_cmd": myaccounts_cmd,
        "referral_cmd": referral_cmd,
        "points_cmd": points_cmd,
        "panel_cmd": panel_cmd,
        "help_cmd": help_cmd,
        "addproxy_cmd": addproxy_cmd,
    }
    fn = handlers.get(action)
    if fn:
        await fn(update, context)


def build_application():
    token = CONFIG.get("bot_token", "")
    if not token or token.startswith("PASTE_"):
        print("FATAL: bot_token set karo config.json mein.")
        return None

    app = Application.builder().token(token).build()

    conv = ConversationHandler(
        entry_points=[
            CommandHandler("claim", claim_start),
            CommandHandler("setemailapi", setemailapi_cmd),
            CommandHandler("setsolver", setsolver_cmd),
            CommandHandler("setsitekey", setsitekey_cmd),
            CommandHandler("setgateway", setgateway_cmd),
        ],
        states={
            ASK_COUNTRY: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_country)],
            ASK_STATE: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_state)],
            CONFIRM: [MessageHandler(filters.TEXT & ~filters.COMMAND, confirm_claim)],
            ASK_EMAIL_URL: [MessageHandler(filters.TEXT & ~filters.COMMAND, wizard_text)],
            ASK_EMAIL_KEY: [MessageHandler(filters.TEXT & ~filters.COMMAND, wizard_text)],
            ASK_SOLVER_MODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, wizard_text)],
            ASK_SOLVER_URL: [MessageHandler(filters.TEXT & ~filters.COMMAND, wizard_text)],
            ASK_SOLVER_KEY: [MessageHandler(filters.TEXT & ~filters.COMMAND, wizard_text)],
            ASK_SITEKEY_SURL: [MessageHandler(filters.TEXT & ~filters.COMMAND, wizard_text)],
            ASK_SITEKEY_PUBLIC: [MessageHandler(filters.TEXT & ~filters.COMMAND, wizard_text)],
            ASK_GATEWAY: [MessageHandler(filters.TEXT & ~filters.COMMAND, wizard_text)],
        },
        fallbacks=[
            CommandHandler("cancel", cancel),
        ],
        allow_reentry=True,
    )
    app.add_handler(conv)
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("claim", claim_start))
    app.add_handler(CommandHandler("myaccount", myaccounts_cmd))
    app.add_handler(CommandHandler("referral", referral_cmd))
    app.add_handler(CommandHandler("points", points_cmd))
    app.add_handler(CommandHandler("panel", panel_cmd))
    app.add_handler(CommandHandler("setsolver", setsolver_cmd))
    app.add_handler(CommandHandler("setsitekey", setsitekey_cmd))
    app.add_handler(CommandHandler("setemailapi", setemailapi_cmd))
    app.add_handler(CommandHandler("setgateway", setgateway_cmd))
    app.add_handler(CommandHandler("addpoints", addpoints_cmd))
    app.add_handler(CommandHandler("setcost", setcost_cmd))
    app.add_handler(CommandHandler("addproxy", addproxy_cmd))
    app.add_handler(CommandHandler("proxies", proxies_cmd))
    app.add_handler(CommandHandler("delproxy", delproxy_cmd))
    app.add_handler(CommandHandler("cancelproxy", cancelproxy_cmd))
    app.add_handler(CommandHandler("testproxy", _do_test_proxy))  # not exposed as text cmd; keep for compat
    app.add_handler(CommandHandler("testsolver", _do_test_solver))
    app.add_handler(CommandHandler("testemail", _do_test_email))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, route_menu))

    async def unknown(update, context):
        if update.effective_user:
            try:
                await update.message.reply_text(
                    "Ye command nahi hai. /help dekho.",
                    reply_markup=menu_for(update.effective_user.id))
            except Exception:
                pass

    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, unknown))
    return app


def main():
    app = build_application()
    if app is None:
        return 1
    log.info("ThorData bot polling shuru...")
    app.run_polling(close_loop=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
