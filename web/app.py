"""Web API + frontend for the agentic lender.

Run:  uvicorn web.app:app --reload
Then open http://127.0.0.1:8000
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from lender import config  # importing lender also loads .env
from lender.tools import mask_ssn

from . import auth, db, worker

STATIC_DIR = Path(__file__).resolve().parent / "static"
G = config.LENDING_GUIDELINES


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    auth.ensure_admin_from_env()
    # Runs that were in flight when the server stopped will never finish; surface them.
    for row in db.list_applications():
        if row["status"] in ("SUBMITTED", "PROCESSING"):
            db.update_application(row["id"], status="ERROR", error="Interrupted by server restart",
                                  updated_at=worker._now())
    yield


app = FastAPI(title="Agentic AI Lender", lifespan=lifespan)


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class RegisterIn(BaseModel):
    email: str = Field(max_length=254)
    full_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=8, max_length=128)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        if not EMAIL_RE.match(v.strip()):
            raise ValueError("Enter a valid email address")
        return v.strip().lower()


class LoginIn(BaseModel):
    email: str
    password: str


class UserOut(BaseModel):
    id: int
    email: str
    full_name: str
    role: Literal["user", "admin"]


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class ApplicationIn(BaseModel):
    first_name: str = Field(min_length=1, max_length=60)
    last_name: str = Field(min_length=1, max_length=60)
    date_of_birth: date
    ssn: str
    address: str = Field(min_length=5, max_length=200)
    employer: str = Field(min_length=1, max_length=120)
    years_employed: float = Field(ge=0, le=60)
    gross_monthly_income: float = Field(gt=0, le=1_000_000)
    other_monthly_debt_payments: float = Field(ge=0, le=1_000_000)
    loan_amount: float = Field(ge=G["min_loan_amount"], le=G["max_loan_amount"])
    term_months: int
    purpose: str = Field(min_length=2, max_length=200)

    @field_validator("ssn")
    @classmethod
    def _ssn(cls, v: str) -> str:
        digits = re.sub(r"[\s-]", "", v)
        if not re.fullmatch(r"\d{9}", digits):
            raise ValueError("SSN must be 9 digits")
        return f"{digits[:3]}-{digits[3:5]}-{digits[5:]}"

    @field_validator("term_months")
    @classmethod
    def _term(cls, v: int) -> int:
        if v not in G["allowed_terms_months"]:
            raise ValueError(f"Term must be one of {G['allowed_terms_months']}")
        return v

    @field_validator("date_of_birth")
    @classmethod
    def _adult(cls, v: date) -> date:
        today = date.today()
        age = today.year - v.year - ((today.month, today.day) < (v.month, v.day))
        if not 18 <= age <= 120:
            raise ValueError("Applicant must be at least 18 years old")
        return v


class ApplicationOut(BaseModel):
    """What an applicant sees about their own application."""
    id: str
    ssn_last4: str
    credit_score: int | None
    loan_amount: float
    term_months: int
    purpose: str
    submitted_at: str
    status: str
    # Filled in only once an admin has approved or denied the application.
    reasons: list[str] = []
    reviewed_at: str | None = None


class AdminApplicationOut(ApplicationOut):
    """Admin view: the applicant view plus who applied, the AI recommendation and the decision."""
    user_id: int
    full_name: str
    email: str
    decision: Literal["APPROVED", "DENIED"] | None
    ai_decision: Literal["APPROVED", "DENIED"] | None = None
    reviewed_by: str | None = None
    error: str | None = None
    updated_at: str | None


class CaseFileOut(BaseModel):
    application: AdminApplicationOut
    applicant: dict           # what the applicant entered, SSN masked
    case: dict | None         # pipeline case file: agent reports, recommendation, audit log


class DecisionIn(BaseModel):
    decision: Literal["APPROVED", "DENIED"]
    reasons: list[str] = Field(min_length=1, max_length=20)

    @field_validator("reasons")
    @classmethod
    def _reasons(cls, v: list[str]) -> list[str]:
        v = [r.strip() for r in v if r.strip()]
        if not v:
            raise ValueError("Give at least one reason for the decision")
        if any(len(r) > 500 for r in v):
            raise ValueError("Each reason must be 500 characters or fewer")
        return v


def _request_text(amount: float, term_months: int, purpose: str) -> str:
    """Borrower request in the free-text form the Lender intake agent expects."""
    return f"I'd like to borrow ${amount:,.2f} over {term_months} months for {purpose}."


def _user_out(u: dict) -> UserOut:
    return UserOut(id=u["id"], email=u["email"], full_name=u["full_name"], role=u["role"])


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
@app.post("/api/auth/register", response_model=TokenOut, status_code=201)
def register(body: RegisterIn):
    try:
        # Self-registration always creates a regular user; admins come from ADMIN_EMAIL.
        user = db.create_user(body.email, body.full_name, auth.hash_password(body.password), "user")
    except sqlite3.IntegrityError:
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists")
    return TokenOut(access_token=auth.issue_token(user), user=_user_out(user))


@app.post("/api/auth/login", response_model=TokenOut)
def login(body: LoginIn):
    user = auth.authenticate(body.email, body.password)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Incorrect email or password")
    return TokenOut(access_token=auth.issue_token(user), user=_user_out(user))


@app.get("/api/auth/me", response_model=UserOut)
def me(user: dict = Depends(auth.current_user)):
    return _user_out(user)


@app.get("/api/loan-options")
def loan_options():
    return {"min_amount": G["min_loan_amount"], "max_amount": G["max_loan_amount"],
            "terms_months": G["allowed_terms_months"]}


# ---------------------------------------------------------------------------
# Applicant endpoints
# ---------------------------------------------------------------------------
@app.get("/api/applications", response_model=list[ApplicationOut])
def my_applications(user: dict = Depends(auth.current_user)):
    return db.list_applications(user_id=user["id"])


@app.post("/api/applications", response_model=ApplicationOut, status_code=201)
def submit_application(body: ApplicationIn, background: BackgroundTasks,
                       user: dict = Depends(auth.current_user)):
    if user["role"] != "user":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only applicants can submit applications")

    app_id = f"APP-{secrets.token_hex(4).upper()}"
    application = {
        "applicant": {
            "first_name": body.first_name.strip(),
            "last_name": body.last_name.strip(),
            "date_of_birth": body.date_of_birth.isoformat(),
            "ssn": body.ssn,
            "address": body.address.strip(),
        },
        "employment": {"employer": body.employer.strip(), "years_employed": body.years_employed},
        "gross_monthly_income": body.gross_monthly_income,
        "other_monthly_debt_payments_declared": body.other_monthly_debt_payments,
    }
    submitted_at = datetime.now().isoformat(timespec="seconds")
    db.create_application(app_id, user["id"], application, body.loan_amount,
                          body.term_months, body.purpose.strip(), submitted_at)

    background.add_task(worker.run_underwriting, app_id,
                        _request_text(body.loan_amount, body.term_months, body.purpose.strip()))

    return db.get_application(app_id)


# ---------------------------------------------------------------------------
# Admin endpoints
# ---------------------------------------------------------------------------
@app.get("/api/admin/applications", response_model=list[AdminApplicationOut])
def all_applications(_: dict = Depends(auth.require_admin)):
    return db.list_applications()


def _admin_row(app_id: str) -> dict:
    row = db.get_application(app_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Application not found")
    return row


@app.get("/api/admin/applications/{app_id}", response_model=CaseFileOut)
def case_file(app_id: str, _: dict = Depends(auth.require_admin)):
    row = _admin_row(app_id)
    applicant, case = db.get_case_detail(app_id)
    applicant["applicant"]["ssn"] = mask_ssn(applicant["applicant"]["ssn"])
    return CaseFileOut(application=row, applicant=applicant, case=case)


@app.put("/api/admin/applications/{app_id}/decision", response_model=AdminApplicationOut)
def decide(app_id: str, body: DecisionIn, admin: dict = Depends(auth.require_admin)):
    row = _admin_row(app_id)
    if row["status"] in ("SUBMITTED", "PROCESSING"):
        raise HTTPException(status.HTTP_409_CONFLICT, "Underwriting is still running for this application")
    now = worker._now()
    # Admins can revise a decision; the applicant always sees the latest one.
    db.update_application(app_id, status=body.decision, decision=body.decision,
                          reasons=json.dumps(body.reasons), reviewed_by=admin["id"],
                          reviewed_at=now, updated_at=now)
    return db.get_application(app_id)


@app.post("/api/admin/applications/{app_id}/retry", status_code=202)
def retry_application(app_id: str, background: BackgroundTasks, _: dict = Depends(auth.require_admin)):
    row = _admin_row(app_id)
    if row["status"] != "ERROR":
        raise HTTPException(status.HTTP_409_CONFLICT, "Only failed applications can be retried")
    db.update_application(app_id, status="SUBMITTED", error=None, updated_at=worker._now())
    background.add_task(worker.run_underwriting, app_id,
                        _request_text(row["loan_amount"], row["term_months"], row["purpose"]))
    return {"status": "SUBMITTED"}


# ---------------------------------------------------------------------------
# Frontend (single-page app)
# ---------------------------------------------------------------------------
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")
