"""
Optional LLM assist. NO real model is ever called here: HTTP is replaced by httpx.MockTransport,
so these tests prove the integration, validation and fallback behaviour - not model quality.
"""
import json

import httpx
import pytest

from app.config import Settings
from app.db.database import connect, init_db
from app.services import import_service

LINE = "brickwork wala kaam chal raha hai aaj 15 log lage hain"        # construction-looking, rules cannot parse it
CHAT = f"12/08/24, 9:15 am - Ramesh Kumar: {LINE}\n"


@pytest.fixture
def conn(tmp_path):
    path = str(tmp_path / "llm.db")
    init_db(path)
    c = connect(path)
    yield c
    c.close()


def llm_client(handler):
    calls = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return handler(request)

    return httpx.Client(transport=httpx.MockTransport(wrapped)), calls


def reply(events):
    return lambda request: httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"events": events})}}]})


ON = dict(llm_enabled=True, llm_api_key="test-key", _env_file=None)


def run_import(conn, settings, client):
    return import_service.import_chat(conn, settings, project_id="p", raw_text=CHAT, source="paste", http_client=client)


def test_rules_only_by_default_and_the_llm_is_never_called(conn):
    client, calls = llm_client(reply([]))
    out = run_import(conn, Settings(_env_file=None), client)
    assert calls == [] and out["llm"]["mode"] == "rules" and out["llm"]["enabled"] is False
    assert out["events"]["not_understood"] == 1 and out["latest_report"].extraction_method == "rules"


def test_enabled_without_a_key_is_not_configured(conn):
    client, calls = llm_client(reply([]))
    out = run_import(conn, Settings(llm_enabled=True, _env_file=None), client)
    assert calls == [] and out["llm"]["mode"] == "rules"


def test_llm_event_is_used_but_never_auto_accepted_and_is_labelled(conn):
    client, calls = llm_client(reply([{"event_type": "LABOR_UPDATE", "worker_count": 15, "evidence": "15 log lage hain"}]))
    out = run_import(conn, Settings(**ON), client)
    assert len(calls) == 1 and calls[0]["response_format"] == {"type": "json_object"}
    assert out["llm"]["mode"] == "rules+llm" and out["llm"]["events"] == 1
    assert out["events"]["needs_review"] == 1 and out["events"]["accepted"] == 0 and out["events"]["not_understood"] == 0
    row = conn.execute("SELECT extraction_method, review_status, confidence, review_flags FROM events").fetchone()
    assert row["extraction_method"] == "llm" and row["review_status"] == "needs_review" and row["confidence"] < 0.80
    assert "llm_extracted" in row["review_flags"]
    rep = out["latest_report"]
    assert rep.extraction_method == "rules+llm" and rep.labour.items == []          # not a confirmed fact yet
    assert "Extracted with LLM assistance" in rep.needs_review[0].reason and "15 workers" in rep.needs_review[0].proposed


@pytest.mark.parametrize("bad_event", [
    {"event_type": "LABOR_UPDATE", "worker_count": 99, "evidence": "15 log lage hain"},        # number not in the message
    {"event_type": "LABOR_UPDATE", "worker_count": 15, "evidence": "twenty men were present"}, # evidence is not a quote
    {"event_type": "WORK_COMPLETED", "activity": "scaffolding", "evidence": "brickwork wala kaam"},  # unknown vocabulary
    {"event_type": "MADE_UP_TYPE", "evidence": "brickwork wala kaam"},
])
def test_hallucinated_or_invalid_llm_output_is_discarded(conn, bad_event):
    client, _ = llm_client(reply([bad_event]))
    out = run_import(conn, Settings(**ON), client)
    assert out["llm"]["used"] is False and out["llm"]["mode"] == "rules"
    assert out["events"]["not_understood"] == 1 and out["events"]["accepted"] == out["events"]["needs_review"] == 0


@pytest.mark.parametrize("handler", [
    lambda r: httpx.Response(500, text="server error"),
    lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "not json at all"}}]}),
    lambda r: httpx.Response(200, json={"unexpected": "shape"}),
    lambda r: (_ for _ in ()).throw(httpx.ConnectTimeout("timed out")),
])
def test_llm_failure_falls_back_to_rules_without_breaking_the_import(conn, handler):
    client, calls = llm_client(handler)
    out = run_import(conn, Settings(**ON), client)
    assert len(calls) == 1 and out["llm"]["failures"] == 1 and out["llm"]["mode"] == "rules"
    assert out["events"]["not_understood"] == 1 and out["messages"]["processed"] == 1
    assert any("LLM unavailable" in w for w in out["warnings"])


def test_llm_is_only_asked_about_lines_the_rules_could_not_parse(conn):
    client, calls = llm_client(reply([]))
    chat_text = f"12/08/24, 9:15 am - A: brickwork shuru ho gaya\n12/08/24, 9:20 am - A: 22 labour aaye\n12/08/24, 9:25 am - A: {LINE}\n"
    import_service.import_chat(conn, Settings(**ON), project_id="p", raw_text=chat_text, source="paste", http_client=client)
    assert len(calls) == 1 and LINE in calls[0]["messages"][1]["content"]


def test_llm_call_budget_is_respected(conn):
    client, calls = llm_client(reply([]))
    lines = "".join(f"12/08/24, 9:{10 + i} am - A: {LINE} {i}\n" for i in range(4))
    out = import_service.import_chat(conn, Settings(llm_max_calls_per_import=2, **ON), project_id="p", raw_text=lines,
                                     source="paste", http_client=client)
    assert len(calls) == 2 and out["llm"]["calls"] == 2
