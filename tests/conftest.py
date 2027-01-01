import pytest

from mixtape.config import Config
from mixtape.db import Database


@pytest.fixture
def cfg():
    return Config.model_validate(
        {
            "database": ":memory:",
            "playlists": [
                {"slug": "mixes", "name": "Mixes", "channels": ["C1", "C2"]},
                {"slug": "other", "name": "Other", "channels": ["C3"]},
            ],
            "worker": {"token": "secret-token"},
        }
    )


@pytest.fixture
def db():
    d = Database(":memory:")
    yield d
    d.close()


class FakeSlack:
    def __init__(self):
        self.reactions = []

    def users_info(self, *, user):
        return {"user": {"name": user.lower(), "profile": {"display_name": f"DJ {user}"}}}

    def chat_getPermalink(self, *, channel, message_ts):
        return {"permalink": f"https://slack.example/{channel}/p{message_ts.replace('.', '')}"}

    def reactions_add(self, *, channel, timestamp, name):
        self.reactions.append((channel, timestamp, name))


@pytest.fixture
def slack():
    return FakeSlack()
