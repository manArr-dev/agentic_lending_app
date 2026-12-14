"""Lender orchestrator: routes the case file through the agent pipeline.

    Lender (intake)
      -> Credit Agent        (credit bureau API)
      -> Identity Agent      -- mismatch --> Fraud Detection Agent -> manual review (stop)
      -> Income Agent        (debt-to-income)
      -> Risk Assessment Agent (lending guidelines)
      -> Decision Agent      (APPROVED / DENIED)
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Optional

import anthropic

from .agents import Decision, build_agents
from .tools import TOOL_SCHEMAS, CaseTools, LoanCase, applicant_summary, build_dispatch, load_case


@dataclass
class PipelineResult:
    status: str                       # APPROVED | DENIED | PENDING_MANUAL_REVIEW
    case: LoanCase
    decision: Optional[Decision] = None

    def to_record(self) -> dict:
        """Full case file, as saved to decisions/<id>.json."""
        return {
            "status": self.status,
            "decision": self.decision.model_dump() if self.decision else None,
            "manual_review_ticket": self.case.manual_review_ticket,
            "agent_reports": self.case.agent_reports,
            "audit_log": self.case.audit_log,
        }


class LenderOrchestrator:
    def __init__(self, client: anthropic.Anthropic | None = None, verbose: bool = True):
        self.client = client or anthropic.Anthropic()
        self.agents = build_agents(self.client)
        self.verbose = verbose

    def _say(self, msg: str) -> None:
        if self.verbose:
            print(msg)

    def _run(self, key: str, case: LoanCase, task: str, dispatch: dict):
        agent = self.agents[key]
        self._say(f"\n>> {agent.name}")
        report = agent.run(task, TOOL_SCHEMAS, dispatch, verbose=self.verbose)
        case.agent_reports[key] = report.model_dump()
        case.log(agent.name, "report", report.model_dump())
        self._say(f"   {json.dumps(report.model_dump(), indent=2, default=str)}")
        return report

    def _context(self, case: LoanCase, upstream: list[str]) -> str:
        ctx = {
            "application_id": case.application_id,
            "loan_request": {"amount": case.loan_amount, "term_months": case.term_months,
                             "purpose": case.purpose},
            "application": applicant_summary(case),
            "prior_agent_reports": {k: case.agent_reports[k] for k in upstream if k in case.agent_reports},
        }
        return "Case file:\n" + json.dumps(ctx, indent=2, default=str)

    def process(self, application_id: str, borrower_request: str) -> PipelineResult:
        # 1. Lender agent: understand the borrower's request
        self._say(f"\n=== Loan request for {application_id}: \"{borrower_request}\" ===")
        intake = self.agents["lender"]
        self._say(f"\n>> {intake.name}")
        req = intake.run(borrower_request, TOOL_SCHEMAS, {}, verbose=self.verbose)
        self._say(f"   {req.model_dump()}")

        case = load_case(application_id, req.loan_amount, req.term_months, req.purpose)
        case.log("Lender Agent", "intake", req.model_dump())
        dispatch = build_dispatch(CaseTools(case))

        # 2. Credit agent pulls the bureau file
        self._run("credit", case, self._context(case, []) +
                  "\n\nPull and analyse the applicant's credit report.", dispatch)

        # 3. Identity agent compares application vs bureau
        identity = self._run("identity", case, self._context(case, ["credit"]) +
                             "\n\nVerify the applicant's identity against the bureau file.", dispatch)

        # Deterministic guard: the tool result wins if the model disagrees.
        identity_ok = identity.identity_verified and bool(case.identity_check and case.identity_check["all_match"])

        if not identity_ok:
            # 4a. Fraud detection agent -> manual validation; the pipeline stops here.
            self._run("fraud", case, self._context(case, ["credit", "identity"]) +
                      "\n\nIdentity did not match the bureau. Screen for fraud and open a manual review.",
                      dispatch)
            if not case.manual_review_ticket:  # guarantee a human sees it
                CaseTools(case).open_manual_review("Identity mismatch (auto-opened by orchestrator)", "high")
            self._say(f"\n=== PENDING MANUAL REVIEW: ticket {case.manual_review_ticket['ticket_id']} ===")
            return PipelineResult("PENDING_MANUAL_REVIEW", case)

        # 4b. Income agent computes DTI
        self._run("income", case, self._context(case, ["credit", "identity"]) +
                  "\n\nCalculate the applicant's debt-to-income ratio.", dispatch)

        # 5. Risk agent checks lending guidelines
        self._run("risk", case, self._context(case, ["credit", "identity", "income"]) +
                  "\n\nAssess the application against the lending guidelines.", dispatch)

        # 6. Decision agent produces the final decision
        decision: Decision = self._run(
            "decision", case,
            self._context(case, ["credit", "identity", "income", "risk"]) +
            "\n\nDeterministic guideline evaluation:\n" +
            json.dumps(case.guideline_evaluation, indent=2, default=str) +
            "\n\nProduce the final lending decision.", {})

        # Policy guardrail: the model may never approve what policy rejects.
        if decision.decision == "APPROVED" and not case.guideline_evaluation["all_rules_passed"]:
            decision.decision = "DENIED"
            decision.approved_amount = decision.apr = decision.monthly_payment = None
            decision.principal_reasons = case.guideline_evaluation["failed_rules"]
            case.log("orchestrator", "decision_overridden_by_policy")

        self._say(f"\n=== FINAL DECISION: {decision.decision} ===")
        return PipelineResult(decision.decision, case, decision)
