# ERP Assistant

A responsive web app where every ERP user can ask questions in plain language and run
the organisation's standard reports. It signs users in through the ERP itself and acts
with **their own ERP session**, so it can never see or do more than the user could in the
ERP. ERPNext is the first supported ERP; the design keeps other ERPs pluggable.

**v1 is read-only.** It cannot create, change, submit or delete anything.

## How it works

```
Browser (phone / desktop)
   │  HttpOnly session cookie only (no ERP password or token stored in the browser)
   ▼
ERP Assistant (FastAPI)
   ├─ Login ───────────────► ERPNext /api/method/login  (user's email + password)
   ├─ Claude agent (tools) ─► read-only ERP adapter ─► ERPNext REST API as that user
   ├─ Fixed reports ───────► same adapter, coded rules, Excel output with SUBTOTAL rows
   └─ SQLite + files: saved questions, user uploads, admin reference data (TEAM_REF ...)
```

* **ERP adapter layer** (`app/adapters/`): the rest of the app only uses a generic interface
  (`login`, `list_records`, `get_record`, `count`, `describe`, `run_report`). To support another
  ERP, add one adapter class and register it in `app/adapters/__init__.py`.
* **Role-aware assistant** (`config/roles.json`): ERP roles map to profiles (Management, Sales,
  Accounts, Stock, Purchasing, HR, Employee) that set the assistant's focus and starter questions.
  ERPNext still enforces what data each person can read.
* **Fixed reports** (`app/reports/`): recurring reports are coded and tested so the numbers are
  identical on every run. The AI can start them but never computes them. Available: **Pipeline**,
  **Stock ageing & free stock**, **Stock allocation (MEA / India)**, **Sales target & performance**,
  **Monthly dashboard** and **Free stock offer to customers**. Guessed field names and business-rule
  assumptions are listed in [docs/REPORT_ASSUMPTIONS.md](docs/REPORT_ASSUMPTIONS.md).
* **Ad-hoc questions**: Claude answers with tables and links back into ERPNext. Any result table
  with 5+ rows can be downloaded as Excel, and any question can be saved and re-run in one click.
* **Smart model routing** (`app/agent/router.py`): a quick Claude Haiku check classifies each
  question. Simple lookups run on Haiku, everyday questions on Sonnet, and only complex analysis on
  Opus. Models, effort levels and the highest allowed tier are set in `.env`; each answer shows the
  model used, and the server log records the route and token usage (including cache hits).
* **Prompt caching**: tool definitions, the system prompt and the conversation so far are cached, so
  each tool step and follow-up question re-reads them at a fraction of the price.
* **Uploads**: users can upload Excel files and ask about them alongside ERP data. Admins upload
  reference data (TEAM_REF, targets, stock-share contacts) used by reports.

### Security notes

* ERPNext passwords are only forwarded to ERPNext's login endpoint and never stored or logged.
* Each user gets a separate server-side HTTP client holding only their ERPNext session cookie.
* Session cookie is HttpOnly, `SameSite=Strict`, `Secure` (behind HTTPS); state-changing calls also
  need a per-session CSRF token. Failed logins are rate-limited.
* Strict Content-Security-Policy; assistant replies are rendered through an escaping Markdown renderer.
* The Anthropic API key lives only in the server's `.env`. ERP data in questions is sent to the
  Anthropic API to generate answers; confirm this is acceptable for your organisation before go-live.

## Deploy on an Ubuntu VPS (Contabo)

You need: the server's public IP, SSH access, an Anthropic API key, and your ERPNext site URL.

```bash
# 1. Install Docker (official script)
curl -fsSL https://get.docker.com | sudo sh

# 2. Get the code (private repo: use a GitHub deploy key or `gh auth login` on the server)
git clone git@github.com:sureshmblr/erp-assistant.git
cd erp-assistant

# 3. Configure
cp .env.example .env
nano .env
#   ERP_BASE_URL=https://<your-site>.frappe.cloud
#   ANTHROPIC_API_KEY=<key>
#   SITE_ADDRESS=<your-ip-with-dashes>.sslip.io     e.g. 203-0-113-10.sslip.io
#   APP_UID / APP_GID = output of `id -u` / `id -g` (so the app can write ./data)
#   (sslip.io maps that name to your IP, so Caddy can get a free HTTPS certificate
#    without buying a domain. Later just set SITE_ADDRESS=assistant.yourcompany.com.)

# 4. Open the firewall for web traffic (if ufw is enabled)
sudo ufw allow 80,443/tcp

# 5. Start
sudo docker compose up -d --build
sudo docker compose logs -f app      # Ctrl+C to stop following
```

Open `https://<your-ip-with-dashes>.sslip.io` and sign in with an ERPNext email and password.

**Update to a new version:** `git pull && sudo docker compose up -d --build`

**Check routing and cost:** `sudo docker compose logs app | grep -E "route|usage"`

### First-time checks

1. Sign in as an admin (role `System Manager`) and upload **TEAM_REF**, the **targets** file
   (PM_CH_REF_DATA) and the **stock-share contact list** (SHRSTCK) under *Reference data*.
2. Run the **Pipeline report**. Any ERPNext field the report can't find is listed in the reply and in
   a *Notes* sheet. Fix the names in `config/field_map.json` (custom fields usually start with
   `custom_`; see *Customize Form > Quotation* in ERPNext), then `sudo docker compose restart app`.
3. Sign in as a normal sales user and check they only see their own permitted data.

## Configuration files (`config/`)

| File | Purpose |
|---|---|
| `field_map.json` | ERPNext field names used by fixed reports (custom fields live here) |
| `report_rules.json` | Exclusions, India companies, skip lists, margin rules and overrides |
| `roles.json` | ERP role → assistant profile and starter questions |
| `org.json` | Company currency, USD rate (3.67), pipeline start date |
| `org_context.md` | Free-text business rules given to the assistant |

Environment variables are documented in `.env.example`.

## Development

```bash
pip install -r requirements-dev.txt
pytest                          # runs against a simulated ERPNext, no network needed
python scripts/demo_server.py   # UI demo at http://127.0.0.1:8765 (boss@example.com / boss-pass)
```

## Roadmap

1. Check the fixed reports against real data and confirm the items in docs/REPORT_ASSUMPTIONS.md;
   India quotation evaluation workbook.
2. Charts in answers and a personal dashboard of saved questions.
3. Confirmed write actions (create drafts) once read-only use is proven.
4. Further ERP adapters.
