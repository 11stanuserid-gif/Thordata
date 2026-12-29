# ThorData Proxy Bot

Telegram bot: referral points -> 100MB proxy claim. Admin panel configures solver,
email API and proxy gateway. Claim flow: country/state buttons -> confirm ->
proxy delivered in the bot (from admin proxy pool, or backend account creation).

## Run

```sh
cd thor-proxy-bot
python3 -m py_compile storage.py solver.py email_api.py service.py bot.py test_mock.py
python3 bot.py
```

Set `bot_token` in config.json first (refuses to start if still `PASTE_`).

Offline flow test (fake email/ThorData/solver server, no real accounts):

```sh
python3 test_mock.py
```

## Proxy pool (admin)

Admin pushes ready-made proxy lines instead of / in addition to account creation:

- `/addproxy` (or ➕ Add Proxy button) — send a line `http://user:pass@host:port`.
  The bot live-tests it (IP check through the proxy). Pass -> saved to the pool
  with confirmation; fail -> rejected, nothing saved.
- `/proxies` — pool list (passwords masked, IP shown).
- `/delproxy <id>` — remove a line.

Claim flow: pool line available -> user gets it for 1 point. Pool empty ->
falls back to account creation. Admin claims are unlimited (no points).

## First-time setup (admin)

1. `/panel` -> use commands:
   - `/setemailapi <base_url> <api_key>` — disposable email + OTP API
   - `/setsolver frontdoor <base_url> <api_key>` — token solver (front-door /solve)
     or `/setsolver arkose <base_url> <api_key>` plus `/setsitekey <surl> <public_key>`
   - `/setgateway <host:port>` — proxy gateway (default pr.thordata.net:9999)
2. `/stats` is inside `/panel` -> Stats button. Check Email/Solver OK.
3. `/claim` -> country buttons (India first, Next/Search) -> state buttons
   (Any State/Search) -> Confirm. Proxy URL arrives in the bot.
   1 point is reserved; failed claims refund.

## Referral

Each user gets a code/link. When a new user starts with `?start=CODE`, the referrer
gets `points_per_referral` (default 1). One referral per new user, no self-referral.

## Points

- Claim cost `claim_cost_points` (default 1).
- Point is deducted (reserve) when claim starts, refunded on failure.
- `/addpoints <user_id> <delta> <reason>` for manual adjustments (admin).

## Data

`thor_data.json` (or `data_file` in config) stores users, claims, ledger, settings.
Admin settings changes live here; config.json is only defaults.

## Notes / assumptions

- Account creation uses ThorData endpoints (`/user/send_email_code`, `/user/register`,
  `/user/login`, `/proxy-users/create-user`) through the arkose proxy service with
  country/state. Front-door `/solve` supplies the cf_token.
- If your real backend creates accounts instead, replace `service.create_account`
  with a call to that backend; the claim/refund/storage flow stays the same.
- `use_proxy: false` sends requests directly (no country/state routing).
- File permissions: `chmod 600 config.json thor_data.json` (contains credentials).