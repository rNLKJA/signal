"""API surface: endpoints, error mapping, audit readback."""

import pytest
from fastapi.testclient import TestClient

from signalkit.analyst.core import Analyst
from signalkit.api import create_app


@pytest.fixture()
def client(tmp_path):
    analyst = Analyst(log_path=str(tmp_path / "decisions.jsonl"), offline=True)
    return TestClient(create_app(analyst))


def test_dashboard_served_at_root(client):
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "Signal" in response.text
    assert "audit" in response.text.lower()


def test_index(client):
    body = client.get("/api").json()
    assert body["service"] == "signal"
    assert "/ask (POST)" in body["endpoints"]


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_ask_returns_decision_id(client):
    response = client.post("/ask", json={"offense": "theft", "region": "adelaide"})
    assert response.status_code == 200
    body = response.json()
    assert body["decision_id"].startswith("d-")
    assert body["stats"]["total_offences"] > 0
    assert body["narrative"]


def test_ask_traceable_in_decisions(client):
    decision_id = client.post("/ask", json={"offense": "robbery"}).json()["decision_id"]
    decisions = client.get("/decisions").json()
    assert decision_id in [d["decision_id"] for d in decisions]


def test_ask_bad_filter_404_with_suggestions(client):
    response = client.post("/ask", json={"offense": "space piracy"})
    assert response.status_code == 404
    assert "regions" in response.json()["detail"]["valid_values"]


def test_ask_validates_months(client):
    response = client.post("/ask", json={"months": 99})
    assert response.status_code == 422


def test_decisions_limit_validated(client):
    assert client.get("/decisions?limit=500").status_code == 422


def test_decision_resolves_by_id(client):
    decision_id = client.post("/ask", json={"offense": "theft"}).json()["decision_id"]
    entry = client.get(f"/decisions/{decision_id}").json()
    assert entry["decision_id"] == decision_id
    assert entry["model_name"]
    assert entry["data_sources"]


def test_unknown_decision_id_404(client):
    response = client.get("/decisions/d-doesnotexist")
    assert response.status_code == 404
    assert response.json()["detail"] == "No such decision in the audit log."


@pytest.fixture()
def reviewer(client, monkeypatch):
    """The same client, holding the review key."""
    monkeypatch.setenv("SIGNAL_API_KEY", "secret")
    client.headers["X-API-Key"] = "secret"
    return client


def test_record_review_logged_and_counted(reviewer):
    client = reviewer
    decision_id = client.post("/ask", json={"offense": "theft"}).json()["decision_id"]
    r = client.post(
        f"/decisions/{decision_id}/review",
        json={"reviewer": "analyst@agency.example", "note": "Looks right."},
    )
    assert r.status_code == 200
    review = r.json()
    assert review["decision_category"] == "review"
    assert review["reviews_decision_id"] == decision_id
    # the log keeps who it was and what they said; the public copy doesn't
    logged = client.app.state.analyst.get_decision(review["decision_id"])
    assert (logged.human_reviewer, logged.notes) == ("analyst@agency.example", "Looks right.")
    assert "analyst@agency.example" not in r.text and "Looks right." not in r.text
    # the review is its own audit entry, appended (log never mutated)
    assert decision_id in [d["decision_id"] for d in client.get("/decisions").json()]
    summary = client.get("/governance/summary").json()
    assert summary["reviews_recorded"] == 1
    assert summary["total_decisions"] == 1  # the review is not counted as a decision


def test_override_requires_reason(reviewer):
    client = reviewer
    decision_id = client.post("/ask", json={"offense": "theft"}).json()["decision_id"]
    bad = client.post(
        f"/decisions/{decision_id}/review",
        json={"reviewer": "analyst", "override": True},
    )
    assert bad.status_code == 422
    ok = client.post(
        f"/decisions/{decision_id}/review",
        json={"reviewer": "analyst", "override": True, "override_reason": "Anomaly was a data error."},
    )
    assert ok.status_code == 200
    assert ok.json()["override_applied"] is True


def test_review_unknown_decision_404(reviewer):
    r = reviewer.post("/decisions/d-nope/review", json={"reviewer": "analyst"})
    assert r.status_code == 404


def test_outstanding_reviews_tracked(client):
    # an anomalous query flags human review; until reviewed it is outstanding
    client.post("/ask", json={"offense": "theft", "region": "adelaide"})
    before = client.get("/governance/summary").json()
    if before["human_review_required_count"]:
        assert before["outstanding_reviews"] == before["human_review_required_count"]


def test_governance_summary(client):
    client.post("/ask", json={"offense": "theft"})
    client.post("/ask", json={"offense": "robbery"})
    summary = client.get("/governance/summary").json()
    assert summary["total_decisions"] == 2
    assert summary["by_risk_category"] == {"limited": 2}
    assert "signal-stats-v1 (deterministic)" in summary["by_model"]
    assert summary["first_decision_at"] <= summary["last_decision_at"]


def test_compare_across_regions(client):
    body = client.post("/compare", json={"offense": "theft", "months": 12}).json()
    regions = [s["region"] for s in body["series"]]
    assert "ADELAIDE" in regions
    # the folded tail and withheld-suburb buckets are not comparable places
    assert "OTHER SA AREAS" not in regions
    assert "NOT DISCLOSED" not in regions
    assert len(regions) >= 10
    # series aligned: every region covers the same window
    windows = {tuple(s["monthly_counts"].keys()) for s in body["series"]}
    assert len(windows) == 1
    assert len(next(iter(windows))) == 12
    assert body["decision_id"].startswith("d-")
    assert body["narrative"]


def test_compare_is_audit_logged(client):
    decision_id = client.post("/compare", json={"offense": "robbery"}).json()["decision_id"]
    entry = client.get(f"/decisions/{decision_id}").json()
    assert "region-comparison" in entry["tags"]


def test_compare_bad_offense_404(client):
    response = client.post("/compare", json={"offense": "space piracy"})
    assert response.status_code == 404
    assert "offenses" in response.json()["detail"]["valid_values"]


def test_ask_includes_offense_division_split(client):
    stats = client.post("/ask", json={"offense": "theft"}).json()["stats"]
    assert stats["by_offense_division"]
    assert sum(stats["by_offense_division"].values()) == stats["total_offences"]


def test_reviews_closed_without_api_key(client):
    did = client.post("/ask", json={"offense": "theft"}).json()["decision_id"]
    assert client.post(f"/decisions/{did}/review", json={"reviewer": "a"}).status_code == 403
    assert client.get("/governance/summary").json()["reviews_recorded"] == 0


def test_review_locked_with_api_key(client, monkeypatch):
    monkeypatch.setenv("SIGNAL_API_KEY", "secret")
    did = client.post("/ask", json={"offense": "theft"}).json()["decision_id"]
    assert client.post(f"/decisions/{did}/review", json={"reviewer": "a"}).status_code == 401
    ok = client.post(
        f"/decisions/{did}/review", json={"reviewer": "a"}, headers={"X-API-Key": "secret"}
    )
    assert ok.status_code == 200


def test_decisions_ndjson_export(client):
    import json as _json
    client.post("/ask", json={"offense": "theft"})
    r = client.get("/decisions.ndjson")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/x-ndjson")
    first = _json.loads(r.text.strip().splitlines()[0])
    assert first["decision_id"].startswith("d-")


def test_use_case_register(client):
    client.post("/ask", json={"offense": "theft"})
    client.post("/compare", json={"offense": "robbery"})
    reg = client.get("/governance/register").json()
    assert reg["policy"].startswith("Policy for the responsible use of AI in government")
    use_cases = {u["use_case"] for u in reg["use_cases"]}
    assert "Crime trend analysis" in use_cases
    assert "Regional crime comparison" in use_cases
    row = next(u for u in reg["use_cases"] if u["use_case"] == "Crime trend analysis")
    assert row["decisions"] >= 1
    assert row["models"]


def test_transparency_statement(client):
    client.post("/ask", json={"offense": "theft"})
    ts = client.get("/governance/transparency").json()
    assert "AI transparency statement" in ts["statement"]
    assert "15 June 2026" in ts["statement"]
    assert ts["ai_systems"]
    assert "Crime trend analysis" in ts["purposes"]


def test_decisions_csv_export(client):
    client.post("/ask", json={"offense": "theft"})
    r = client.get("/decisions.csv")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers.get("content-disposition", "")
    lines = r.text.strip().splitlines()
    assert lines[0].startswith("decision_id,timestamp,model_name")
    assert len(lines) >= 2  # header + at least one decision


def test_ask_nyc_source(client):
    body = client.post("/ask", json={"offense": "burglary", "source": "nyc"}).json()
    assert body["stats"]["total_offences"] > 0
    assert "NYC Open Data" in body["data_source"]
    assert "NYPD recorded" in body["narrative"]


def test_compare_nyc_boroughs(client):
    body = client.post("/compare", json={"offense": "robbery", "source": "nyc"}).json()
    regions = [s["region"] for s in body["series"]]
    assert "BROOKLYN" in regions and "MANHATTAN" in regions
    assert "(null)" not in regions


def test_ask_response_contract(client):
    """The public /ask shape is frozen at 1.0 — these keys must not disappear."""
    body = client.post("/ask", json={"offense": "theft"}).json()
    assert set(body) >= {
        "narrative", "stats", "decision_id", "data_source", "model_used",
        "human_review_required", "generated_at",
    }
    assert set(body["stats"]) >= {
        "window_start", "window_end", "total_offences", "monthly_counts",
        "mom_change_pct", "yoy_change_pct", "trend_direction", "anomalous_months",
        "top_offenses", "by_offense_division",
    }


def test_compare_response_contract(client):
    body = client.post("/compare", json={"offense": "theft"}).json()
    assert set(body) >= {
        "window_start", "window_end", "offense_filter", "series", "narrative",
        "decision_id", "data_source", "model_used", "human_review_required", "generated_at",
    }
    assert set(body["series"][0]) >= {
        "region", "monthly_counts", "total", "yoy_change_pct",
        "trend_direction", "anomalous_months",
    }


def test_governance_summary_contract(client):
    client.post("/ask", json={"offense": "theft"})
    body = client.get("/governance/summary").json()
    assert set(body) >= {
        "total_decisions", "human_review_required_count", "human_review_rate",
        "reviews_recorded", "outstanding_reviews", "by_risk_category", "by_model",
        "by_decision_category", "first_decision_at", "last_decision_at",
    }


def test_dashboard_gzipped_when_accepted(client):
    response = client.get("/", headers={"Accept-Encoding": "gzip"})
    assert response.headers.get("content-encoding") == "gzip"
    assert "max-age=300" in response.headers.get("cache-control", "")
