"""The specialist agents: prompts, tools and structured report schemas."""

from __future__ import annotations

from typing import List, Literal, Optional

import anthropic
from pydantic import BaseModel, Field

from lender.agent_base import Agent

COMMON = (
    "You are part of an automated consumer-lending pipeline. Use only the data returned by your "
    "tools and the case context you are given - never invent figures. Base your assessment only on "
    "credit, identity, income and policy data; never consider race, color, religion, national "
    "origin, sex, marital status, age (beyond verifying identity), or receipt of public assistance. "
    "When you have finished, respond with your report in the required JSON format."
)


# ---------------------------------------------------------------------------
# Report schemas
# ---------------------------------------------------------------------------
class LoanRequest(BaseModel):
    loan_amount: float = Field(description="Requested principal in USD")
    term_months: int = Field(description="Requested term in months; 36 if not stated")
    purpose: str


class CreditReport(BaseModel):
    credit_score: int
    revolving_utilization: Optional[float]
    total_monthly_obligations: float
    delinquencies_30d_24mo: int
    bankruptcies_summary: str
    credit_strengths: List[str]
    credit_concerns: List[str]
    summary: str


class IdentityReport(BaseModel):
    identity_verified: bool
    mismatched_fields: List[str]
    explanation: str
    route_to: Literal["income_agent", "fraud_agent"]


class FraudReport(BaseModel):
    fraud_risk_score: int
    fraud_suspected: bool
    signals: List[str]
    manual_review_ticket_id: Optional[str]
    explanation: str


class IncomeReport(BaseModel):
    gross_monthly_income: float
    existing_monthly_debt: float
    proposed_monthly_payment: float
    back_end_dti: float
    loan_to_annual_income: float
    discrepancies: List[str]
    summary: str


class RuleResult(BaseModel):
    rule: str
    passed: bool
    detail: str


class RiskReport(BaseModel):
    meets_guidelines: bool
    risk_level: Literal["low", "moderate", "high", "unacceptable"]
    rule_results: List[RuleResult]
    offered_apr: Optional[float]
    summary: str


class Decision(BaseModel):
    decision: Literal["APPROVED", "DENIED"]
    approved_amount: Optional[float]
    term_months: Optional[int]
    apr: Optional[float]
    monthly_payment: Optional[float]
    principal_reasons: List[str] = Field(
        description="For denials: the specific adverse-action reasons. For approvals: key strengths.")
    conditions: List[str]
    applicant_message: str = Field(description="Plain-language letter to the applicant")
    underwriter_summary: str


# ---------------------------------------------------------------------------
# Agents
# ---------------------------------------------------------------------------
def build_agents(client: anthropic.Anthropic) -> dict[str, Agent]:
    return {
        "lender": Agent(
            "Lender Agent",
            "You are the intake desk of a consumer lender. Extract the loan amount, term in months "
            "and purpose from the borrower's request. If no term is stated use 36 months; if no "
            "purpose is stated use 'personal'.",
            [], LoanRequest, client),

        "credit": Agent(
            "Credit Agent",
            COMMON + "\n\nYou are the Credit Agent. Call pull_credit_report to retrieve the "
            "applicant's file from the credit bureau, then analyse it: score, utilization, "
            "payment history, derogatory marks and total monthly obligations (sum of tradeline "
            "payments plus housing).",
            ["pull_credit_report"], CreditReport, client),

        "identity": Agent(
            "Identity Agent",
            COMMON + "\n\nYou are the Identity Agent. Call compare_identity to check the "
            "applicant's stated identity against the credit bureau file. Identity is verified only "
            "if name, date of birth and address match and the SSN status is valid; minor formatting "
            "differences (case, 'Street' vs 'St') are already normalised by the tool. If anything "
            "does not match, set identity_verified=false and route_to='fraud_agent'; otherwise "
            "route_to='income_agent'.",
            ["compare_identity"], IdentityReport, client),

        "fraud": Agent(
            "Fraud Detection Agent",
            COMMON + "\n\nYou are the Fraud Detection Agent. You only receive applications whose "
            "identity did not match the bureau. Call run_fraud_screening, assess the signals, then "
            "ALWAYS call open_manual_review so a human analyst validates the identity before any "
            "lending decision. Use priority 'high' when the risk score is 50 or more or the SSN is "
            "not valid. Set fraud_suspected=true if the score is 50 or more.",
            ["run_fraud_screening", "open_manual_review"], FraudReport, client),

        "income": Agent(
            "Income Agent",
            COMMON + "\n\nYou are the Income Agent. Call get_income_and_debts and then calculate_dti. "
            "Report the computed figures exactly as returned by the tools. Note any discrepancy "
            "between declared and bureau-reported debt payments, and any income-stability concerns "
            "(e.g. short employment tenure, self-employment).",
            ["get_income_and_debts", "calculate_dti"], IncomeReport, client),

        "risk": Agent(
            "Risk Assessment Agent",
            COMMON + "\n\nYou are the Risk Assessment Agent. Call get_lending_guidelines and "
            "evaluate_guidelines. meets_guidelines must equal the tool's all_rules_passed - you may "
            "not override policy. Grade overall risk: 'unacceptable' if any rule fails; otherwise "
            "low/moderate/high based on how close the applicant is to each threshold.",
            ["get_lending_guidelines", "evaluate_guidelines"], RiskReport, client),

        "decision": Agent(
            "Decision Agent",
            COMMON + "\n\nYou are the Decision Agent. Summarise all prior agent reports into a final "
            "credit decision. If the Risk Assessment Agent reports meets_guidelines=false the "
            "decision MUST be DENIED, and principal_reasons must list the specific failed "
            "guidelines as adverse-action reasons (ECOA/Reg B style, e.g. 'Debt-to-income ratio too "
            "high'). If approved, use the offered APR and payment from the risk report. Write a "
            "courteous applicant_message and a concise underwriter_summary.",
            [], Decision, client),
    }
