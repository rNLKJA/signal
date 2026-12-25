"""What a stranger can do to the public demo, and what they can read from it.

Each test here covers a hole that was open before 1.22.0.
"""

import asyncio
import base64
import hashlib
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from signalkit import api
from signalkit.analyst import core
from signalkit.analyst.core import AnalyseRequest, Analyst, AnalystQuery, ReviewRequest
from signalkit.api import DASHBOARD_PATH, SmallRequests, create_app
from signalkit.governance import (
    DecisionCategory,
    DecisionEntry,
    DecisionLogger,
    InMemoryAuditStore,
)
from signalkit.ratelimit import RateLimiter

PLANTED = "<img src=x onerror=alert(1)>"
DAILY_MODEL_CALLS = core._model_budget  # as shipped, before conftest swaps it


@pytest.fixture()
def analyst(tmp_path):
    return Analyst(log_path=str(tmp_path / "decisions.jsonl"), offline=True)


@pytest.fixture()
def client(analyst):
    return TestClient(create_app(analyst))


def _raw_log(analyst) -> str:
    return "\n".join(e.model_dump_json() for e in analyst.recent_decisions(1000))


# --- planted text never comes back out --------------------------------------


def _old_entries() -> list[DecisionEntry]:
    """Entries as earlier versions wrote them, with a payload everywhere a stranger's
    text could get in."""
    answer = {
        "model_name": "deepseek-chat", "model_provider": "DeepSeek",
        "model_output_summary": f"You asked about {PLANTED}", "notes": f"Quoted {PLANTED}",
        "decision_made": "Returned trend analysis to caller via Signal API.",
        "use_case": "Crime trend analysis", "human_review_required": False,
        "data_sources": ["SA Police Crime statistics"], "tags": ["sa-crime", "trend-analysis"],
    }
    scope = "offense='theft' region='None' months=12"
    return [
        DecisionEntry(input_summary=f"source='sa' question='{PLANTED}' {scope}", **answer),
        DecisionEntry(input_summary=f"source='{PLANTED}' question='' {scope}",
                      **{**answer, "tags": [f"{PLANTED}-crime"]}),
        DecisionEntry(
            model_name="human-review (manual)", input_summary="Human review of decision d-0a1b2c3d",
            model_output_summary=PLANTED, decision_made="Overrode decision d-0a1b2c3d.",
            decision_category=DecisionCategory.review, use_case="Human review of AI decision",
            human_review_required=False, human_reviewer=PLANTED, override_applied=True,
            override_reason=PLANTED, reviews_decision_id="d-0a1b2c3d", notes=PLANTED,
            data_sources=[PLANTED], tags=["human-review", "d-0a1b2c3d"],
        ),
        DecisionEntry(
            model_name="none", input_summary=f"Preview of sa resource r1 ({PLANTED})",
            model_output_summary=PLANTED, decision_made="Returned a catalogue data preview via Signal API.",
            decision_category=DecisionCategory.retrieval, use_case="Open-data catalogue preview",
            human_review_required=False, data_sources=[PLANTED], tags=["sa", "catalogue-preview"],
        ),
        DecisionEntry(  # nothing Signal writes, such as a line from another app
            model_name=PLANTED, model_version=PLANTED, model_provider=PLANTED, input_summary=PLANTED,
            model_output_summary=PLANTED, decision_made=PLANTED, use_case=PLANTED, agency=PLANTED,
            officer_id=PLANTED, legislative_basis=PLANTED, notes=PLANTED, tenant_id=PLANTED,
            human_review_required=True, human_reviewer=PLANTED, override_reason=PLANTED,
            data_sources=[PLANTED], tags=[PLANTED],
        ),
    ]


def test_planted_text_is_on_no_public_page(client, analyst):
    entries = _old_entries()
    for entry in entries:
        analyst._logger.log(entry)
    assert _raw_log(analyst).count(PLANTED) > 20  # the log itself is never rewritten

    paths = [r.path for r in client.app.routes if "GET" in getattr(r, "methods", ())]
    pages = [p for p in paths if "{" not in p] + [f"/decisions/{e.decision_id}" for e in entries]
    assert {"/decisions", "/decisions.csv", "/governance/register"} <= set(pages)
    for page in pages:
        text = client.get(page).text
        assert "onerror" not in text, page


def test_public_copy_says_what_it_left_out(client, analyst):
    asked, _, review, preview, unknown = _old_entries()
    for entry in (asked, review, preview, unknown):
        analyst._logger.log(entry)
    shown = {e["decision_id"]: e for e in client.get("/decisions").json()}
    assert shown[asked.decision_id]["input_summary"] == (
        "source='sa' offense='theft' region='None' months=12"
    )
    assert set(shown[asked.decision_id]["withheld"]) == {"question", "model_output_summary", "notes"}
    assert shown[review.decision_id]["human_reviewer"] == "a named reviewer"
    assert shown[review.decision_id]["model_output_summary"] == "Overrode decision d-0a1b2c3d."
    assert shown[preview.decision_id]["use_case"] == "Open-data catalogue preview"
    assert shown[unknown.decision_id]["use_case"] == "Not shown here."
    # the copy is not the record, and the record still checks out
    assert client.get("/decisions/verify").json()["valid"] is True


def test_an_older_entry_keeps_its_model(client, analyst):
    """Its input line isn't worded as it is now, but its decision shows it is Signal's own."""
    entry = _old_entries()[0].model_copy(update={"input_summary": "offense='theft' months=12"})
    analyst._logger.log(entry)
    shown = client.get(f"/decisions/{entry.decision_id}").json()
    assert (shown["model_name"], shown["use_case"]) == ("deepseek-chat", "Crime trend analysis")
    assert set(shown["withheld"]) == {"input_summary", "model_output_summary", "notes"}
    assert shown["data_sources"] == ["SA Police Crime statistics"]


def test_each_part_left_out_is_named_once(client, analyst):
    asked = _old_entries()[0]
    short = asked.input_summary.replace("offense='theft'", "offense='ass'")
    analyst._logger.log(asked.model_copy(update={"input_summary": short}))
    (entry,) = client.get("/decisions").json()
    assert entry["withheld"] == ["input_summary", "model_output_summary", "question", "notes"]


def test_no_hash_is_published_to_check_a_guess_against(client, analyst):
    asked = _old_entries()[0]
    analyst._logger.log(asked)
    analyst.ask(AnalystQuery(offense="theft"))
    record = analyst.recent_decisions()[-1]
    assert record.prev_hash and record.entry_hash
    for page in ("/decisions", "/decisions.csv", "/decisions.ndjson", f"/decisions/{asked.decision_id}"):
        text = client.get(page).text
        assert record.prev_hash not in text and record.entry_hash not in text, page
    assert client.get("/decisions/verify").json()["head_hash"] == record.entry_hash


def test_letters_cannot_spell_a_word_on_the_page(client):
    reply = client.post("/ask/multi", json={"offenses": ["S", "C", "A", "M"]})
    assert reply.status_code == 200  # it's answered, only not put on show
    *steps, whole = client.get("/decisions").json()
    assert whole["input_summary"] == (
        "compound source='sa' offenses=['...', '...', '...', '...'] region='None' months=18"
    )
    for entry in (*steps, whole):
        assert "'...'" in entry["input_summary"]
        assert entry["model_output_summary"] == "Not shown here."
        assert entry["withheld"] == ["input_summary", "model_output_summary"]


def test_a_short_or_empty_filter_does_not_hide_the_rest_of_the_entry(client, analyst):
    client.post("/ask", json={"offense": "sex"})
    client.post("/ask", json={"offense": "", "region": ""})
    short, empty = client.get("/decisions").json()
    assert short["input_summary"] == "source='sa' offense='...' region='None' months=12"
    assert empty["input_summary"] == "source='sa' offense='' region='' months=12"
    assert empty["withheld"] == []
    for shown, record in zip((short, empty), analyst.recent_decisions(), strict=True):
        assert shown["data_sources"] == record.data_sources
        assert shown["model_name"] == core.DETERMINISTIC_MODEL
    # An invented source used to appear beside the real one.
    assert "a public dataset" not in client.get("/governance/transparency").text


@pytest.mark.parametrize("space", ["\t", "\n", "\u3000"])
def test_odd_spaces_do_not_hide_which_ai_is_used(client, space):
    reply = client.post("/ask/multi", json={"offenses": [f"{space}theft", "robbery"]})
    assert reply.status_code == 200
    assert "Not shown here." not in client.get("/governance/transparency").text


@pytest.mark.parametrize("filters", [{"region": "\x1c\x1d\x1e\x1f"}, {"offense": "\x1ctheft"}])
def test_characters_nobody_can_see_match_nothing(client, analyst, filters):
    """They used to count as an empty filter, so a message made of them was published."""
    assert client.post("/ask", json=filters).status_code == 404
    assert analyst.recent_decisions() == []


@pytest.mark.parametrize("region", ["\x1c\x1d\x1e\x1f" * 20, "BROO\u212aLYN"])
def test_only_the_characters_names_use_are_published(client, analyst, region):
    analyst._logger.log(_old_entries()[0].model_copy(update={
        "input_summary": f"source='nyc' question='' offense='theft' region='{region}' months=12",
        "model_output_summary": f"In {region}, theft rose.",
    }))
    (entry,) = client.get("/decisions").json()
    assert entry["input_summary"] == entry["model_output_summary"] == "Not shown here."
    assert region not in client.get("/decisions.csv").text


def test_the_compliance_report_checks_the_log_and_not_the_published_copies(client):
    client.post("/ask", json={"offense": "theft"})
    report = client.get("/governance/compliance-report")
    assert "chain verified, head " in report.text and report.json()["chain_head"]


def test_signals_own_entries_are_published_whole(client):
    client.post("/ask", json={"offense": "theft", "region": "adelaide"})
    client.post("/compare", json={"offense": "robbery"})
    client.post("/ask/multi", json={"offenses": ["theft", "robbery"]})
    entries = client.get("/decisions").json()
    assert len(entries) == 5
    assert [e["withheld"] for e in entries] == [[]] * 5


def test_question_is_neither_logged_nor_sent_to_the_model(client, analyst, monkeypatch):
    prompts = []
    monkeypatch.setenv("SIGNAL_LLM_API_KEY", "test-key")
    monkeypatch.setattr(core, "_llm_complete", lambda prompt, *a: prompts.append(prompt) or "A summary.")
    words = "my neighbour at 12 Smith St"
    client.post("/ask", json={"question": words, "offense": "theft"})
    client.post("/compare", json={"question": words, "offense": "theft"})
    client.post("/ask/multi", json={"question": words, "offenses": ["theft", "robbery"]})
    assert len(prompts) >= 4
    assert words not in "".join(prompts)
    assert words not in _raw_log(analyst)


# --- only known, short values get in ----------------------------------------


@pytest.mark.parametrize("path, body", [
    ("/ask", {"source": PLANTED}),
    ("/compare", {"source": PLANTED}),
    ("/ask/multi", {"offenses": ["theft", "robbery"], "source": PLANTED}),
    ("/ask", {"question": "x" * 301}),
    ("/ask", {"offense": "x" * 81}),
    ("/ask", {"region": "x" * 81}),
    ("/ask/multi", {"offenses": ["theft", "robbery"], "question": "x" * 301}),
    ("/ask/multi", {"offenses": ["theft", "x" * 81]}),
    ("/ask/multi", {"offenses": ["theft", "robbery"], "region": "x" * 81}),
    ("/compare", {"question": "x" * 301}),
    ("/compare", {"offense": "x" * 81}),
])
def test_unknown_or_long_values_are_refused(client, analyst, path, body):
    assert client.post(path, json=body).status_code == 422
    assert analyst.recent_decisions() == []


@pytest.mark.parametrize("model, body", [
    (ReviewRequest, {"reviewer": "x" * 81}),
    (ReviewRequest, {"reviewer": "x", "note": "x" * 501}),
    (ReviewRequest, {"reviewer": "x", "override": True, "override_reason": "x" * 501}),
    (AnalyseRequest, {"resource_ids": ["a"], "title": "x" * 301}),
    (AnalyseRequest, {"resource_ids": ["x" * 81]}),
    (AnalyseRequest, {"resource_ids": ["a"] * 11}),
])
def test_long_review_and_dataset_text_is_refused(model, body):
    with pytest.raises(ValueError, match="at most"):
        model(**body)


@pytest.mark.parametrize("address", [
    "/datasets?q=", "/resources/x/preview?title=", "/resources/x/analyse?title=",
    "/resources/x/analyse?date_field=", "/resources/x/analyse?value_field=",
])
def test_long_text_in_an_explorer_address_is_refused(client, monkeypatch, address):
    monkeypatch.setenv("SIGNAL_EXPLORER", "1")
    assert client.get(address + "x" * 301).status_code == 422


def test_a_refused_request_is_not_sent_back(client):
    reply = client.post("/ask", json={"question": "my own words " * 100})
    assert reply.status_code == 422 and "my own words" not in reply.text
    assert reply.json()["detail"][0]["msg"] == "String should have at most 300 characters"
    unknown = client.get("/decisions/my-own-words")
    assert unknown.status_code == 404 and "my-own-words" not in unknown.text


def test_a_review_of_nothing_does_not_repeat_the_id(client, monkeypatch):
    monkeypatch.setenv("SIGNAL_API_KEY", "secret")
    key = {"X-API-Key": "secret"}
    refused = client.post("/decisions/d-planted/review", json={"reviewer": "a"}, headers=key)
    assert refused.status_code == 404 and "planted" not in refused.text


def test_a_long_request_is_refused_even_if_it_hides_its_length(client):
    refused = client.post("/ask", json={"question": "x" * 30_000})
    assert refused.status_code == 413 and refused.headers["x-content-type-options"] == "nosniff"
    assert client.post("/ask", content=(b"x" * 10_000 for _ in range(3))).status_code == 413


@pytest.mark.parametrize("sizes, status", [((9_000, 9_000), 200), ((9_000, 9_000, 9_000), 413)])
def test_a_request_sent_in_pieces_is_counted_whole_and_passed_on_whole(sizes, status):
    pieces = [
        {"type": "http.request", "body": b"x" * size, "more_body": n < len(sizes)}
        for n, size in enumerate(sizes, 1)
    ]
    waiting, sent, arrived = list(pieces), [], []

    async def receive():
        return waiting.pop(0)

    async def send(message):
        sent.append(message)

    async def app(scope, receive, send):
        arrived.extend([await receive() for _ in pieces])
        await send({"type": "http.response.start", "status": 200, "headers": []})

    asyncio.run(SmallRequests(app)({"type": "http", "method": "POST"}, receive, send))
    assert sent[0]["status"] == status
    assert arrived == (pieces if status == 200 else [])


def test_a_request_that_never_ends_is_given_up_on(monkeypatch):
    """Otherwise one person could hold a place on the site for as long as they liked."""
    monkeypatch.setattr(api, "MAX_WAIT", 0.05)
    waiting, sent = [{"type": "http.request", "body": b"{", "more_body": True}], []

    async def receive():
        return waiting.pop() if waiting else await asyncio.Event().wait()

    async def send(message):
        sent.append(message)

    async def app(scope, receive, send):
        pytest.fail("half a request was passed on")

    request = SmallRequests(app)({"type": "http", "method": "POST"}, receive, send)
    asyncio.run(asyncio.wait_for(request, 5))
    assert sent[0]["status"] == 408


def test_answers_at_the_same_moment_keep_the_chain_whole():
    """Every answer adds a line, so two visitors at once mustn't claim the same place."""

    class SlowStore(InMemoryAuditStore):
        def append(self, line: str) -> None:
            time.sleep(0.005)
            super().append(line)

    logger = DecisionLogger(SlowStore())
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(logger.log, _old_entries()))
    assert logger.verify().valid and logger.verify().chained_entries == len(_old_entries())


def test_explorer_is_off_by_default(client, analyst):
    assert client.get("/api").json()["features"] == {"reviews": False, "explorer": False}
    for path in ("/datasets", "/datasets/x", "/resources/x/preview", "/resources/x/analyse"):
        assert client.get(path).status_code == 404
    assert client.post("/resources/analyse", json={"resource_ids": ["x"]}).status_code == 404
    assert analyst.recent_decisions() == []


# --- one place means one place ----------------------------------------------


def test_a_place_does_not_count_its_neighbours(client):
    """PORT AUGUSTA used to include PORT AUGUSTA WEST, so /ask and /compare disagreed."""
    compared = client.post("/compare", json={"months": 24}).json()["series"]
    totals = {s["region"]: s["total"] for s in compared}
    assert totals["PORT AUGUSTA"] == 5420
    for region, total in totals.items():
        stats = client.post("/ask", json={"region": region.lower(), "months": 24}).json()["stats"]
        assert stats["total_offences"] == total, region


def test_part_of_a_name_offers_the_full_ones(client):
    response = client.post("/ask", json={"region": "Whyalla"})
    assert response.status_code == 404
    detail = response.json()["detail"]
    assert detail["valid_values"]["regions"] == ["WHYALLA NORRIE", "WHYALLA STUART"]


def test_spaces_around_a_filter_do_not_count(client):
    tidy, loose = (
        client.post("/ask", json={"offense": offense, "region": region}).json()
        for offense, region in (("theft", "adelaide"), (" theft\n", " adelaide "))
    )
    assert loose["stats"] == tidy["stats"]
    first, second = client.get("/decisions").json()
    assert first["input_summary"] == second["input_summary"]
    assert first["withheld"] == second["withheld"] == []


def test_no_match_names_the_part_that_did_not_match(client):
    def answer(**filters):
        return client.post("/ask", json=filters).json()["detail"]

    assert "full name" in answer(offense="theft", region="nowhere")["message"]
    assert "offence" in answer(offense="piracy")["message"]
    right_place = answer(offense="piracy", region="adelaide")
    assert right_place["message"] == "No records match that offence in that region."
    assert list(right_place["valid_values"]) == ["offenses"]


def test_every_region_the_page_offers_has_records(client):
    page = DASHBOARD_PATH.read_text(encoding="utf-8")
    offered = re.findall(r"<option>([^<]+)", page.split('id="region-options">')[1].split("</datalist>")[0])
    assert len(offered) > 10
    for region in offered:
        assert client.post("/ask", json={"region": region}).status_code == 200, region


# --- limits that can't be talked around -------------------------------------


def _ask_from(app, address: str, claiming: str = "") -> int:
    visitor = TestClient(app, client=(address, 50000))
    headers = {"X-Forwarded-For": claiming} if claiming else {}
    return visitor.post("/ask", json={"offense": "theft"}, headers=headers).status_code


def test_visitor_limit_ignores_addresses_the_visitor_made_up(analyst):
    app = create_app(analyst, rate_limiter=RateLimiter(limit=2, window_seconds=60))
    codes = [_ask_from(app, "203.0.113.7", claiming=f"10.0.0.{i}") for i in range(3)]
    assert codes == [200, 200, 429]
    assert _ask_from(app, "203.0.113.8") == 200  # someone else is unaffected


def test_one_home_with_many_addresses_is_one_visitor(analyst):
    app = create_app(analyst, rate_limiter=RateLimiter(limit=2, window_seconds=60))
    assert [_ask_from(app, f"2001:db8:1:2::{i}") for i in range(3)] == [200, 200, 429]
    assert _ask_from(app, "2001:db8:1:ff::1") == 429  # the same home, another corner of its block
    assert _ask_from(app, "2001:db8:1:100::1") == 200  # the home next door
    # An IPv4 visitor written the IPv6 way is still that one visitor, not everyone.
    assert [_ask_from(app, a) for a in ("::ffff:1.2.3.4", "1.2.3.4", "::ffff:1.2.3.4")] == [200, 200, 429]
    assert _ask_from(app, "::ffff:5.6.7.8") == 200


def test_one_visitor_cannot_use_up_what_everyone_shares(analyst):
    app = create_app(
        analyst,
        visitor_limiter=RateLimiter(limit=3, window_seconds=3600),
        shared_limiter=RateLimiter(limit=5, window_seconds=3600),
    )
    greedy = TestClient(app, client=("203.0.113.7", 50000))
    codes = [greedy.post("/ask", json={"region": "nowhere"}).status_code for _ in range(9)]
    assert codes == [404] * 3 + [429] * 6
    assert "about 60 minutes" in greedy.post("/ask", json={}).json()["detail"]
    assert _ask_from(app, "203.0.113.8") == 200


def test_a_multi_step_question_counts_once_for_each_offence(analyst):
    app = create_app(analyst, visitor_limiter=RateLimiter(limit=5, window_seconds=3600))
    visitor = TestClient(app)
    body = {"offenses": ["theft", "robbery", "fraud"]}
    assert [visitor.post("/ask/multi", json=body).status_code for _ in range(2)] == [200, 429]
    assert [visitor.post("/ask", json={}).status_code for _ in range(3)] == [200, 200, 429]


def test_all_visitors_share_a_ceiling_after_their_first_questions(analyst):
    app = create_app(analyst, shared_limiter=RateLimiter(limit=2, window_seconds=60))
    app.state.first_limiter = RateLimiter(limit=1, window_seconds=60)
    visitors = [f"203.0.113.{i}" for i in range(3)]
    assert [_ask_from(app, v) for v in visitors] == [200, 200, 200]
    assert [_ask_from(app, v) for v in visitors] == [200, 200, 429]
    assert len(analyst.recent_decisions()) == 5


def test_nobody_can_shut_another_visitor_out(analyst):
    """Six people who ask all they can also use up what everyone shares."""
    app = create_app(analyst, rate_limiter=RateLimiter(limit=0))  # so the test needn't wait
    matches_nothing = {"offenses": ["zz"] * 6}  # quick, and it still counts as six
    for n in range(6):
        greedy = TestClient(app, client=(f"203.0.113.{n}", 50000))
        codes = [greedy.post("/ask/multi", json=matches_nothing).status_code for _ in range(10)]
    assert codes[-1] == 429  # nothing is left to share
    assert [_ask_from(app, "198.51.100.9") for _ in range(11)] == [200] * 10 + [429]


def test_the_limiter_forgets_visitors_who_do_not_come_back():
    clock = [0.0]
    limiter = RateLimiter(limit=5, window_seconds=60, now=lambda: clock[0])
    for n in range(10_001):
        limiter.check(f"visitor {n}")
    clock[0] = 61.0
    limiter.check("someone new")
    assert list(limiter._hits) == ["someone new"]


@pytest.mark.parametrize("path, body", [
    ("/compare", {}), ("/ask/multi", {"offenses": ["theft"] * 2}),
])
def test_every_answer_route_is_limited(analyst, path, body):
    limiter = RateLimiter(limit=len(body.get("offenses", "1")), window_seconds=60)
    client = TestClient(create_app(analyst, rate_limiter=limiter))
    assert [client.post(path, json=body).status_code for _ in range(2)] == [200, 429]


def test_ceilings_are_on_by_default(analyst):
    limits = create_app(analyst).state
    assert (limits.shared_limiter.limit, limits.shared_limiter.window) == (300, 3600)
    assert (limits.visitor_limiter.limit, limits.visitor_limiter.window) == (60, 3600)
    assert (limits.first_limiter.limit, limits.first_limiter.window) == (10, 3600)
    assert (DAILY_MODEL_CALLS.limit, DAILY_MODEL_CALLS.window) == (200, 86400)


@pytest.fixture()
def paid_calls(monkeypatch):
    """Turn the model on and count the calls that would cost money."""
    import httpx

    calls = []
    monkeypatch.setenv("SIGNAL_LLM_API_KEY", "test-key")
    monkeypatch.setattr(httpx, "post", lambda *a, **k: calls.append(1) or httpx.Response(
        200, json={"choices": [{"message": {"content": "A faithful summary."}}]},
        request=httpx.Request("POST", "https://example.com"),
    ))
    return calls


def _allow_model_calls(monkeypatch, number: int) -> None:
    monkeypatch.setattr(core, "_model_budget", RateLimiter(limit=number, window_seconds=86400))


def test_a_limit_of_zero_means_no_paid_calls(analyst, monkeypatch, paid_calls):
    _allow_model_calls(monkeypatch, 0)
    assert analyst.ask(AnalystQuery(offense="theft")).model_used == core.DETERMINISTIC_MODEL
    assert paid_calls == []


def test_a_check_cut_short_is_not_kept_and_pays_only_for_what_is_missing(monkeypatch, paid_calls):
    _allow_model_calls(monkeypatch, 1)
    assert "didn't answer every case" in core.compute_validation()["llm_judge"]["note"]
    assert core._validation_cache == {}
    _allow_model_calls(monkeypatch, 200)
    measured = core.compute_validation()
    assert "agreement_with_deterministic" in measured["llm_judge"]
    assert core._validation_cache == {"with-judge": measured}
    assert len(paid_calls) == measured["labelled_cases"]


def test_a_crowd_waiting_for_the_model_does_not_hold_up_the_rest(analyst, monkeypatch, paid_calls):
    assert core.MODEL_CALLS_AT_ONCE == 20
    monkeypatch.setattr(core, "_model_places", threading.BoundedSemaphore(1))
    with core._model_places:  # someone else is waiting for the model
        asked = time.monotonic()
        assert analyst.ask(AnalystQuery(offense="theft")).model_used == core.DETERMINISTIC_MODEL
        assert time.monotonic() - asked < 2
    assert paid_calls == []
    for offense in ("theft", "robbery"):  # and each call gives its place back
        assert analyst.ask(AnalystQuery(offense=offense)).model_used != core.DETERMINISTIC_MODEL


def test_visitors_who_ask_together_share_one_paid_check_and_nobody_waits(monkeypatch):
    monkeypatch.setenv("SIGNAL_LLM_API_KEY", "test")
    paid_for, let_it_finish = [], threading.Event()

    def slow_judge(narrative, *_):
        paid_for.append(narrative)
        return let_it_finish.wait(0.2) or True

    monkeypatch.setattr(core, "_llm_judge", slow_judge)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(core.compute_validation)
        while not paid_for:
            time.sleep(0.01)
        others = [core.compute_validation() for _ in range(5)]  # would hang here if they waited
        let_it_finish.set()
        measured = first.result(10)
    assert all(o["deterministic_check"] == measured["deterministic_check"] for o in others)
    assert all("Being measured now" in o["llm_judge"]["note"] for o in others)
    assert core.compute_validation() == measured and "precision" in measured["llm_judge"]
    assert len(paid_for) == measured["labelled_cases"]


def test_model_calls_stop_at_the_daily_ceiling(analyst, monkeypatch, paid_calls):
    _allow_model_calls(monkeypatch, 1)
    answers = [analyst.ask(AnalystQuery(offense=o)) for o in ("theft", "robbery", "assault")]
    assert len(paid_calls) == 1
    assert [a.model_used == core.DETERMINISTIC_MODEL for a in answers] == [False, True, True]
    assert "SA Police recorded" in answers[2].narrative


# --- the page ---------------------------------------------------------------


def _script() -> str:
    return re.search(r"<script>(.*?)</script>", DASHBOARD_PATH.read_text(encoding="utf-8"), re.DOTALL)[1]


def test_browser_runs_only_signals_own_script(client):
    response = client.get("/")
    policy = dict(
        part.split(" ", 1) for part in response.headers["content-security-policy"].split("; ")
    )
    own = base64.b64encode(hashlib.sha256(_script().encode()).digest()).decode()
    fingerprint, *folders = policy["script-src"].split()
    assert fingerprint == f"'sha256-{own}'"
    libraries = re.findall(r'\ssrc="(https:[^"]+)"', DASHBOARD_PATH.read_text(encoding="utf-8"))
    assert len(folders) == len(libraries) == 2
    assert all(url.startswith(folder) for url, folder in zip(libraries, folders, strict=True))
    assert policy["connect-src"] == "'self'"
    assert policy["default-src"] == policy["base-uri"] == "'none'"
    assert policy["form-action"] == "'self'"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_page_has_one_way_to_write_markup():
    script = _script()
    assert script.count("innerHTML") == 1  # inside put(), which escapes
    assert script.count("bindPopup(") == script.count("bindPopup(markup(") == 1
    for other in ("outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert other not in script
    assert not re.search(r"<[^>]+\son\w+\s*=", DASHBOARD_PATH.read_text(encoding="utf-8"))


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_page_escapes_what_it_is_given():
    helper = _script().split("class Markup", 1)[1].split("const put", 1)[0]
    check = "class Markup" + helper + """
      const bad = '<img src=x onerror="alert(1)">';
      const row = html`<li title="${bad}">${bad}</li>`;
      process.stdout.write(String(html`<ul>${[row, row]}${null}${0}</ul>`) + "\\n" + markup(bad));
    """
    listed, bare = subprocess.run(
        ["node", "-e", check], capture_output=True, text=True, check=True
    ).stdout.split("\n")
    safe = "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;"
    assert bare == safe
    row = f'<li title="{safe}">{safe}</li>'
    assert listed == f"<ul>{row}{row}0</ul>"
