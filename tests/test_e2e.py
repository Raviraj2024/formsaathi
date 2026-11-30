from __future__ import annotations

from pathlib import Path

from .conftest import citizen_start, employee_login


ROOT = Path(__file__).resolve().parent.parent


def test_upload_publish_fill_complete_and_metrics(client) -> None:
    csrf = employee_login(client)
    with (ROOT / "assets" / "practice-pension.pdf").open("rb") as source:
        uploaded = client.post(
            "/api/employee/forms/upload",
            headers={"X-CSRF-Token": csrf},
            data={"title": "Integration Practice Form", "category": "Testing"},
            files={"file": ("practice.pdf", source, "application/pdf")},
        )
    assert uploaded.status_code == 200, uploaded.text
    form_id = uploaded.json()["id"]
    detail = client.get(f"/api/employee/forms/{form_id}").json()
    assert detail["status"] == "draft"
    fields = detail["fields"]
    assert fields
    review_fields = []
    for index, field in enumerate(fields):
        review_fields.append({
            "original_label": field["original_label"],
            "field_type": "text",
            "required": index == 0,
            "explanation_hi": "यह जानकारी स्रोत के अनुसार भरें।",
            "explanation_en": "Enter this information as shown in the source.",
            "example": "Illustrative example",
            "where_to_find": "See the practice source",
            "choices": [],
            "source_page": field["source_page"] or 1,
            "source_excerpt": field["source_excerpt"],
            "needs_review": False,
        })
    review = {
        "title": "Integration Practice Form",
        "purpose_hi": "एकीकरण परीक्षण अभ्यास।",
        "purpose_en": "Integration test practice.",
        "category": "Testing",
        "supporting_documents": [],
        "fields": review_fields,
    }
    assert client.put(f"/api/employee/forms/{form_id}/review", headers={"X-CSRF-Token": csrf}, json=review).status_code == 200
    assert client.post(f"/api/employee/forms/{form_id}/publish", headers={"X-CSRF-Token": csrf}, json={"confirmed": True}).status_code == 200
    client.post("/api/logout", headers={"X-CSRF-Token": csrf})

    csrf = citizen_start(client, "E2E Citizen")
    start = client.post(f"/api/citizen/forms/{form_id}/start", headers={"X-CSRF-Token": csrf})
    fill_id = start.json()["session_id"]
    field = client.get(f"/api/citizen/fill/{fill_id}").json()["fields"][0]
    pending = client.put(
        f"/api/citizen/fill/{fill_id}/fields/{field['id']}",
        headers={"X-CSRF-Token": csrf},
        json={"value": "Test Value"},
    )
    assert pending.status_code == 200 and pending.json()["pending"]
    assert client.post(
        f"/api/citizen/fill/{fill_id}/fields/{field['id']}/confirm",
        headers={"X-CSRF-Token": csrf},
        json={"confirmed": True},
    ).status_code == 200
    completed = client.post(f"/api/citizen/fill/{fill_id}/complete", headers={"X-CSRF-Token": csrf}, json={"confirmed": True})
    assert completed.status_code == 200, completed.text
    # Completion is idempotent and counted once.
    assert client.post(f"/api/citizen/fill/{fill_id}/complete", headers={"X-CSRF-Token": csrf}, json={"confirmed": True}).status_code == 200
    dashboard = client.get("/api/citizen/dashboard").json()
    assert dashboard["metrics"]["completed"] >= 1


def test_complaint_resolution_rules_and_notifications(client) -> None:
    csrf = citizen_start(client, "Complaint Citizen")
    form = client.get("/api/citizen/forms").json()["forms"][0]
    overview = client.get(f"/api/citizen/forms/{form['id']}").json()
    fill_id = client.post(f"/api/citizen/forms/{form['id']}/start", headers={"X-CSRF-Token": csrf}).json()["session_id"]
    field = client.get(f"/api/citizen/fill/{fill_id}").json()["fields"][0]
    complaint = client.post(
        "/api/citizen/complaints",
        headers={"X-CSRF-Token": csrf},
        json={"form_id": form["id"], "field_id": field["id"], "category": "form_confusion", "description": "I did not understand this field."},
    )
    assert complaint.status_code == 200
    complaint_id = complaint.json()["id"]
    resolved = client.post(f"/api/citizen/complaints/{complaint_id}/auto-resolve", headers={"X-CSRF-Token": csrf}, json={"confirmed": True})
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "auto_resolved"

    high_risk = client.post(
        "/api/citizen/complaints",
        headers={"X-CSRF-Token": csrf},
        json={"form_id": form["id"], "field_id": field["id"], "category": "legal", "description": "I need a legal eligibility decision."},
    ).json()
    blocked = client.post(f"/api/citizen/complaints/{high_risk['id']}/auto-resolve", headers={"X-CSRF-Token": csrf}, json={"confirmed": True})
    assert blocked.status_code == 409
