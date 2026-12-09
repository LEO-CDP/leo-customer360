from __future__ import annotations

from fastapi import HTTPException
from starlette.requests import Request

from src import server


def _request(headers: list[tuple[bytes, bytes]]) -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/reindex",
            "headers": headers,
            "client": ("127.0.0.1", 1234),
            "server": ("docs", 8001),
        }
    )


def test_reindex_access_requires_the_internal_secret(monkeypatch):
    monkeypatch.setattr(server, "INTERNAL_API_SECRET", "test-secret")
    monkeypatch.setattr(server.limiter, "is_internal", lambda request: False)

    try:
        server._require_reindex_access(_request([]))
    except HTTPException as exc:
        assert exc.status_code == 403
    else:
        raise AssertionError("unauthenticated reindex access was accepted")


def test_reindex_access_accepts_a_trusted_internal_request(monkeypatch):
    monkeypatch.setattr(server, "INTERNAL_API_SECRET", "test-secret")
    monkeypatch.setattr(server.limiter, "is_internal", lambda request: True)

    server._require_reindex_access(_request([(b"x-internal-auth", b"test-secret")]))

def test_profile_context_is_accepted_only_from_a_trusted_caller(monkeypatch):
    monkeypatch.setattr(server, "INTERNAL_API_SECRET", "test-secret")
    ask = server.AskRequest(question="Why?", context=["Churn risk tier: high"])

    monkeypatch.setattr(server.limiter, "is_internal", lambda request: False)
    try:
        server._trusted_context(ask, _request([]))
    except HTTPException as exc:
        assert exc.status_code == 403
    else:
        raise AssertionError("browser-supplied context was accepted")

    # Without context nothing needs trust, and a trusted caller's context passes through.
    assert server._trusted_context(server.AskRequest(question="Why?"), _request([])) == (None, None, None, None, None)
    monkeypatch.setattr(server.limiter, "is_internal", lambda request: True)
    assert server._trusted_context(ask, _request([(b"x-internal-auth", b"test-secret")])) == (
        ["Churn risk tier: high"],
        None,
        None,
        None,
        None,
    )


def test_view_and_dialog_are_accepted_only_from_a_trusted_caller(monkeypatch):
    monkeypatch.setattr(server, "INTERNAL_API_SECRET", "test-secret")
    ask = server.AskRequest(question="What does this tab show?", view="Agent Workflow", dialog="Add Data Source")

    monkeypatch.setattr(server.limiter, "is_internal", lambda request: False)
    for req in (ask, server.AskRequest(question="Q?", view="Agent Workflow"), server.AskRequest(question="Q?", dialog="Add Data Source")):
        try:
            server._trusted_context(req, _request([]))
        except HTTPException as exc:
            assert exc.status_code == 403
            assert "context, context_title, view, dialog, history, summary and recalled_turn require" in exc.detail
        else:
            raise AssertionError("browser-supplied view/dialog was accepted")

    monkeypatch.setattr(server.limiter, "is_internal", lambda request: True)
    assert server._trusted_context(ask, _request([(b"x-internal-auth", b"test-secret")])) == (
        None,
        "Agent Workflow",
        "Add Data Source",
        None,
        None,
    )


def test_context_title_is_accepted_only_from_a_trusted_caller(monkeypatch):
    monkeypatch.setattr(server, "INTERNAL_API_SECRET", "test-secret")
    ask = server.AskRequest(question="Why is this segment empty?", context=["Members: 0"], context_title="Segment on screen")

    monkeypatch.setattr(server.limiter, "is_internal", lambda request: False)
    for req in (ask, server.AskRequest(question="Q?", context_title="Segment on screen")):
        try:
            server._trusted_context(req, _request([]))
        except HTTPException as exc:
            assert exc.status_code == 403
            assert "context, context_title, view, dialog, history, summary and recalled_turn require" in exc.detail
        else:
            raise AssertionError("browser-supplied context_title was accepted")

    monkeypatch.setattr(server.limiter, "is_internal", lambda request: True)
    assert server._trusted_context(ask, _request([(b"x-internal-auth", b"test-secret")])) == (
        ["Members: 0"],
        None,
        None,
        "Segment on screen",
        None,
    )


def test_chat_history_is_accepted_only_from_a_trusted_caller(monkeypatch):
    monkeypatch.setattr(server, "INTERNAL_API_SECRET", "test-secret")
    ask = server.AskRequest(question="it is data sources", history=[{"role": "assistant", "text": "x" * 900, "clarify": True}])

    monkeypatch.setattr(server.limiter, "is_internal", lambda request: False)
    try:
        server._trusted_context(ask, _request([]))
    except HTTPException as exc:
        assert exc.status_code == 403
    else:
        raise AssertionError("browser-supplied history was accepted")

    monkeypatch.setattr(server.limiter, "is_internal", lambda request: True)
    _, _, _, _, history = server._trusted_context(ask, _request([(b"x-internal-auth", b"test-secret")]))
    assert history == [{"role": "assistant", "text": "x" * 900, "clarify": True}]  # long stored answers are not rejected


def test_ask_passes_page_context_fields_to_the_query(monkeypatch):
    monkeypatch.setattr(server, "INTERNAL_API_SECRET", "test-secret")
    monkeypatch.setattr(server.limiter, "is_internal", lambda request: True)
    monkeypatch.setattr(server.limiter, "enforce", lambda request: _noop())
    seen = {}

    def fake_query(question, top_n, top_k, page, context, view, dialog, context_title, history, summary, recalled_turn, prefixes, intent):
        seen.update(
            prefixes=prefixes,
            intent=intent,
            question=question,
            page=page,
            context=context,
            view=view,
            dialog=dialog,
            context_title=context_title,
            history=history,
            summary=summary,
            recalled_turn=recalled_turn,
        )
        return {"sources": []}

    monkeypatch.setattr(server, "_query_sync", fake_query)

    import asyncio

    req = server.AskRequest(
        question="What does this tab show?",
        page="/segments/:id",
        context=["Members: 0"],
        context_title="Segment on screen",
        view="Agent Workflow",
        dialog="Add Data Source",
        history=[{"role": "user", "text": "hi"}, {"role": "assistant", "text": "hello"}],
        summary="The user said hi.",
        recalled_turn={"number": 2, "question": "What is a campaign?", "answer": "A campaign sends one message."},
    )
    asyncio.run(server.ask(req, _request([(b"x-internal-auth", b"test-secret")])))

    assert seen == {
        "prefixes": ("pages/", "data-sources/"),
        "intent": True,
        "question": "What does this tab show?",
        "page": "/segments/:id",
        "context": ["Members: 0"],
        "view": "Agent Workflow",
        "dialog": "Add Data Source",
        "context_title": "Segment on screen",
        "history": [{"role": "user", "text": "hi", "clarify": False}, {"role": "assistant", "text": "hello", "clarify": False}],
        "summary": "The user said hi.",
        "recalled_turn": {"number": 2, "question": "What is a campaign?", "answer": "A campaign sends one message."},
    }


def test_public_ask_searches_everything_but_playbooks_and_skips_the_intent_step(monkeypatch):
    monkeypatch.setattr(server, "INTERNAL_API_SECRET", "test-secret")
    monkeypatch.setattr(server.limiter, "is_internal", lambda request: False)
    monkeypatch.setattr(server.limiter, "enforce", lambda request: _noop())
    seen = {}
    monkeypatch.setattr(server, "_query_sync", lambda *a: seen.update(args=a) or {"sources": []})

    import asyncio

    asyncio.run(server.ask(server.AskRequest(question="How is the CDP built?"), _request([])))

    assert seen["args"][-2:] == (None, False)  # prefixes, intent


async def _noop():
    return None


def test_ask_request_limits_page_context_title_view_and_dialog_size():
    for bad in (
        {"page": "x" * 121},
        {"context": ["x"] * 41},
        {"context_title": "x" * 61},
        {"view": "x" * 61},
        {"dialog": "x" * 81},
        {"summary": "x" * 801},
        {"recalled_turn": {"number": 0, "question": "q", "answer": "a"}},
        {"recalled_turn": {"number": 2, "question": "", "answer": "a"}},
        {"recalled_turn": {"number": 2, "question": "q" * 2001, "answer": "a"}},
    ):
        try:
            server.AskRequest(question="Q?", **bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad.keys()}")


def test_playbook_ask_is_fixed_to_the_playbook_scope_and_takes_nothing_else(monkeypatch):
    limits = []

    async def fake_enforce(request, limit=None, scope="client"):
        limits.append((limit, scope))

    monkeypatch.setattr(server.limiter, "enforce", fake_enforce)
    seen = {}

    def fake_query(*args, **kwargs):
        seen.update(args=args, kwargs=kwargs)
        return {"sources": []}

    monkeypatch.setattr(server, "_query_sync", fake_query)

    import asyncio

    asyncio.run(server.playbook_ask(server.PlaybookAskRequest(question="Segment là gì?"), _request([])))

    assert limits == [(server.PLAYBOOK_RATE_MAX, "playbook")]  # its own budget and counter
    assert seen["kwargs"] == {"prefixes": ("playbooks/",)}
    assert seen["args"][0] == "Segment là gì?"
    # page/context/history are not part of the public playbook request at all
    assert set(server.PlaybookAskRequest.model_fields) == {"question"}
