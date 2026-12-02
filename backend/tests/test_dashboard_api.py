"""仪表盘 API 测试：今日会话数、最近会话列表与数据隔离（仅统计本人）。"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.models import Conversation
from app.routers.dashboard import beijing_day_utc_bounds

pytestmark = pytest.mark.integration


def _seed_conversation(user_id, title, created_at, updated_at):
    return Conversation(
        id=uuid.uuid4(),
        user_id=user_id,
        title=title,
        mode="normal",
        created_at=created_at,
        updated_at=updated_at,
    )


async def test_dashboard_empty_state(client, session, user):
    """没有任何会话时返回空态：今日计数 0、最近列表为空、latest 为 null。"""
    response = await client.get("/api/v1/dashboard", headers=user.headers)

    assert response.status_code == 200
    body = response.json()
    assert body["today_conversation_count"] == 0
    assert body["recent_conversations"] == []
    assert body["latest_conversation"] is None


async def test_dashboard_counts_today_and_orders_recent(client, session, user):
    """只统计北京时间“今天”创建的会话，最近列表按 updated_at 倒序并给出 latest。"""
    day_start, _day_end = beijing_day_utc_bounds(datetime.now(UTC))
    base = day_start + timedelta(minutes=1)

    older_today = _seed_conversation(
        user.id, "今天较早", base, base + timedelta(minutes=1)
    )
    newer_today = _seed_conversation(
        user.id, "今天较新", base + timedelta(minutes=2), base + timedelta(minutes=3)
    )
    yesterday = _seed_conversation(
        user.id,
        "昨天创建",
        day_start - timedelta(minutes=5),
        day_start - timedelta(minutes=4),
    )
    session.add_all([older_today, newer_today, yesterday])
    await session.commit()

    response = await client.get("/api/v1/dashboard", headers=user.headers)

    assert response.status_code == 200
    body = response.json()
    # 昨天创建的会话不计入今日计数，但出现在最近列表里。
    assert body["today_conversation_count"] == 2
    assert [item["id"] for item in body["recent_conversations"]] == [
        str(newer_today.id),
        str(older_today.id),
        str(yesterday.id),
    ]
    assert body["latest_conversation"]["id"] == str(newer_today.id)
    assert body["latest_conversation"]["title"] == "今天较新"


async def test_dashboard_excludes_other_users_data(client, session, user, other_user):
    """仪表盘只统计当前令牌用户的数据，另一个用户的会话不参与计数或最近列表。"""
    day_start, _day_end = beijing_day_utc_bounds(datetime.now(UTC))
    moment = day_start + timedelta(minutes=2)

    mine = _seed_conversation(user.id, "我的会话", moment, moment)
    theirs_one = _seed_conversation(
        other_user.id, "他人会话一", moment, moment + timedelta(minutes=1)
    )
    theirs_two = _seed_conversation(
        other_user.id, "他人会话二", moment, moment + timedelta(minutes=2)
    )
    session.add_all([mine, theirs_one, theirs_two])
    await session.commit()

    my_dashboard = await client.get("/api/v1/dashboard", headers=user.headers)
    assert my_dashboard.status_code == 200
    my_body = my_dashboard.json()
    assert my_body["today_conversation_count"] == 1
    assert [item["id"] for item in my_body["recent_conversations"]] == [str(mine.id)]
    assert my_body["latest_conversation"]["id"] == str(mine.id)

    their_dashboard = await client.get("/api/v1/dashboard", headers=other_user.headers)
    their_body = their_dashboard.json()
    assert their_body["today_conversation_count"] == 2
    assert {item["id"] for item in their_body["recent_conversations"]} == {
        str(theirs_one.id),
        str(theirs_two.id),
    }
    assert their_body["latest_conversation"]["id"] == str(theirs_two.id)


async def test_dashboard_limits_recent_to_five(client, session, user):
    """最近会话最多返回 5 条，但今日计数仍统计全部 7 条。"""
    day_start, _day_end = beijing_day_utc_bounds(datetime.now(UTC))

    rows = [
        _seed_conversation(
            user.id,
            f"会话 {index}",
            day_start + timedelta(minutes=index),
            day_start + timedelta(minutes=index),
        )
        for index in range(1, 8)
    ]
    session.add_all(rows)
    await session.commit()

    response = await client.get("/api/v1/dashboard", headers=user.headers)

    assert response.status_code == 200
    body = response.json()
    assert body["today_conversation_count"] == 7
    assert len(body["recent_conversations"]) == 5
    assert [item["id"] for item in body["recent_conversations"]] == [
        str(row.id) for row in reversed(rows[-5:])
    ]
    assert body["latest_conversation"]["id"] == str(rows[-1].id)


async def test_dashboard_requires_authentication(client):
    """未登录访问仪表盘返回 401。"""
    response = await client.get("/api/v1/dashboard")

    assert response.status_code == 401
