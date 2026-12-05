"""Judge event publisher tests."""

from app.judge.events import JudgeEvents, channel_for


class FakeRedis:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    async def publish(self, channel, payload):
        if self.fail:
            raise RuntimeError("redis down")
        self.calls.append((channel, payload))

    async def aclose(self):
        return None


def test_channel_is_stable():
    assert channel_for("abc") == "codeatlas:judge:abc"


async def test_publish_uses_channel_and_json(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr("app.judge.events.redis.from_url", lambda *args, **kwargs: fake)
    events = JudgeEvents()
    await events.publish("abc", "case", {"status": 1})
    assert fake.calls[0][0] == "codeatlas:judge:abc"
    assert '"event": "case"' in fake.calls[0][1]
    await events.close()


async def test_publish_failure_is_swallowed(monkeypatch):
    monkeypatch.setattr(
        "app.judge.events.redis.from_url", lambda *args, **kwargs: FakeRedis(fail=True)
    )
    events = JudgeEvents()
    await events.publish("abc", "case", {"status": 1})
    await events.close()
