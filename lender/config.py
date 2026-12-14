"""Central configuration: model settings and the lender's credit policy.

The credit policy lives in code (not in prompts) so every approval/denial is
traceable to a fixed, auditable rule set. Agents explain and summarize; the
numbers that decide eligibility are computed deterministically in tools.py.
"""

import os

MODEL = os.getenv("LENDER_MODEL", "claude-opus-5-5")

# Effort controls how hard each agent thinks. "medium" is plenty for these
# well-scoped steps; raise to "high" if you see shallow analysis.
EFFORT = os.getenv("LENDER_EFFORT", "medium")

# Server-side refusal fallback (re-runs a declined request on another model).
FALLBACK_BETA = "server-side-fallback-2026-07-01"

# Optional real credit bureau endpoint. When unset, a local mock bureau is used.
CREDIT_BUREAU_URL = os.getenv("CREDIT_BUREAU_URL")
CREDIT_BUREAU_API_KEY = os.getenv("CREDIT_BUREAU_API_KEY")

# ---------------------------------------------------------------------------
# Lending guidelines (edit these to change policy)
# ---------------------------------------------------------------------------
LENDING_GUIDELINES = {
    "min_credit_score": 620,
    "max_dti_ratio": 0.43,               # back-end DTI incl. the new loan payment
    "max_loan_to_annual_income": 0.50,   # loan amount / gross annual income
    "max_recent_delinquencies": 1,       # 30+ day lates in last 24 months
    "bankruptcy_lookback_years": 7,
    "max_credit_utilization": 0.80,
    "min_loan_amount": 1_000,
    "max_loan_amount": 50_000,
    "allowed_terms_months": [12, 24, 36, 48, 60],
}

# APR by credit-score tier (lowest score in tier -> APR)
RATE_TIERS = [
    (760, 0.079),
    (700, 0.109),
    (660, 0.149),
    (620, 0.199),
]
