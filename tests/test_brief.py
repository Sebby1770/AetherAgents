"""Downloadable release brief privacy, lineage and evidence checks."""

import json
from html.parser import HTMLParser

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from aetheragents.release import fixture  # noqa: E402
from aetheragents.studio import create_studio_app  # noqa: E402
from aetheragents.workspace import Identity, StudioSettings  # noqa: E402

REVIEWS = "/studio/api/reviews"
OP = {"Authorization": "Bearer operator-key"}
TEAM = {"Authorization": "Bearer viewer-key"}
OTHER = {"Authorization": "Bearer other-key"}
APPROVER = {"Authorization": "Bearer approver-key"}


@pytest.fixture
def context(tmp_path):
    settings = StudioSettings(
        database=tmp_path / "briefs.sqlite3",
        identities={
            "operator-key": Identity(user="private-operator", workspace="alpha", role="operator"),
            "viewer-key": Identity(user="private-reader", workspace="alpha", role="viewer"),
            "approver-key": Identity(user="private-approver", workspace="alpha", role="approver"),
            "other-key": Identity(user="private-admin", workspace="beta", role="admin"),
        },
    )
    with TestClient(create_studio_app(settings=settings)) as client:
        yield client, settings


def create(client, scenario="regression", **overrides):
    response = client.post(
        REVIEWS,
        headers=OP,
        json={"scenario": scenario, "request_key": "open-" + scenario, **overrides},
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


class OfflineOnly(HTMLParser):
    def handle_starttag(self, tag, attrs):
        assert tag not in {"script", "iframe", "object", "embed", "form", "img", "link", "base"}
        for key, _ in attrs:
            assert key not in {"href", "src", "action", "ping", "srcset"} and not key.startswith(
                "on"
            )


def test_workspace_retention_and_inert_download(context):
    client, settings = context
    rid = create(client)
    path = f"{REVIEWS}/{rid}/brief"
    assert client.get(path).status_code == 401
    assert client.get(path, headers=OTHER).status_code == 404
    assert client.get(REVIEWS + "/preview/brief", headers=TEAM).status_code == 404
    response = client.get(path, headers=TEAM)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["content-disposition"] == f'attachment; filename="release-{rid}.html"'
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'none'" in response.headers["content-security-policy"]
    for field in (
        "Synthetic example",
        "Hold at 5%",
        "48 / 2,000",
        "10 / 2,000",
        "+1.90 pp",
        "+0.019 pp",
        "1.00%",
        "06 Dec 2026, 10:17",
        "06 Dec 2026, 10:35",
        "Awaiting review",
        "Original review",
        "No proposals",
        "Policy 7",
        rid,
        fixture("regression").sha,
        "@media print",
    ):
        assert field in response.text
    OfflineOnly().feed(response.text)
    with settings.connect() as db:
        db.execute("UPDATE reviews SET created=0 WHERE id=?", (rid,))
    assert client.get(path, headers=TEAM).status_code == 404


def test_export_escapes_notes_and_omits_trace_and_identity(context):
    client, settings = context
    rid = create(client)
    reason = '<script>alert("oops")</script> & customer-label, password="never publish"'
    decision = client.post(
        f"{REVIEWS}/{rid}/decision",
        headers=OP,
        json={"verdict": "INSUFFICIENT", "active_seconds": 63, "reason": reason},
    )
    assert decision.status_code == 200
    with settings.connect() as db:
        data = json.loads(db.execute("SELECT result FROM reviews WHERE id=?", (rid,)).fetchone()[0])
        data["nodes"][0]["output"] = "private-trace"
        db.execute("UPDATE reviews SET result=? WHERE id=?", (json.dumps(data), rid))
    settings.redactions = ("customer-label",)
    body = client.get(f"{REVIEWS}/{rid}/brief", headers=TEAM).text
    assert "Hold at 5%" in body and "Insufficient evidence" in body
    assert "&lt;script&gt;" in body and "&amp;" in body and "[redacted]" in body
    for secret in ("never publish", "customer-label", "private-", "operator-key", "viewer-key"):
        assert secret not in body
    OfflineOnly().feed(body)


def test_comparison_and_archived_version(context):
    client, settings = context
    parent = create(client)
    child = create(client, "fresh", parent_id=parent, reason="Apply <fresh> window.")
    first = client.get(f"{REVIEWS}/{parent}/brief", headers=TEAM).text
    assert "Superseded version" in first and "Hold at 5%" in first
    path = f"{REVIEWS}/{child}/brief"
    body = client.get(path, headers=TEAM).text
    assert "Eligible for human review" in body and "Hold at 5%" in body
    assert "Apply &lt;fresh&gt; window." in body and parent in body
    with settings.connect() as db:
        db.execute("UPDATE reviews SET created=0 WHERE id=?", (parent,))
    body = client.get(path, headers=TEAM).text
    assert "outside retention" in body and "Hold at 5%" not in body


def test_sandbox_receipts_are_scoped_and_export_never_dispatches(context):
    client, _ = context
    rid = create(client)
    path = f"{REVIEWS}/{rid}/brief"
    draft = client.post(
        f"{REVIEWS}/{rid}/draft",
        headers=OP,
        json={"title": "private-ticket-title", "body": "private-ticket-body"},
    ).json()
    assert "pending" in client.get(path, headers=TEAM).text
    endpoint = "/studio/api/approvals/" + draft["id"]
    accepted = client.post(
        endpoint + "/decision",
        headers=APPROVER,
        json={"digest": draft["digest"], "approve": True, "interrupt": True},
    ).json()
    assert accepted["status"] == "dispatching"
    uncertain = client.get(path, headers=TEAM).text
    assert "Recover the receipt" in uncertain and "TEST-" not in uncertain
    confirmed = client.post(endpoint + "/reconcile", headers=APPROVER, json={}).json()
    body = client.get(path, headers=TEAM).text
    assert "completed" in body and body.count(confirmed["receipt"]) == 1
    assert "private-" not in body and draft["operation_key"] not in body
    child = create(client, "fresh", parent_id=rid, reason="After mitigation.")
    assert confirmed["receipt"] not in client.get(f"{REVIEWS}/{child}/brief", headers=TEAM).text


def test_unverified_replay_and_absent_counts(context):
    client, _ = context
    evidence = fixture("regression").model_dump(mode="json")
    evidence.update(control=None, complete=False, source="live", decision_due=None)
    rid = create(client, "replay", replay=json.dumps(evidence))
    body = client.get(f"{REVIEWS}/{rid}/brief", headers=TEAM).text
    assert "Unverified replay" in body and "Live snapshot" not in body
    assert "Insufficient evidence" in body and "No counts" in body
    assert "Unspecified" in body and "is unavailable" in body
    assert "Passed (reported)" in body and "NaN" not in body


def test_passing_replay_still_requires_source_verification(context):
    client, _ = context
    rid = create(client, "replay", replay=fixture("fresh").model_dump_json())
    body = client.get(f"{REVIEWS}/{rid}/brief", headers=TEAM).text
    assert "Unverified replay" in body and "Eligible for human review" in body
    assert "Replay result" in body and "Verify the checks and counts" in body
    assert "Recommendation ·" not in body and "Live snapshot" not in body


def test_proposal_expiry_is_displayed_without_writes(context):
    client, settings = context
    rid = create(client)
    draft = client.post(
        f"{REVIEWS}/{rid}/draft",
        headers=OP,
        json={"title": "private-title", "body": "private-body"},
    ).json()
    with settings.connect() as db:
        db.execute("UPDATE studio_approvals SET expires_at=0 WHERE id=?", (draft["id"],))
    body = client.get(f"{REVIEWS}/{rid}/brief", headers=TEAM).text
    assert "Latest expired" in body and "private-" not in body
    with settings.connect() as db:
        record = db.execute(
            "SELECT status FROM studio_approvals WHERE id=?", (draft["id"],)
        ).fetchone()
        assert record["status"] == "pending"
