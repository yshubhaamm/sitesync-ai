"""Browser (CORS) access for a local frontend. Exact origins only; no wildcard; no credentials."""
import pytest

from app.config import Settings
from tests.conftest import chat

ALLOWED = ["http://localhost:5173", "http://127.0.0.1:5173"]
CHAT = chat(("12/08/24, 9:15 am", "Ramesh Kumar", "22 labour aaye"))


def preflight(client, origin, path="/api/v1/whatsapp/import", method="POST", headers="content-type"):
    return client.options(path, headers={"Origin": origin, "Access-Control-Request-Method": method,
                                         "Access-Control-Request-Headers": headers})


@pytest.mark.parametrize("origin", ALLOWED)
@pytest.mark.parametrize("path,method", [("/api/v1/whatsapp/import", "POST"), ("/api/v1/whatsapp/import-file", "POST"),
                                         ("/api/v1/reports/daily", "GET"), ("/api/v1/projects/p/state", "GET"),
                                         ("/api/v1/projects/p/milestones/recompute", "POST"), ("/health", "GET")])
def test_preflight_succeeds_for_the_local_vite_origins(make_client, origin, path, method):
    r = preflight(make_client(), origin, path, method)
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == origin                 # the exact origin, never "*"
    assert method in r.headers["access-control-allow-methods"]
    assert "content-type" in r.headers["access-control-allow-headers"].lower()
    assert "access-control-allow-credentials" not in r.headers                 # no credentials / cookies
    assert "origin" in r.headers["vary"].lower()


@pytest.mark.parametrize("origin", ["http://evil.example", "http://localhost:3000", "https://localhost:5173",
                                    "http://localhost:5174", "null"])
def test_other_origins_are_refused(make_client, origin):
    r = preflight(make_client(), origin)
    assert r.status_code == 400 and "access-control-allow-origin" not in r.headers


def test_unlisted_method_or_header_is_refused(make_client):
    c = make_client()
    assert preflight(c, ALLOWED[0], method="DELETE").status_code == 400
    assert preflight(c, ALLOWED[0], headers="x-secret-header").status_code == 400


def test_real_requests_carry_the_cors_header_only_for_allowed_origins(make_client):
    c = make_client()
    ok = c.get("/health", headers={"Origin": ALLOWED[0]})
    assert ok.status_code == 200 and ok.headers["access-control-allow-origin"] == ALLOWED[0]
    assert "access-control-allow-origin" not in c.get("/health").headers                    # not a browser call
    assert "access-control-allow-origin" not in c.get("/health", headers={"Origin": "http://evil.example"}).headers


def test_errors_are_readable_by_the_frontend_too(make_client):
    c = make_client()
    h = {"Origin": ALLOWED[1]}
    r404 = c.get("/api/v1/projects/nope/state", headers=h)
    assert r404.status_code == 404 and r404.headers["access-control-allow-origin"] == ALLOWED[1]
    r422 = c.post("/api/v1/whatsapp/import", json={"project_id": "p", "chat_text": ""}, headers=h)
    assert r422.status_code == 422 and r422.headers["access-control-allow-origin"] == ALLOWED[1]
    assert r422.json()["detail"]["code"] == "empty_input"


@pytest.mark.parametrize("origin", ALLOWED)
def test_json_import_and_file_upload_work_from_an_allowed_origin(make_client, origin):
    c = make_client()
    h = {"Origin": origin}
    a = c.post("/api/v1/whatsapp/import", json={"project_id": "web", "chat_text": CHAT}, headers=h)
    assert a.status_code == 200 and a.headers["access-control-allow-origin"] == origin
    b = c.post("/api/v1/whatsapp/import-file", data={"project_id": "web2"}, headers=h,
               files={"file": ("chat.txt", CHAT.encode(), "text/plain")})
    assert b.status_code == 200 and b.headers["access-control-allow-origin"] == origin
    md = c.get("/api/v1/reports/daily", params={"project_id": "web", "format": "markdown"}, headers=h)
    assert md.status_code == 200 and md.headers["access-control-allow-origin"] == origin


def test_origins_are_configurable_and_the_defaults_then_stop_applying(make_client):
    c = make_client(cors_allow_origins="http://localhost:3000, http://127.0.0.1:3000/")
    assert preflight(c, "http://localhost:3000").status_code == 200
    assert preflight(c, "http://127.0.0.1:3000").status_code == 200           # trailing slash was normalised away
    assert preflight(c, ALLOWED[0]).status_code == 400


def test_settings_default_and_validation(monkeypatch):
    assert Settings(_env_file=None).cors_origin_list == ALLOWED
    monkeypatch.setenv("SITESYNC_CORS_ALLOW_ORIGINS", "http://localhost:3000,http://localhost:5173")
    assert Settings(_env_file=None).cors_origin_list == ["http://localhost:3000", "http://localhost:5173"]
    for bad in ("*", "http://*.example.com", "localhost:5173", "http://localhost:5173/app"):
        with pytest.raises(ValueError):
            Settings(_env_file=None, cors_allow_origins=bad)
