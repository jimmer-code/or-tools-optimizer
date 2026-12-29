"""The workbench uses the same public routes and billing hooks as API clients."""

from fastapi.testclient import TestClient

from or_tools_optimizer.app import ChargeOutcome, QUICKSTART_EXAMPLES, create_app


def test_playground_html_and_packaged_assets():
    client = TestClient(create_app())
    page = client.get("/playground")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert 'data-auto-solve="true"' in page.text
    for name in QUICKSTART_EXAMPLES:
        assert f'data-solver="{name}"' in page.text
    for asset in ("style.css", "app.js", "packing.js", "charts.js", "ui.js", "presets.js", "plans.js"):
        response = client.get(f"/playground/assets/{asset}")
        assert response.status_code == 200
        assert response.text.strip()
    assert client.get("/playground/assets/%2e%2e/app.py").status_code == 404


def test_standby_manual_solve_and_validation_errors():
    events = []

    async def charge(event):
        events.append(event)
        return ChargeOutcome()

    client = TestClient(create_app(charge_fn=charge))
    page = client.get("/playground")
    assert 'data-auto-solve="false"' in page.text
    payload = QUICKSTART_EXAMPLES["bin_packing_3d"]
    duplicate = [payload["containers"][0]] * 2
    response = client.post("/v1/solve/bin-packing-3d", json={**payload, "containers": duplicate})
    assert response.status_code == 422
    assert "Duplicate container" in response.json()["details"][0]["msg"]
    assert not events

    response = client.post("/v1/solve/bin-packing-3d", json={**payload, "require_support": True})
    assert response.json()["verification"]["checks"]["support"]
    assert events == ["solve-bin-packing-3d"]
