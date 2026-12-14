"""Mock data stores: loan applications and a fake credit bureau database.

In production, applications come from your intake system and the bureau data
comes from Experian/Equifax/TransUnion. SSNs here are fake test values.
"""

# Applications submitted by borrowers (what the applicant told us).
APPLICATIONS = {
    "APP-1001": {
        "applicant": {
            "first_name": "Maria",
            "last_name": "Lopez",
            "date_of_birth": "1988-04-12",
            "ssn": "900-11-1001",
            "address": "42 Oak Street, Austin, TX 78701",
        },
        "employment": {"employer": "Acme Health", "years_employed": 6},
        "gross_monthly_income": 8_500.00,
        "other_monthly_debt_payments_declared": 1_150.00,
    },
    "APP-1002": {
        "applicant": {
            "first_name": "James",
            "last_name": "Carter",
            "date_of_birth": "1979-09-30",
            "ssn": "900-22-1002",
            "address": "7 Pine Ave, Columbus, OH 43004",
        },
        "employment": {"employer": "Northside Logistics", "years_employed": 2},
        "gross_monthly_income": 4_200.00,
        "other_monthly_debt_payments_declared": 1_600.00,
    },
    "APP-1003": {
        "applicant": {
            "first_name": "Kevin",
            "last_name": "Brooks",
            "date_of_birth": "1995-01-22",
            "ssn": "900-33-1003",
            "address": "1200 Market St Apt 5, Denver, CO 80202",
        },
        "employment": {"employer": "Self-employed", "years_employed": 1},
        "gross_monthly_income": 12_000.00,
        "other_monthly_debt_payments_declared": 300.00,
    },
}

# What the credit bureau has on file, keyed by SSN.
BUREAU_RECORDS = {
    "900-11-1001": {
        "name": {"first": "MARIA", "last": "LOPEZ"},
        "date_of_birth": "1988-04-12",
        "addresses": ["42 OAK ST, AUSTIN, TX 78701", "19 ELM RD, DALLAS, TX 75201"],
        "ssn_status": "valid",
        "credit_score": 742,
        "tradelines": [
            {"type": "auto_loan", "balance": 14_200, "limit": None, "monthly_payment": 410},
            {"type": "credit_card", "balance": 2_300, "limit": 10_000, "monthly_payment": 90},
            {"type": "student_loan", "balance": 21_000, "limit": None, "monthly_payment": 250},
        ],
        "housing_payment_reported": 1_400,
        "delinquencies_30d_24mo": 0,
        "bankruptcies": [],
        "hard_inquiries_6mo": 1,
        "fraud_alerts": [],
    },
    "900-22-1002": {
        "name": {"first": "JAMES", "last": "CARTER"},
        "date_of_birth": "1979-09-30",
        "addresses": ["7 PINE AVE, COLUMBUS, OH 43004"],
        "ssn_status": "valid",
        "credit_score": 598,
        "tradelines": [
            {"type": "credit_card", "balance": 8_900, "limit": 9_500, "monthly_payment": 310},
            {"type": "personal_loan", "balance": 11_000, "limit": None, "monthly_payment": 420},
            {"type": "auto_loan", "balance": 9_800, "limit": None, "monthly_payment": 380},
        ],
        "housing_payment_reported": 950,
        "delinquencies_30d_24mo": 3,
        "bankruptcies": [{"chapter": 7, "discharged": "2021-06-15"}],
        "hard_inquiries_6mo": 5,
        "fraud_alerts": [],
    },
    "900-33-1003": {
        # SSN belongs to someone else -> identity mismatch -> fraud review
        "name": {"first": "DOROTHY", "last": "WELLS"},
        "date_of_birth": "1941-07-03",
        "addresses": ["88 LAKESIDE DR, TAMPA, FL 33602"],
        "ssn_status": "reported_deceased",
        "credit_score": 805,
        "tradelines": [],
        "housing_payment_reported": 0,
        "delinquencies_30d_24mo": 0,
        "bankruptcies": [],
        "hard_inquiries_6mo": 6,
        "fraud_alerts": ["SSN used on 4 credit applications in the last 30 days"],
    },
}
