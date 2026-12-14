"""Offline tests: deterministic tools + pipeline routing with Claude stubbed out."""

import pytest

from lender import agent_base, agents
from lender.orchestrator import LenderOrchestrator
from lender.tools import CaseTools, load_case, monthly_payment


# ---------------------------------------------------------------------------
# Deterministic tools
# ---------------------------------------------------------------------------
def test_monthly_payment():
    assert monthly_payment(15_000, 0.079, 36) == pytest.approx(469.36, abs=0.01)


def test_identity_match_and_mismatch():
    good = CaseTools(load_case("APP-1001", 15_000, 36, "debt"))
    good.pull_credit_report()
    assert good.compare_identity()["all_match"] is True   # "Street" vs "ST" normalised

    bad = CaseTools(load_case("APP-1003", 25_000, 60, "business"))
    bad.pull_credit_report()
    res = bad.compare_identity()
    assert set(res["mismatched_fields"]) == {"name", "date_of_birth", "address", "ssn_status"}
    assert bad.run_fraud_screening()["fraud_risk_score"] == 100


def test_ssn_never_exposed_to_model():
    t = CaseTools(load_case("APP-1001", 15_000, 36, "debt"))
    assert "900-11-1001" not in str(t.pull_credit_report())


def test_guidelines():
    ok = CaseTools(load_case("APP-1001", 15_000, 36, "debt"))
    ok.pull_credit_report(); ok.calculate_dti()
    assert ok.evaluate_guidelines()["all_rules_passed"] is True

    no = CaseTools(load_case("APP-1002", 12_000, 48, "repair"))
    no.pull_credit_report(); no.calculate_dti()
    failed = no.evaluate_guidelines()["failed_rules"]
    assert {"min_credit_score", "max_dti_ratio", "no_recent_bankruptcy"} <= set(failed)


# ---------------------------------------------------------------------------
# Pipeline routing with a stubbed model
# ---------------------------------------------------------------------------
REQUESTS = {"APP-1001": (15_000, 36), "APP-1002": (12_000, 48), "APP-1003": (25_000, 60)}


@pytest.fixture
def stub_agents(monkeypatch):
    """Replace Agent.run with a fake that calls every tool, then fills the report."""
    current = {}

    def fake_run(self, task, tool_schemas, dispatch, verbose=True):
        out = {n: (dispatch[n](reason="test", priority="high") if n == "open_manual_review"
                   else dispatch[n]()) for n in self.tool_names}
        m = self.output_model
        if m is agents.LoanRequest:
            amt, term = REQUESTS[current["id"]]
            return m(loan_amount=amt, term_months=term, purpose="test")
        if m is agents.CreditReport:
            r = out["pull_credit_report"]
            return m(credit_score=r["credit_score"], revolving_utilization=r["revolving_utilization"],
                     total_monthly_obligations=0, delinquencies_30d_24mo=0, bankruptcies_summary="",
                     credit_strengths=[], credit_concerns=[], summary="")
        if m is agents.IdentityReport:
            ok = out["compare_identity"]["all_match"]
            return m(identity_verified=ok, mismatched_fields=out["compare_identity"]["mismatched_fields"],
                     explanation="", route_to="income_agent" if ok else "fraud_agent")
        if m is agents.FraudReport:
            s = out["run_fraud_screening"]
            return m(fraud_risk_score=s["fraud_risk_score"], fraud_suspected=True, signals=s["signals"],
                     manual_review_ticket_id=out["open_manual_review"]["ticket_id"], explanation="")
        if m is agents.IncomeReport:
            d = out["calculate_dti"]
            return m(gross_monthly_income=d["gross_monthly_income"], existing_monthly_debt=d["existing_monthly_debt_used"],
                     proposed_monthly_payment=d["proposed_monthly_payment"], back_end_dti=d["back_end_dti_with_new_loan"],
                     loan_to_annual_income=d["loan_to_annual_income"], discrepancies=[], summary="")
        if m is agents.RiskReport:
            e = out["evaluate_guidelines"]
            return m(meets_guidelines=e["all_rules_passed"], risk_level="low", rule_results=[],
                     offered_apr=e["offered_apr"], summary="")
        if m is agents.Decision:  # a misbehaving model that always approves
            return m(decision="APPROVED", approved_amount=1, term_months=1, apr=0.1, monthly_payment=1,
                     principal_reasons=[], conditions=[], applicant_message="", underwriter_summary="")

    monkeypatch.setattr(agent_base.Agent, "run", fake_run)
    monkeypatch.setattr("lender.tools.REVIEW_DIR", __import__("pathlib").Path(__import__("tempfile").mkdtemp()))
    return current


@pytest.mark.parametrize("app_id,expected", [
    ("APP-1001", "APPROVED"),
    ("APP-1002", "DENIED"),                 # model said APPROVED; policy guardrail overrides
    ("APP-1003", "PENDING_MANUAL_REVIEW"),  # identity mismatch -> fraud agent -> manual review
])
def test_pipeline_routing(stub_agents, app_id, expected):
    stub_agents["id"] = app_id
    result = LenderOrchestrator(client=object(), verbose=False).process(app_id, "loan please")
    assert result.status == expected
    if expected == "PENDING_MANUAL_REVIEW":
        assert "income" not in result.case.agent_reports
        assert result.case.manual_review_ticket["status"] == "open"
