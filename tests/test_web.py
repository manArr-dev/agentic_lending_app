"""Web API tests: auth, role-based access and what each role can see. No Claude calls."""

import pytest
from fastapi.testclient import TestClient

from lender.orchestrator import PipelineResult
from lender.tools import LoanCase
from web import auth, db, worker
from web.app import app

ADMIN = {"email": "admin@test.local", "password": "admin-pass-123"}

APPLICATION = {
    "first_name": "Maria", "last_name": "Lopez", "date_of_birth": "1988-04-12",
    "ssn": "900111001", "address": "42 Oak Street, Austin, TX 78701",
    "employer": "Acme Health", "years_employed": 6, "gross_monthly_income": 8500,
    "other_monthly_debt_payments": 1150, "loan_amount": 15000, "term_months": 36,
    "purpose": "debt consolidation",
}


class FakeOrchestrator:
    """Stands in for the agent pipeline; outcome depends on the requested amount."""
    calls = []

    def process(self, app_id, request):
        FakeOrchestrator.calls.append((app_id, request))
        from lender import data
        case = LoanCase(app_id, 0, 0, "", data.APPLICATIONS[app_id])  # must be injected by the worker
        if "$25,000" in request:  # identity mismatch -> manual review; bureau score is someone else's
            case.credit_report = {"credit_score": 805}
            case.identity_check = {"all_match": False}
            return PipelineResult("PENDING_MANUAL_REVIEW", case)
        case.credit_report = {"credit_score": 742}
        case.identity_check = {"all_match": True}
        return PipelineResult("APPROVED" if "$15,000" in request else "DENIED", case)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(worker, "DECISIONS_DIR", tmp_path / "decisions")
    monkeypatch.setattr(worker, "_orchestrator", lambda: FakeOrchestrator())
    monkeypatch.setenv("ADMIN_EMAIL", ADMIN["email"])
    monkeypatch.setenv("ADMIN_PASSWORD", ADMIN["password"])
    FakeOrchestrator.calls = []
    with TestClient(app) as c:
        yield c


def register(client, email="maria@test.local", name="Maria Lopez"):
    r = client.post("/api/auth/register", json={"email": email, "full_name": name, "password": "secret-pw-1"})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def login(client, email, password):
    r = client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_password_hashing():
    h = auth.hash_password("hunter2!!")
    assert "hunter2" not in h
    assert auth.verify_password("hunter2!!", h)
    assert not auth.verify_password("wrong", h)


def test_register_login_and_me(client):
    register(client)
    assert client.post("/api/auth/register", json={
        "email": "MARIA@test.local", "full_name": "x", "password": "secret-pw-1"}).status_code == 409
    assert client.post("/api/auth/login", json={"email": "maria@test.local", "password": "nope"}).status_code == 401
    h = login(client, "maria@test.local", "secret-pw-1")
    me = client.get("/api/auth/me", headers=h).json()
    assert me["role"] == "user" and me["full_name"] == "Maria Lopez"


def test_requires_authentication(client):
    assert client.get("/api/applications").status_code == 401
    assert client.get("/api/applications", headers={"Authorization": "Bearer forged"}).status_code == 401
    assert client.get("/api/admin/applications").status_code == 401


def test_user_cannot_access_admin(client):
    h = register(client)
    assert client.get("/api/admin/applications", headers=h).status_code == 403


def test_registration_cannot_create_admin(client):
    r = client.post("/api/auth/register", json={
        "email": "evil@test.local", "full_name": "x", "password": "secret-pw-1", "role": "admin"})
    assert r.json()["user"]["role"] == "user"


def test_application_flow_user_vs_admin_view(client):
    maria = register(client)
    r = client.post("/api/applications", headers=maria, json=APPLICATION)
    assert r.status_code == 201, r.text
    app_id = r.json()["id"]

    # Background task ran (TestClient runs it before returning).
    assert FakeOrchestrator.calls[0][1] == "I'd like to borrow $15,000.00 over 36 months for debt consolidation."

    [mine] = client.get("/api/applications", headers=maria).json()
    assert mine["id"] == app_id
    assert mine["ssn_last4"] == "1001"
    assert mine["credit_score"] == 742
    assert mine["loan_amount"] == 15000
    assert mine["status"] == "AWAITING_REVIEW"   # AI is done; waiting for an admin
    assert mine["submitted_at"]
    assert mine["reasons"] == []
    for hidden in ("decision", "ai_decision", "error", "reviewed_by"):
        assert hidden not in mine
    assert "900-11-1001" not in r.text + str(mine)

    admin = login(client, **ADMIN)
    [row] = client.get("/api/admin/applications", headers=admin).json()
    assert row["ai_decision"] == "APPROVED" and row["decision"] is None
    assert row["email"] == "maria@test.local"
    assert "900-11-1001" not in str(row)


def test_users_only_see_their_own_applications(client):
    maria, james = register(client), register(client, "james@test.local", "James Carter")
    client.post("/api/applications", headers=maria, json=APPLICATION)
    client.post("/api/applications", headers=james, json={**APPLICATION, "loan_amount": 12000})
    assert len(client.get("/api/applications", headers=maria).json()) == 1
    assert len(client.get("/api/applications", headers=james).json()) == 1
    rows = client.get("/api/admin/applications", headers=login(client, **ADMIN)).json()
    assert sorted(r["ai_decision"] for r in rows) == ["APPROVED", "DENIED"]


def test_manual_review_hides_someone_elses_credit_score(client):
    h = register(client)
    client.post("/api/applications", headers=h, json={**APPLICATION, "loan_amount": 25000})
    [row] = client.get("/api/applications", headers=h).json()
    assert row["status"] == "MANUAL_REVIEW"
    assert row["credit_score"] is None


def test_application_validation(client):
    h = register(client)
    for bad in ({"ssn": "12-34"}, {"term_months": 7}, {"loan_amount": 10},
                {"loan_amount": 10_000_000}, {"date_of_birth": "2015-01-01"}):
        assert client.post("/api/applications", headers=h, json={**APPLICATION, **bad}).status_code == 422, bad


def test_admin_cannot_submit_and_pipeline_errors_are_retryable(client, monkeypatch):
    admin = login(client, **ADMIN)
    assert client.post("/api/applications", headers=admin, json=APPLICATION).status_code == 403

    def boom():
        raise RuntimeError("bureau down")
    monkeypatch.setattr(worker, "_orchestrator", boom)
    h = register(client)
    app_id = client.post("/api/applications", headers=h, json=APPLICATION).json()["id"]
    [row] = client.get("/api/admin/applications", headers=admin).json()
    assert row["status"] == "ERROR" and "bureau down" in row["error"]

    monkeypatch.setattr(worker, "_orchestrator", lambda: FakeOrchestrator())
    assert client.post(f"/api/admin/applications/{app_id}/retry", headers=h).status_code == 403
    assert client.post(f"/api/admin/applications/{app_id}/retry", headers=admin).status_code == 202
    [row] = client.get("/api/admin/applications", headers=admin).json()
    assert row["status"] == "AWAITING_REVIEW" and row["ai_decision"] == "APPROVED" and row["error"] is None


def test_frontend_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "Agentic Lender" in r.text
    assert client.get("/static/app.js").status_code == 200


# ---------------------------------------------------------------------------
# Admin review: case file + decision
# ---------------------------------------------------------------------------
def submit(client, headers, **overrides):
    r = client.post("/api/applications", headers=headers, json={**APPLICATION, **overrides})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_case_file_for_admin_only(client):
    h = register(client)
    app_id = submit(client, h)
    assert client.get(f"/api/admin/applications/{app_id}", headers=h).status_code == 403

    admin = login(client, **ADMIN)
    f = client.get(f"/api/admin/applications/{app_id}", headers=admin).json()
    assert f["application"]["id"] == app_id
    assert f["applicant"]["applicant"]["ssn"] == "***-**-1001"
    assert f["applicant"]["gross_monthly_income"] == 8500
    assert f["case"]["status"] == "APPROVED"          # pipeline recommendation
    assert "900-11-1001" not in str(f)
    assert client.get("/api/admin/applications/APP-NOPE", headers=admin).status_code == 404


def test_admin_decision_is_shown_to_applicant_with_reasons(client):
    h = register(client)
    app_id = submit(client, h)
    admin = login(client, **ADMIN)

    # The applicant can't decide their own application.
    assert client.put(f"/api/admin/applications/{app_id}/decision", headers=h,
                      json={"decision": "APPROVED", "reasons": ["x"]}).status_code == 403

    # Admin overrides the AI's APPROVED recommendation.
    reasons = ["Debt-to-income ratio too high after verifying income", "  ", "Insufficient employment history"]
    r = client.put(f"/api/admin/applications/{app_id}/decision", headers=admin,
                   json={"decision": "DENIED", "reasons": reasons})
    assert r.status_code == 200, r.text
    assert r.json()["reviewed_by"] == "Administrator"

    [mine] = client.get("/api/applications", headers=h).json()
    assert mine["status"] == "DENIED"
    assert mine["reasons"] == [reasons[0], reasons[2]]   # blank lines dropped
    assert mine["reviewed_at"]
    assert "ai_decision" not in mine and "reviewed_by" not in mine

    [row] = client.get("/api/admin/applications", headers=admin).json()
    assert (row["status"], row["decision"], row["ai_decision"]) == ("DENIED", "DENIED", "APPROVED")

    # Decisions can be revised; the applicant sees the latest one.
    client.put(f"/api/admin/applications/{app_id}/decision", headers=admin,
               json={"decision": "APPROVED", "reasons": ["Income verified with pay stubs"]})
    [mine] = client.get("/api/applications", headers=h).json()
    assert (mine["status"], mine["reasons"]) == ("APPROVED", ["Income verified with pay stubs"])


def test_admin_can_decide_manual_review_cases(client):
    h = register(client)
    app_id = submit(client, h, loan_amount=25000)
    admin = login(client, **ADMIN)
    r = client.put(f"/api/admin/applications/{app_id}/decision", headers=admin,
                   json={"decision": "DENIED", "reasons": ["We could not verify your identity."]})
    assert r.status_code == 200
    [mine] = client.get("/api/applications", headers=h).json()
    assert mine["status"] == "DENIED" and mine["credit_score"] is None


def test_decision_validation_and_timing(client):
    h = register(client)
    app_id = submit(client, h)
    admin = login(client, **ADMIN)
    url = f"/api/admin/applications/{app_id}/decision"
    for bad in ({"decision": "MAYBE", "reasons": ["x"]}, {"decision": "DENIED", "reasons": []},
                {"decision": "DENIED", "reasons": ["   "]}, {"decision": "DENIED", "reasons": ["x" * 501]}):
        assert client.put(url, headers=admin, json=bad).status_code == 422, bad

    db.update_application(app_id, status="PROCESSING")
    assert client.put(url, headers=admin, json={"decision": "DENIED", "reasons": ["x"]}).status_code == 409


def test_migrates_databases_from_before_admin_review(tmp_path, monkeypatch):
    import json, sqlite3
    path = tmp_path / "old.db"
    old_schema = db.SCHEMA.split("    updated_at       TEXT,")[0] + "    updated_at       TEXT\n);"
    conn = sqlite3.connect(path)
    conn.executescript(old_schema)
    conn.execute("INSERT INTO users (email, full_name, password_hash, role) VALUES ('a@b.c', 'A', 'x', 'user')")
    for app_id, st, dec in (("APP-OLD1", "DECIDED", "DENIED"), ("APP-OLD2", "MANUAL_REVIEW", None)):
        conn.execute("""INSERT INTO applications (id, user_id, application_json, ssn_last4, loan_amount,
                        term_months, purpose, submitted_at, status, decision)
                        VALUES (?, 1, '{}', '1234', 5000, 36, 'x', '2026-01-01T00:00:00', ?, ?)""", (app_id, st, dec))
    conn.commit(); conn.close()
    decisions = tmp_path / "decisions"; decisions.mkdir()
    (decisions / "APP-OLD2.json").write_text(json.dumps({"status": "PENDING_MANUAL_REVIEW"}))
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(db, "DECISIONS_DIR", decisions)

    db.init_db()
    db.init_db()  # idempotent
    rows = {r["id"]: r for r in db.list_applications()}
    assert (rows["APP-OLD1"]["status"], rows["APP-OLD1"]["decision"], rows["APP-OLD1"]["ai_decision"]) == \
        ("AWAITING_REVIEW", None, "DENIED")
    assert rows["APP-OLD2"]["status"] == "MANUAL_REVIEW"
    assert db.get_case_detail("APP-OLD2")[1] == {"status": "PENDING_MANUAL_REVIEW"}
