from app.db import connect, initialize

from .conftest import citizen_start, employee_login


def test_seed_is_idempotent(client) -> None:
    initialize()
    initialize()
    with connect() as conn:
        count = conn.execute("SELECT COUNT(*) FROM forms WHERE demo=1").fetchone()[0]
        version_count = conn.execute("SELECT COUNT(*) FROM form_versions v JOIN forms f ON f.id=v.form_id WHERE f.demo=1").fetchone()[0]
    assert count == 2
    assert version_count == 2


def test_role_and_csrf_enforcement(client) -> None:
    response = client.get("/api/employee/dashboard")
    assert response.status_code == 401
    csrf = citizen_start(client, "Role Test")
    assert client.get("/api/employee/dashboard").status_code == 401
    forms = client.get("/api/citizen/forms").json()["forms"]
    assert forms
    assert client.post(f"/api/citizen/forms/{forms[0]['id']}/start").status_code == 403
    assert client.post(f"/api/citizen/forms/{forms[0]['id']}/start", headers={"X-CSRF-Token": csrf}).status_code == 200


def test_cross_user_draft_isolation(client) -> None:
    csrf = citizen_start(client, "Citizen A")
    form_id = client.get("/api/citizen/forms").json()["forms"][0]["id"]
    draft = client.post(f"/api/citizen/forms/{form_id}/start", headers={"X-CSRF-Token": csrf}).json()["session_id"]
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as other:
        citizen_start(other, "Citizen B")
        assert other.get(f"/api/citizen/fill/{draft}").status_code == 404


def test_employee_department_routes_reject_citizen(client) -> None:
    citizen_start(client, "No Privilege")
    assert client.get("/api/employee/forms").status_code == 401
    client.cookies.clear()
    csrf = employee_login(client)
    assert client.get("/api/employee/forms").status_code == 200
    assert client.post("/api/logout", headers={"X-CSRF-Token": csrf}).status_code == 200
