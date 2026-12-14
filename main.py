"""Run the multi-agent lender.

Examples:
    python main.py                                   # run all three demo applicants
    python main.py APP-1001 "I'd like to borrow $15,000 over 36 months to consolidate debt"
"""

import json
import sys
from pathlib import Path

from lender.orchestrator import LenderOrchestrator

DEMOS = [
    ("APP-1001", "Hi, I need a $15,000 loan over 36 months to consolidate my credit cards."),
    ("APP-1002", "Can I borrow 12000 dollars for 4 years? It's for a car repair and some bills."),
    ("APP-1003", "I want $25k for 5 years to expand my business."),
]


def main() -> None:
    runs = [(sys.argv[1], " ".join(sys.argv[2:]))] if len(sys.argv) > 2 else DEMOS
    lender = LenderOrchestrator()
    out_dir = Path("decisions")
    out_dir.mkdir(exist_ok=True)

    for app_id, request in runs:
        try:
            result = lender.process(app_id, request)
        except TypeError as e:
            if "authentication" not in str(e):
                raise
            sys.exit("No Claude API credentials found.\n"
                     "  Paste your key into .env:  ANTHROPIC_API_KEY=sk-ant-...\n"
                     "  or sign in:  ant auth login\n"
                     "Get a key at https://platform.claude.com/settings/keys")
        path = out_dir / f"{app_id}.json"
        path.write_text(json.dumps(result.to_record(), indent=2, default=str))
        if result.decision:
            print("\nApplicant letter:\n" + result.decision.applicant_message)
        print(f"\nFull case file saved to {path}\n" + "=" * 70)


if __name__ == "__main__":
    main()
