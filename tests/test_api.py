from fastapi.testclient import TestClient

from payment_schedule.api import app

client = TestClient(app)

BASE = {"amount": "10000.00", "apr": "6", "term_months": 36, "start_date": "2025-01-15"}


def test_health():
    assert client.get("/health").json() == {"status": "ok"}


def test_schedule_happy_path_returns_money_as_strings():
    r = client.post("/schedule", json=BASE)
    assert r.status_code == 200
    body = r.json()
    # Decimals serialize as strings: no float ever touches the wire
    assert body["regular_payment"] == "304.22"
    assert body["fees"] == "0.00"
    assert len(body["installments"]) == 36
    assert body["installments"][-1]["balance"] == "0.00"
    assert body["installments"][0]["due_date"] == "2025-02-15"


def test_numeric_json_amount_is_accepted():
    r = client.post("/schedule", json={**BASE, "amount": 10000.00, "apr": 6})
    assert r.status_code == 200
    assert r.json()["regular_payment"] == "304.22"


def test_zero_apr_over_http():
    r = client.post("/schedule", json={**BASE, "amount": "1000.00", "apr": "0", "term_months": 3})
    payments = [i["payment"] for i in r.json()["installments"]]
    assert payments == ["333.34", "333.34", "333.32"]
    assert r.json()["total_interest"] == "0.00"


def test_payoff_endpoint():
    r = client.post("/payoff", json={**BASE, "after_payment": 0})
    assert r.status_code == 200
    body = r.json()
    assert body["payoff_amount"] == "10000.00"
    assert body["prepayment_penalty"] == "0.00"
    assert body["payments_skipped"] == 36


def test_leap_year_dates_over_http():
    r = client.post("/schedule", json={**BASE, "start_date": "2024-01-31", "term_months": 3})
    dates = [i["due_date"] for i in r.json()["installments"]]
    assert dates == ["2024-02-29", "2024-03-31", "2024-04-30"]


def test_actual_365_is_selectable():
    r = client.post("/schedule", json={**BASE, "day_count": "actual/365"})
    assert r.status_code == 200


# ------------------------------------------------------ errors come back as 422, never 500


def test_sub_cent_amount_rejected():
    assert client.post("/schedule", json={**BASE, "amount": "100.005"}).status_code == 422


def test_schema_violations_rejected():
    for bad in ({"apr": "-1"}, {"term_months": 0}, {"amount": "0"}, {"day_count": "actual/360"}):
        assert client.post("/schedule", json={**BASE, **bad}).status_code == 422, bad


def test_engine_level_rejection_is_422_with_readable_message():
    r = client.post("/schedule", json={**BASE, "amount": "1.00", "apr": "0", "term_months": 360})
    assert r.status_code == 422
    assert "too small" in r.json()["detail"]


def test_payoff_past_end_of_term_is_422():
    r = client.post("/payoff", json={**BASE, "after_payment": 37})
    assert r.status_code == 422
