"""Runs the multi-agent underwriting pipeline for an application submitted on the web."""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from pathlib import Path

from lender import data
from lender.orchestrator import LenderOrchestrator

from . import db

log = logging.getLogger("lender.web")
DECISIONS_DIR = Path(__file__).resolve().parent.parent / "decisions"

_client = None
_client_lock = threading.Lock()


def _orchestrator() -> LenderOrchestrator:
    global _client
    with _client_lock:
        if _client is None:
            import anthropic
            _client = anthropic.Anthropic()
    return LenderOrchestrator(client=_client, verbose=False)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def run_underwriting(app_id: str, borrower_request: str) -> None:
    db.update_application(app_id, status="PROCESSING", error=None, updated_at=_now())
    # The pipeline loads applicant details from the application store by ID.
    data.APPLICATIONS[app_id] = db.get_application_payload(app_id)
    try:
        result = _orchestrator().process(app_id, borrower_request)
    except Exception as e:  # noqa: BLE001 - any failure must leave the row in a visible state
        log.exception("Underwriting failed for %s", app_id)
        msg = str(e)
        if isinstance(e, TypeError) and "authentication" in msg:
            msg = "No Claude API credentials configured on the server (ANTHROPIC_API_KEY)."
        db.update_application(app_id, status="ERROR", error=msg[:500], updated_at=_now())
        return
    finally:
        data.APPLICATIONS.pop(app_id, None)

    case_json = json.dumps(result.to_record(), indent=2, default=str)
    DECISIONS_DIR.mkdir(exist_ok=True)
    (DECISIONS_DIR / f"{app_id}.json").write_text(case_json)

    case = result.case
    # Only show a score when the bureau file is confirmed to be this applicant's;
    # otherwise it may be someone else's credit data (identity mismatch / fraud).
    identity_ok = bool(case.identity_check and case.identity_check.get("all_match"))
    score = case.credit_report.get("credit_score") if (identity_ok and case.credit_report) else None

    # The pipeline only recommends; an admin makes the final decision on the review page.
    manual = result.status == "PENDING_MANUAL_REVIEW"
    db.update_application(app_id, status="MANUAL_REVIEW" if manual else "AWAITING_REVIEW",
                          ai_decision=None if manual else result.status,
                          case_json=case_json, credit_score=score, updated_at=_now())
