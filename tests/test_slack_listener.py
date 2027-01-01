import time

from slack_bolt.request import BoltRequest
from slack_sdk import WebClient
from slack_sdk.web import SlackResponse

from mixtape.ingest import Ingestor
from mixtape.slack_listener import build_app


def event_body(channel, text, ts="1700000000.000100"):
    return {
        "type": "event_callback",
        "team_id": "T1",
        "api_app_id": "A1",
        "event_id": "Ev1",
        "event_time": 1700000000,
        "event": {"type": "message", "channel": channel, "user": "U1", "text": text, "ts": ts, "channel_type": "channel"},
    }


def fake_auth_test(self, **kwargs):
    data = {"ok": True, "team_id": "T1", "user_id": "UBOT", "bot_id": "BBOT", "user": "mixtape"}
    return SlackResponse(client=self, http_verb="POST", api_url="auth.test", req_args={}, data=data, headers={}, status_code=200)


def test_bolt_message_event_reaches_ingestor(cfg, db, slack, monkeypatch):
    monkeypatch.setattr(WebClient, "auth_test", fake_auth_test)
    cfg.slack.bot_token = "xoxb-test"
    ingestor = Ingestor(cfg, db, slack, lambda url, source: {"title": "T"})
    app, _ = build_app(cfg, db, verify_token=False, ingestor=ingestor)

    for channel in ("C1", "C9"):  # C9 is not watched
        resp = app.dispatch(BoltRequest(body=event_body(channel, "<https://youtu.be/abcdefghijk>"), mode="socket_mode"))
        assert resp.status == 200

    for _ in range(50):  # ingestion runs on a background pool
        if db.list_items("mixes"):
            break
        time.sleep(0.05)
    [item] = db.list_items("mixes")
    assert item["canonical_url"] == "https://www.youtube.com/watch?v=abcdefghijk"
    assert item["channel_id"] == "C1"
    assert slack.reactions == [("C1", "1700000000.000100", "headphones")]
