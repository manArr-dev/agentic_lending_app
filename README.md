# Agentic AI Lender

A multi-agent loan underwriting pipeline built on Claude (`claude-opus-5-5`).

```
Borrower request
  └─> Lender Agent (intake: amount / term / purpose)
        └─> Credit Agent ──(tool)──> Credit Bureau API (pull by SSN)
              └─> Identity Agent (application vs bureau file)
                    ├─ mismatch ─> Fraud Detection Agent ─> manual review ticket  ⛔ stop
                    └─ match ───> Income Agent (debt-to-income)
                                    └─> Risk Assessment Agent (lending guidelines)
                                          └─> Decision Agent ─> APPROVED / DENIED
```

| File | What it holds |
|---|---|
| `lender/config.py` | Model, effort, **lending guidelines** and APR tiers |
| `lender/tools.py` | Credit bureau client, DTI/payment math, identity/fraud/policy checks |
| `lender/agents.py` | Each agent's prompt, tools and report schema |
| `lender/agent_base.py` | Shared Claude tool-use loop with structured output |
| `lender/orchestrator.py` | Routing between agents and guardrails |
| `lender/data.py` | Mock applications and mock bureau records |

## Run

```bash
python -m venv .venv && .venv/Scripts/activate      # Windows (source .venv/bin/activate on macOS/Linux)
pip install -r requirements.txt
ant auth login        # or set ANTHROPIC_API_KEY
python main.py        # runs 3 demo applicants
python main.py APP-1001 "I need $10,000 over 24 months for a wedding"
pytest                # offline tests, no API calls
```

Demo applicants: `APP-1001` should be approved, `APP-1002` denied (low score, high DTI,
recent bankruptcy), `APP-1003` sent to manual review (SSN belongs to someone else).
Results go to `decisions/<id>.json`; review tickets go to `manual_reviews/`.

## Web app

A FastAPI backend (`web/`) serves a single-page dashboard (plain HTML/JS, no build step).

```bash
# in .env: ADMIN_EMAIL=..., ADMIN_PASSWORD=..., AUTH_SECRET=<long random string>
uvicorn web.app:app --reload
# open http://127.0.0.1:8000
```

- **Applicants** create an account, submit an application (loan request plus personal,
  income and debt details), and see their own applications in a table: application ID,
  SSN last 4, credit score, amount requested, date submitted, status and **reasons**.
- **The AI pipeline only recommends.** It runs in the background, then the application
  waits for an admin (`Awaiting review`, or `Manual review` if identity checks failed).
- **Admins** see every application with the applicant, the AI recommendation and the
  final **Decision**. Clicking a row opens the case file: applicant details, the AI
  recommendation and its reasons, fraud flags, every agent's report and the audit log.
  There the admin approves or denies and writes the reasons. The reasons are pre-filled
  from the AI's analysis when the admin agrees with it. Decisions can be revised later.
- Only after the admin decides does the applicant's status change to **Approved** or
  **Denied**, with the admin's reasons in the Reasons column.
- The only admin account is the one in `ADMIN_EMAIL`. Self-registration always creates
  an applicant account.

```
SUBMITTED -> PROCESSING -> AWAITING_REVIEW | MANUAL_REVIEW | ERROR -> APPROVED | DENIED (admin)
```

| File | What it holds |
|---|---|
| `web/app.py` | API routes, request validation, role checks |
| `web/auth.py` | scrypt password hashing, JWT tokens, `current_user` / `require_admin` |
| `web/db.py` | SQLite tables for users and applications (`lender.db`) |
| `web/worker.py` | Runs the agent pipeline for a submitted application |
| `web/static/` | Frontend |

Each role's access is enforced by the server, not just hidden in the UI. Applicant
endpoints never return the decision or more than the SSN's last 4 digits. A credit score
is only stored when the bureau file is confirmed to be the applicant's, so a
manual-review case never shows someone else's score.

To try it with the mock bureau, apply with a demo applicant's details from
`lender/data.py`, for example Maria Lopez, born 1988-04-12, SSN 900-11-1001,
42 Oak Street, Austin, TX 78701.

## Real credit bureau

Set `CREDIT_BUREAU_URL` (and `CREDIT_BUREAU_API_KEY`). The client POSTs `{"ssn": ...}`
and expects JSON with the same shape as the records in `lender/data.py`; adapt
`CreditBureauClient.pull_report` to your bureau's actual response format.

## Safeguards

- The full SSN is never sent to Claude. Tools are bound to the case server-side and
  return only the last 4 digits.
- DTI, payments and every policy rule are computed in Python, not by the model.
- If the Decision Agent tries to approve a loan that fails policy, the orchestrator
  overrides it to DENIED.
- An identity mismatch always opens a manual review ticket, even if the Fraud Agent
  doesn't open one.
- Prompts tell agents to ignore protected characteristics (ECOA/Reg B). This is a
  demo: get a fair-lending and compliance review before using it for real decisions.
# agentic_lending_app
