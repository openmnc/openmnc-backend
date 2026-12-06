# OpenMNC Backend API (`openmnc-backend`)

The official high-performance asynchronous REST API powering **OpenMNC LLP**'s company website, applicant tracking system, zero-storage media management, and content publishing engine.

---

## 🚀 Tech Stack

- **Framework:** FastAPI (Python 3.12)
- **Database Driver:** Motor (Async MongoDB Driver)
- **Database:** MongoDB Atlas (M0 Free Tier)
- **Authentication:** JWT (JSON Web Tokens) + Passlib (Bcrypt)
- **Media CDN:** Cloudinary (Zero-Storage Architecture)
- **Deployment:** Render (`render.yaml` native support)

---

## 📁 Repository Structure

```
backend/
├── models/             # Pydantic V2 data models and request/response schemas
│   ├── blog.py         # Blog posts, SEO metadata, reading times
│   ├── career.py       # Job postings & candidate applications
│   ├── contact.py      # Inquiries, lead tracking & source attribution
│   ├── service.py      # Core business vertical offerings
│   └── settings.py     # Global site settings, metrics & company contacts
├── routers/            # Modular FastAPI APIRouters
│   ├── auth.py         # Admin authentication (/api/auth)
│   ├── blogs.py        # Blog CRUD and SEO publishing (/api/blogs)
│   ├── careers.py      # Job listings & application submissions (/api/careers)
│   ├── contact.py      # Contact inquiry endpoints (/api/contact)
│   ├── media.py        # Cloudinary image upload pipeline (/api/media)
│   ├── services.py     # Service catalog endpoints (/api/services)
│   └── settings.py     # Site configuration (/api/settings)
├── auth.py             # JWT token issuance, password hashing & route dependencies
├── cloudinary_service.py # Direct-to-CDN media upload handling
├── database.py         # Async Motor connection lifecycle & collection helpers
├── google_service.py   # Google Sheets candidate sync & zero-storage resume helper
├── webhook_service.py  # Vercel / Netlify build webhook dispatchers
├── main.py             # Application entry point, CORS middleware & health check
├── seed.py             # Database initialization script
├── requirements.txt    # Production Python dependencies
├── Procfile            # Process file for cloud container runners
└── render.yaml         # One-click Render infrastructure-as-code
```

---

## ⚙️ Environment Variables

Create a `.env` file in the root of the `backend` directory (refer to `.env.example`).

> **Security Notice:** Never commit `.env` or credentials to version control. Set these variables via your cloud host's dashboard (e.g. Render Environment Variables).

| Variable Name | Required | Description |
|---|---|---|
| `MONGODB_URI` | **Yes** | MongoDB Atlas connection string (`mongodb+srv://...`) |
| `JWT_SECRET` | **Yes** | High-entropy secret key for signing admin JWT tokens |
| `JWT_ALGORITHM` | **Yes** | Hashing algorithm (default: `HS256`) |
| `JWT_EXPIRE_HOURS`| **Yes** | Token expiration window in hours (default: `72`) |
| `ADMIN_EMAIL` | **Yes** | Administrator email for login |
| `ADMIN_PASSWORD_HASH` | **Yes** | Bcrypt hash for the administrator account |
| `CLOUDINARY_CLOUD_NAME` | **Yes** | Cloudinary cloud account identifier |
| `CLOUDINARY_API_KEY` | **Yes** | Cloudinary public API key |
| `CLOUDINARY_API_SECRET` | **Yes** | Cloudinary secret API key |
| `GOOGLE_OAUTH_CLIENT_ID`| **Yes** | Google Cloud OAuth 2.0 Web Client ID for candidate authentication |
| `GOOGLE_APPS_SCRIPT_WEBHOOK_URL` | *Optional* | Webhook URL for real-time Google Sheets candidate mirroring |
| `VERCEL_DEPLOY_HOOK_URL` | *Optional* | Deploy hook triggering static regeneration when CMS content updates |
| `PORT` | *Optional* | Server listening port (default: `8000`) |

---

## 🛠️ Local Development & Setup

### 1. Prerequisites
- Python 3.10+ (Python 3.12 recommended)
- A running MongoDB Atlas cluster or local MongoDB instance

### 2. Setup Virtual Environment & Install Dependencies
```bash
python -m venv .venv
# Windows (PowerShell):
.venv\Scripts\Activate.ps1
# macOS/Linux:
source .venv/bin/activate

pip install -r requirements.txt
```

### 3. Initialize / Seed the Database
Populates the database with the initial 6 services, core site settings, sample AI blogs, and sets the admin credentials:
```bash
python seed.py
```

### 4. Run the Development Server
```bash
uvicorn main:app --reload --port 8000
```
- API Base: `http://localhost:8000`
- Interactive OpenAPI Docs: `http://localhost:8000/docs`
- ReDoc Docs: `http://localhost:8000/redoc`
- Health Check: `http://localhost:8000/ping`

---

## 🧪 Testing & Health Checks

Verify your deployment and endpoints using `curl` or PowerShell:
```bash
# Health check
curl http://localhost:8000/ping

# Check public services listing
curl http://localhost:8000/api/services

# Verify robots.txt
curl http://localhost:8000/robots.txt
```

---

## 🚢 Deployment (Render)

1. Connect this repository (`openmnc-backend`) to **Render**.
2. Select **Web Service** $\to$ Runtime: **Python 3**.
3. Build command: `pip install -r requirements.txt`
4. Start command: `uvicorn main:app --host 0.0.0.0 --port $PORT`
5. Configure all environment variables in the Render Environment Dashboard.


## Connected admin workspace (2026-12-06)

The only active admin is `frontend/src/pages/admin/`, served at `/admin/*`. The top-level `admin/` folder is unused. All workflow APIs are in this backend.

Implemented workflows:

- Jobs/internships: public opening state, deadlines, work mode, schedule, compensation ranges, paid/unpaid terms, skill tags, responsibilities, requirements, benefits, LOR/PPO/certificate/mentorship/bonus eligibility, selection stages and clauses. Publishing updates invalidate caches. Public listings use only saved records.
- Candidates: applications with resumes and segmentation details, private tracking codes, hiring stages, attributed HR activity history, offer-to-employee onboarding and safe application/resume deletion.
- Employees: joining/DOB/contact/emergency/schedule/pay/leave records, photo storage, tenure, onboarding/active/exited states and internship-to-full-time history. Activation requires two ID documents and an offer letter. Employees use an invited account to access `/admin/profile`, update basic details, upload their own IDs and claim rewards.
- Private storage: AES-256-GCM encryption for IDs, offer letters, bank/identity fields, company credentials and voucher codes. Documents are capped at 5 MB and stored encrypted in MongoDB; public profile/blog photos use Cloudinary. Only the owner can reveal/download confidential data, and every access is audited. Non-owner HR responses omit vault data, DOB and home address.
- Rewards: cash/gift card/physical gift, award month, amount/item, reason, eligibility, claim instructions, encrypted voucher, employee claims and manager fulfillment/cancellation. Award notifications use the durable outbox.
- Leads: searchable compact rows, context drawer, internal follow-up and assignment, outbound email history, provider receipt states and inbound conversation ingestion. Provider acceptance is never shown as confirmed delivery. Unknown send outcomes are preserved.
- Access/alerts: API-enforced per-action permissions, blog-category/site-key scopes, owner-only vault and team administration, instant revocation with token versions, and configurable event recipients. HR defaults exclude leads. Recipients are checked again before dispatch. Failed notifications can be explicitly retried; uncertain sends require provider review.
- Story studio: auto slug, answer-first excerpt, long-form structure tools, tables/callouts/code/inline images, cover/alt text, FAQ builder, preview, editorial readiness checks, side modules, reading time and a live published-story discovery feed. Editorial checks are guidance, not a search ranking guarantee.
- UI: shared public-site palette, light/dark appearance, responsive row/drawer layouts, keyboard focus handling, login password visibility and readable form/autofill surfaces.

Account repair also prevents employee password resets from overwriting the owner's credentials, consumes reset tokens once, limits OTP attempts and requires a bootstrap secret for first-time owner setup.

### Production configuration

Local `.env` contains newly generated `VAULT_MASTER_KEY` and `MAIL_WEBHOOK_SECRET` values. Never commit or display them. Copy them securely to the production backend environment and back up the vault key before storing real confidential records. The vault key must remain stable. Backend dependencies include `cryptography`.

Required existing settings: `MONGODB_URI`, `JWT_SECRET`, Cloudinary credentials, SMTP/Brevo sender credentials and `FRONTEND_URL`. Use `BREVO_API_KEY` for the HTTPS transactional API where SMTP is restricted. Set the production frontend's `VITE_API_URL` to the deployed backend.

### Transactional alerts

Set `BREVO_API_KEY`, `SMTP_FROM_EMAIL` (a verified OpenMNC sender), `SMTP_FROM_NAME`, `FRONTEND_URL=https://openmnc.com`, and `ADMIN_EMAIL` in the production backend environment. The sender address is also the Reply-To address for inquiry and application confirmations. Invite HR Operations, Sales and Counseling team members from the active admin panel, or add specific alert addresses under **Team, roles & alerts → Permissions & notification routing**. Applications route to HR, business leads to Sales, and career guidance leads to Counseling; the owner is copied by default. Each alert includes a record link. Brevo acceptance IDs and failures appear in backend logs and the admin notification activity list. Register the authenticated delivery webhook to distinguish accepted messages from delivered, bounced or spam events.

Set `ADMIN_EMAIL=amit@openmnc.com` in production if that is the owner's mailbox. All business and career guidance leads always alert this address. Candidate application and status alerts go to active HR Operations and Admin recipients, plus any explicitly configured addresses. Tier 2 Editors receive a separate brief hiring activity notice without applicant name, email or record link. The candidate confirmation includes the private tracking code. Candidates can use that code or request a 15-minute email OTP from the tracker; a verified OTP grants a 30-minute candidate-only session. Admin and candidate OTP messages are queued without waiting for mail transport, and backend logs record provider acceptance IDs and sending time. Inbox placement cannot be guaranteed by the application: inspect Brevo's transactional logs for deferred or blocked delivery and authenticate the sending domain before diagnosing mailbox filtering.

### Resume preview and Cloudinary PDF access

Candidate PDF and image resumes preview in the admin panel through the authenticated `/api/careers/admin/applications/{id}/resume` endpoint; download is a separate action. Legacy resume assets are resolved from their stored Cloudinary public ID. If Cloudinary returns `401 deny or ACL failure` for PDF files, enable **Allow delivery of PDF and ZIP files** in the relevant Cloudinary product environment's Security settings. Cloudinary disables this delivery by default on free accounts; a previously denied URL may remain cached briefly. The backend must have `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, and `CLOUDINARY_API_SECRET` configured. Do not put these credentials in frontend environment variables.

Register authenticated provider callbacks after deploying the backend:

- Delivery events: `POST /api/admin/workspace/mail/events`. Supports `delivered`, `hard_bounce`, `soft_bounce`, `blocked`, `spam`, `invalid_email`, `deferred`, `opened`, `click`, `request`, correlated by `message-id`/`messageId`, with an `X-Mailin-custom` workspace correlation fallback for SMTP. See the [Brevo transactional webhook specification](https://developers.brevo.com/docs/transactional-webhooks).
- Incoming email: `POST /api/admin/workspace/mail/inbound`. Accepts Brevo `items[]` with `From.Address`, `Subject`, `RawTextBody`, `MessageId`, or a relay body `{from_email, subject, text, message_id}`. Match `InReplyTo` to the original conversation when available, otherwise match the sender to their newest inquiry; duplicate provider IDs are ignored. See the [Brevo inbound payload specification](https://developers.brevo.com/docs/inbound-parse-webhooks).
- Authenticate callbacks with `X-Webhook-Secret: <MAIL_WEBHOOK_SECRET>` or `Authorization: Bearer <MAIL_WEBHOOK_SECRET>`. A forwarding relay can add this header if needed. Do not put secrets into public frontend code.

Incoming mail requires routing/forwarding from the actual receiving mailbox or Brevo inbound setup. Deploying an endpoint does not automatically connect an existing mailbox. Delivery events require registration with the sending provider. Sender-domain verification, DKIM/SPF/DMARC and mailbox reputation must be configured in the provider/DNS account; no app can guarantee that recipients will never classify a message as spam.

Run the FastAPI app with its lifespan enabled so the notification worker processes the durable queue. Inspect Team, roles & alerts for provider states and retry confirmed failures. Initial owner setup, if ever needed, additionally requires `ADMIN_SETUP_SECRET` and matching `X-Setup-Secret`; existing owners continue using normal login/recovery.

### Verification

From backend: `python -m unittest discover -s tests -v`. From frontend: `npx playwright test tests/admin-portal.spec.js tests/workspace.spec.js` and `npm run build`.

Final verification: **39 backend regression tests**, **19 browser tests** across 390/768/1440 pixels and both appearances, the production frontend build, and the live isolated integration harness passed. Browser tests also measured login input contrast and submitted job/story/employee/lead forms.

The live integration harness in `scratch/verify_complete_workspace.py` exercises a separate temporary MongoDB database and removes it afterward. Mail dispatch is stubbed so it never contacts real recipients. It verified application-to-onboarding, encrypted documents/vault, activation, gift claim/fulfillment, employee self-service, HR privacy, full-time conversion, lead conversation storage, authenticated delivery/inbound events and notification dispatch logging. Production records were not modified by these checks.
