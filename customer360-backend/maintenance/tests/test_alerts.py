import logging
import urllib.error

import pytest

from maintenance import alerts

TOKEN = "123:SECRET-TOKEN"


class Smtp:
    ok = True
    sent = []

    def send(self, **kwargs):
        Smtp.sent.append(kwargs)
        return type("R", (), {"ok": Smtp.ok})()


class Response:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture
def net(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1, 2;3\n4")
    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    monkeypatch.setenv("ALERT_EMAIL_TO", "a@x.test, b@x.test")
    monkeypatch.setattr(alerts, "SMTPDispatchAdapter", Smtp)
    Smtp.ok, Smtp.sent = True, []
    state = {"fail": False, "bodies": []}

    def urlopen(request, timeout):
        assert timeout == 15
        if state["fail"]:
            raise urllib.error.HTTPError(request.full_url, 401, f"bad {request.full_url}", {}, None)
        state["bodies"].append(urllib.parse.parse_qs(request.data.decode()))
        return Response()

    monkeypatch.setattr(alerts.urllib.request, "urlopen", urlopen)
    return state


def test_all_recipients(net):
    assert alerts.send("warning", "t", "body") == {"telegram": "sent", "email": "sent"}
    assert [b["chat_id"][0] for b in net["bodies"]] == ["1", "2", "3", "4"]
    assert "parse_mode" not in net["bodies"][0]
    assert [m["to_email"] for m in Smtp.sent] == ["a@x.test", "b@x.test"]
    assert Smtp.sent[0]["html_body"] == ""


def test_long_text_is_cut(net):
    alerts.send("info", "t\nmore", "x" * 9000)
    assert len(net["bodies"][0]["text"][0]) == 4096
    assert "\n" not in Smtp.sent[0]["subject"]


def test_telegram_failure_does_not_stop_email_or_leak_token(net, caplog):
    net["fail"] = True
    caplog.set_level(logging.DEBUG)
    assert alerts.send("info", "t", "b") == {"telegram": "failed", "email": "sent"}
    assert "HTTPError status=401" in caplog.text
    assert "partly sent" in caplog.text
    assert TOKEN not in caplog.text


def test_email_failure_does_not_stop_telegram(net):
    Smtp.ok = False
    assert alerts.send("info", "t", "b") == {"telegram": "sent", "email": "failed"}


def test_both_failing_raises_without_token(net):
    net["fail"], Smtp.ok = True, False
    with pytest.raises(RuntimeError) as error:
        alerts.send("info", "t", "b")
    assert TOKEN not in str(error.value)
    assert error.value.__context__ is None


def test_not_configured_is_not_sent(net, monkeypatch):
    monkeypatch.delenv("TELEGRAM_CHAT_ID")
    assert alerts.send("info", "t", "b") == {"telegram": "not configured", "email": "sent"}
    monkeypatch.delenv("ALERT_EMAIL_TO")
    with pytest.raises(RuntimeError, match="not configured"):
        alerts.send("info", "t", "b")


def test_cli_fails_when_any_channel_fails(net):
    assert alerts.main(["--test"]) == 0
    assert "TEST" in Smtp.sent[0]["subject"]
    Smtp.ok = False
    assert alerts.main(["--test"]) == 1
