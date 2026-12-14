"""Tools the agents can call, plus the credit bureau API client.

Design rules:
  * The full SSN never goes to the model. Tools look it up from the case file
    on the server side; the model only ever sees the last 4 digits.
  * Anything that decides eligibility (DTI, payments, policy checks) is plain
    deterministic Python, so results are reproducible and auditable.
"""

from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

from . import config
from .data import APPLICATIONS, BUREAU_RECORDS


# ---------------------------------------------------------------------------
# Case file: shared state that flows from agent to agent
# ---------------------------------------------------------------------------
@dataclass
class LoanCase:
    application_id: str
    loan_amount: float
    term_months: int
    purpose: str
    application: dict
    credit_report: dict | None = None
    identity_check: dict | None = None
    fraud_screen: dict | None = None
    manual_review_ticket: dict | None = None
    dti: dict | None = None
    guideline_evaluation: dict | None = None
    agent_reports: dict = field(default_factory=dict)
    audit_log: list = field(default_factory=list)

    def log(self, actor: str, event: str, detail: Any = None) -> None:
        self.audit_log.append(
            {"ts": datetime.now().isoformat(timespec="seconds"), "actor": actor,
             "event": event, "detail": detail}
        )


def load_case(application_id: str, loan_amount: float, term_months: int, purpose: str) -> LoanCase:
    if application_id not in APPLICATIONS:
        raise KeyError(f"Unknown application {application_id}")
    return LoanCase(application_id, loan_amount, term_months, purpose, APPLICATIONS[application_id])


def mask_ssn(ssn: str) -> str:
    return f"***-**-{ssn[-4:]}"


def applicant_summary(case: LoanCase) -> dict:
    """Application data safe to show the model (SSN masked)."""
    app = json.loads(json.dumps(case.application))
    app["applicant"]["ssn"] = mask_ssn(app["applicant"]["ssn"])
    return app


# ---------------------------------------------------------------------------
# Credit bureau API client
# ---------------------------------------------------------------------------
class CreditBureauError(Exception):
    pass


class CreditBureauClient:
    """Pulls a credit report by SSN.

    If CREDIT_BUREAU_URL is set, POSTs {"ssn": ...} to that endpoint with a
    bearer token. Otherwise it serves records from the local mock database.
    """

    def __init__(self, url: str | None = config.CREDIT_BUREAU_URL,
                 api_key: str | None = config.CREDIT_BUREAU_API_KEY):
        self.url = url
        self.api_key = api_key

    def pull_report(self, ssn: str) -> dict:
        if self.url:
            req = urllib.request.Request(
                self.url,
                data=json.dumps({"ssn": ssn}).encode(),
                headers={"Content-Type": "application/json",
                         "Authorization": f"Bearer {self.api_key or ''}"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return json.loads(resp.read())
            except Exception as e:  # network / HTTP errors surface to the agent
                raise CreditBureauError(f"Bureau request failed: {e}") from e
        record = BUREAU_RECORDS.get(ssn)
        if record is None:
            raise CreditBureauError("No credit file found for this SSN (thin/no file).")
        return json.loads(json.dumps(record))


# ---------------------------------------------------------------------------
# Deterministic calculations
# ---------------------------------------------------------------------------
def monthly_payment(principal: float, annual_rate: float, term_months: int) -> float:
    r = annual_rate / 12
    if r == 0:
        return round(principal / term_months, 2)
    return round(principal * r / (1 - (1 + r) ** -term_months), 2)


def rate_for_score(score: int) -> float | None:
    for min_score, apr in config.RATE_TIERS:
        if score >= min_score:
            return apr
    return None


_ADDR_ABBREV = {"street": "st", "avenue": "ave", "road": "rd", "drive": "dr",
                "apartment": "apt", "boulevard": "blvd", "lane": "ln"}


def _norm(text: str) -> str:
    words = re.sub(r"[^a-z0-9 ]", " ", text.lower()).split()
    return " ".join(_ADDR_ABBREV.get(w, w) for w in words)


def compare_identity_fields(application: dict, report: dict) -> dict:
    a = application["applicant"]
    name_match = (_norm(a["first_name"]) == _norm(report["name"]["first"])
                  and _norm(a["last_name"]) == _norm(report["name"]["last"]))
    dob_match = a["date_of_birth"] == report["date_of_birth"]
    addr_match = any(_norm(a["address"]) == _norm(x) for x in report["addresses"])
    ssn_valid = report.get("ssn_status") == "valid"
    mismatches = [k for k, ok in [("name", name_match), ("date_of_birth", dob_match),
                                  ("address", addr_match), ("ssn_status", ssn_valid)] if not ok]
    return {
        "name_match": name_match,
        "date_of_birth_match": dob_match,
        "address_match": addr_match,
        "ssn_status": report.get("ssn_status"),
        "mismatched_fields": mismatches,
        "all_match": not mismatches,
    }


def total_bureau_debt_payments(report: dict) -> float:
    return float(sum(t.get("monthly_payment") or 0 for t in report["tradelines"])
                 + (report.get("housing_payment_reported") or 0))


def credit_utilization(report: dict) -> float | None:
    revolving = [t for t in report["tradelines"] if t.get("limit")]
    limit = sum(t["limit"] for t in revolving)
    return round(sum(t["balance"] for t in revolving) / limit, 3) if limit else None


# ---------------------------------------------------------------------------
# Tool implementations, bound to one case
# ---------------------------------------------------------------------------
REVIEW_DIR = Path(__file__).resolve().parent.parent / "manual_reviews"


class CaseTools:
    """Every tool method returns a JSON-serialisable dict."""

    def __init__(self, case: LoanCase, bureau: CreditBureauClient | None = None):
        self.case = case
        self.bureau = bureau or CreditBureauClient()

    # --- Credit agent -----------------------------------------------------
    def pull_credit_report(self) -> dict:
        ssn = self.case.application["applicant"]["ssn"]
        report = self.bureau.pull_report(ssn)
        self.case.credit_report = report
        self.case.log("credit_bureau_api", "report_pulled", {"ssn": mask_ssn(ssn)})
        return {"ssn": mask_ssn(ssn), **report,
                "revolving_utilization": credit_utilization(report)}

    # --- Identity agent ---------------------------------------------------
    def compare_identity(self) -> dict:
        if not self.case.credit_report:
            raise RuntimeError("Credit report not pulled yet.")
        result = compare_identity_fields(self.case.application, self.case.credit_report)
        self.case.identity_check = result
        return result

    # --- Fraud agent ------------------------------------------------------
    def run_fraud_screening(self) -> dict:
        rep, app = self.case.credit_report, self.case.application
        ident = self.case.identity_check or compare_identity_fields(app, rep)
        signals, score = [], 0
        if rep.get("ssn_status") != "valid":
            signals.append(f"SSN status is '{rep.get('ssn_status')}'"); score += 50
        if not ident["date_of_birth_match"]:
            signals.append("Date of birth does not match bureau"); score += 25
        if not ident["name_match"]:
            signals.append("Name does not match bureau"); score += 25
        if not ident["address_match"]:
            signals.append("Address not found in bureau address history"); score += 10
        if rep.get("hard_inquiries_6mo", 0) >= 5:
            signals.append(f"{rep['hard_inquiries_6mo']} hard inquiries in 6 months (velocity)"); score += 10
        for alert in rep.get("fraud_alerts", []):
            signals.append(f"Bureau fraud alert: {alert}"); score += 20
        result = {"fraud_risk_score": min(score, 100), "signals": signals}
        self.case.fraud_screen = result
        return result

    def open_manual_review(self, reason: str, priority: str) -> dict:
        ticket = {
            "ticket_id": f"MR-{self.case.application_id}-{datetime.now():%Y%m%d%H%M%S}",
            "application_id": self.case.application_id,
            "priority": priority,
            "reason": reason,
            "status": "open",
            "fraud_screen": self.case.fraud_screen,
            "identity_check": self.case.identity_check,
        }
        REVIEW_DIR.mkdir(exist_ok=True)
        (REVIEW_DIR / f"{ticket['ticket_id']}.json").write_text(json.dumps(ticket, indent=2))
        self.case.manual_review_ticket = ticket
        self.case.log("fraud_agent", "manual_review_opened", ticket["ticket_id"])
        return {"ticket_id": ticket["ticket_id"], "status": "open"}

    # --- Income agent -----------------------------------------------------
    def get_income_and_debts(self) -> dict:
        app, rep = self.case.application, self.case.credit_report
        return {
            "gross_monthly_income": app["gross_monthly_income"],
            "employment": app["employment"],
            "declared_monthly_debt_payments": app["other_monthly_debt_payments_declared"],
            "bureau_tradeline_payments": [
                {"type": t["type"], "monthly_payment": t["monthly_payment"]} for t in rep["tradelines"]],
            "bureau_housing_payment": rep.get("housing_payment_reported"),
            "bureau_total_monthly_debt_payments": total_bureau_debt_payments(rep),
        }

    def calculate_dti(self) -> dict:
        app, rep, case = self.case.application, self.case.credit_report, self.case
        income = app["gross_monthly_income"]
        bureau_debt = total_bureau_debt_payments(rep)
        declared = app["other_monthly_debt_payments_declared"]
        existing = max(bureau_debt, declared)  # conservative: use the larger figure
        apr = rate_for_score(rep["credit_score"]) or config.RATE_TIERS[-1][1]
        new_payment = monthly_payment(case.loan_amount, apr, case.term_months)
        result = {
            "gross_monthly_income": income,
            "existing_monthly_debt_used": existing,
            "existing_debt_source": "bureau" if bureau_debt >= declared else "declared",
            "assumed_apr": apr,
            "proposed_monthly_payment": new_payment,
            "front_dti_existing_only": round(existing / income, 4),
            "back_end_dti_with_new_loan": round((existing + new_payment) / income, 4),
            "loan_to_annual_income": round(case.loan_amount / (income * 12), 4),
        }
        self.case.dti = result
        return result

    # --- Risk agent -------------------------------------------------------
    def get_lending_guidelines(self) -> dict:
        return {**config.LENDING_GUIDELINES,
                "rate_tiers": [{"min_score": s, "apr": r} for s, r in config.RATE_TIERS]}

    def evaluate_guidelines(self) -> dict:
        g, rep, dti, case = config.LENDING_GUIDELINES, self.case.credit_report, self.case.dti, self.case
        if dti is None:
            dti = self.calculate_dti()
        cutoff_year = date.today().year - g["bankruptcy_lookback_years"]
        recent_bk = [b for b in rep["bankruptcies"] if int(b["discharged"][:4]) >= cutoff_year]
        util = credit_utilization(rep)

        def rule(name, passed, actual, limit):
            return {"rule": name, "passed": bool(passed), "actual": actual, "requirement": limit}

        rules = [
            rule("min_credit_score", rep["credit_score"] >= g["min_credit_score"],
                 rep["credit_score"], f">= {g['min_credit_score']}"),
            rule("max_dti_ratio", dti["back_end_dti_with_new_loan"] <= g["max_dti_ratio"],
                 dti["back_end_dti_with_new_loan"], f"<= {g['max_dti_ratio']}"),
            rule("max_loan_to_annual_income", dti["loan_to_annual_income"] <= g["max_loan_to_annual_income"],
                 dti["loan_to_annual_income"], f"<= {g['max_loan_to_annual_income']}"),
            rule("max_recent_delinquencies", rep["delinquencies_30d_24mo"] <= g["max_recent_delinquencies"],
                 rep["delinquencies_30d_24mo"], f"<= {g['max_recent_delinquencies']}"),
            rule("no_recent_bankruptcy", not recent_bk, recent_bk or "none",
                 f"none discharged since {cutoff_year}"),
            rule("max_credit_utilization", util is None or util <= g["max_credit_utilization"],
                 util, f"<= {g['max_credit_utilization']}"),
            rule("loan_amount_range", g["min_loan_amount"] <= case.loan_amount <= g["max_loan_amount"],
                 case.loan_amount, f"{g['min_loan_amount']}-{g['max_loan_amount']}"),
            rule("allowed_term", case.term_months in g["allowed_terms_months"],
                 case.term_months, g["allowed_terms_months"]),
        ]
        apr = rate_for_score(rep["credit_score"])
        result = {
            "all_rules_passed": all(r["passed"] for r in rules),
            "failed_rules": [r["rule"] for r in rules if not r["passed"]],
            "rules": rules,
            "offered_apr": apr,
            "monthly_payment_at_offered_apr": monthly_payment(case.loan_amount, apr, case.term_months) if apr else None,
        }
        self.case.guideline_evaluation = result
        return result


# ---------------------------------------------------------------------------
# Tool schemas exposed to Claude (all take no arguments except manual review;
# the case is bound server-side so the model can't target another applicant)
# ---------------------------------------------------------------------------
def _schema(name: str, description: str, properties: dict | None = None) -> dict:
    return {
        "name": name,
        "description": description,
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": properties or {},
            "required": list((properties or {}).keys()),
            "additionalProperties": False,
        },
    }


TOOL_SCHEMAS = {
    "pull_credit_report": _schema(
        "pull_credit_report",
        "Call the credit bureau API with the applicant's SSN (held server-side) and return their "
        "credit file: score, tradelines, delinquencies, bankruptcies, inquiries, fraud alerts, "
        "and the name/DOB/addresses the bureau has on record. SSN is returned masked."),
    "compare_identity": _schema(
        "compare_identity",
        "Compare the applicant's stated name, date of birth and address against the bureau file, "
        "and check SSN status. Returns per-field match flags and the list of mismatched fields."),
    "run_fraud_screening": _schema(
        "run_fraud_screening",
        "Run fraud screening rules (SSN status, identity mismatches, inquiry velocity, bureau fraud "
        "alerts). Returns a 0-100 fraud risk score and the triggered signals."),
    "open_manual_review": _schema(
        "open_manual_review",
        "Open a manual identity/fraud validation ticket for a human analyst. The application is "
        "held until the analyst resolves it.",
        {"reason": {"type": "string", "description": "Concise explanation for the analyst."},
         "priority": {"type": "string", "enum": ["low", "medium", "high"]}}),
    "get_income_and_debts": _schema(
        "get_income_and_debts",
        "Return the applicant's stated gross monthly income and employment, their declared monthly "
        "debt payments, and the monthly obligations reported by the credit bureau."),
    "calculate_dti": _schema(
        "calculate_dti",
        "Compute debt-to-income: existing monthly debt (the larger of bureau vs declared), the "
        "proposed loan payment at the applicant's rate tier, back-end DTI including the new loan, "
        "and loan-to-annual-income ratio."),
    "get_lending_guidelines": _schema(
        "get_lending_guidelines",
        "Return the lender's credit policy thresholds and APR rate tiers."),
    "evaluate_guidelines": _schema(
        "evaluate_guidelines",
        "Evaluate this application against every lending guideline. Returns pass/fail per rule "
        "with actual vs required values, the failed rules, and the APR/payment offered if approved."),
}


def build_dispatch(tools: CaseTools) -> dict[str, Callable[..., dict]]:
    return {name: getattr(tools, name) for name in TOOL_SCHEMAS}
