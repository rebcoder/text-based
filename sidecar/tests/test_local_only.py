"""The sidecar only answers its own UI.

Binding 127.0.0.1 keeps other machines out but not the user's browser: any
web page can send requests to a loopback port. These tests pin the two guards
in main.py (Origin allowlist, Host allowlist) that stop a page from driving
the API. No sample footage needed.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


class TestOriginAllowlist:
    @pytest.mark.parametrize("origin", ["tauri://localhost", "http://tauri.localhost"])
    def test_app_origins_allowed_and_get_cors_headers(
        self, client: TestClient, origin: str,
    ) -> None:
        r = client.get("/health", headers={"Origin": origin})
        assert r.status_code == 200
        assert r.headers["access-control-allow-origin"] == origin

    @pytest.mark.parametrize("origin", ["http://localhost:4200", "http://127.0.0.1:4200"])
    def test_dev_server_origin_only_with_dev_flag(
        self, client: TestClient, origin: str, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import sidecar.app.main as main_mod

        # A normal run: something else on the user's port 4200 is not us.
        assert client.get("/health", headers={"Origin": origin}).status_code == 403
        monkeypatch.setattr(main_mod, "_dev_mode", True)   # what --dev sets
        r = client.get("/health", headers={"Origin": origin})
        assert r.status_code == 200
        assert r.headers["access-control-allow-origin"] == origin

    def test_no_origin_allowed(self, client: TestClient) -> None:
        # <video>/<img> loads, curl, the CLI.
        assert client.get("/health").status_code == 200

    @pytest.mark.parametrize("origin", [
        "https://evil.example",
        "http://localhost:3000",     # another local dev server is still not us
        "http://localhost:4200.evil.example",
        "null",                      # sandboxed iframe / file://
    ])
    def test_foreign_origin_rejected_before_routing(
        self, client: TestClient, origin: str,
    ) -> None:
        r = client.get("/projects/recent", headers={"Origin": origin})
        assert r.status_code == 403
        assert "access-control-allow-origin" not in r.headers

    def test_foreign_post_without_preflight_never_reaches_the_route(
        self, client: TestClient,
    ) -> None:
        # The "simple request" trick: a body with no JSON content type skips
        # the CORS preflight. An unknown project would be a 404 if the route
        # ran; the guard must answer first.
        r = client.post(
            "/jobs/export",
            content=b'{"project_id": "x", "output_path": "/tmp/x.mp4"}',
            headers={"Origin": "https://evil.example", "Content-Type": "text/plain"},
        )
        assert r.status_code == 403

    def test_foreign_preflight_rejected(self, client: TestClient) -> None:
        r = client.options("/jobs/export", headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
        })
        assert r.status_code == 403


class TestHostAllowlist:
    def test_dns_rebinding_host_rejected(self, client: TestClient) -> None:
        # After rebinding, the page is same-origin (no Origin header) but the
        # Host header is still the attacker's name.
        r = client.get("/projects/recent", headers={"Host": "evil.example:51234"})
        assert r.status_code == 403

    @pytest.mark.parametrize("host", ["127.0.0.1:51234", "localhost:51234"])
    def test_loopback_hosts_allowed(self, client: TestClient, host: str) -> None:
        assert client.get("/health", headers={"Host": host}).status_code == 200

    def test_testclient_default_host_is_not_special(self, client: TestClient) -> None:
        assert client.get("/health", headers={"Host": "testserver"}).status_code == 403
