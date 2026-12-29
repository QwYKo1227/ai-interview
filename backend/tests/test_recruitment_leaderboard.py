from datetime import datetime, timezone
from uuid import uuid4

import pytest

from app.models.models import PositionStatus, RecruitmentSettlement
from app.schemas.recruitment_performance import PerformanceOverview, PersonScore
from app.services.recruitment_leaderboard_service import build_leaderboard
from app.services.recruitment_performance_service import sync_position_slots


def make_person(
    name: str,
    rate: float | None,
    *,
    score: float = 10,
    onboarded_count: int = 0,
    task_points: float = 10,
) -> PersonScore:
    return PersonScore(
        user_id=uuid4(),
        name=name,
        email=f"{uuid4()}@example.com",
        hc_count=1,
        excluded_count=0,
        onboarded_count=onboarded_count,
        task_points=task_points,
        score=score,
        achievement_rate=rate,
        positions=[],
    )


def test_hr_can_view_minimal_leaderboard(client, db, auth_headers, test_user, test_position):
    # The requested historical quarter must contain the position and its HC.
    test_position.created_at = datetime(2026, 7, 1, tzinfo=timezone.utc)
    sync_position_slots(db, test_position, assigned_at=test_position.created_at)
    db.commit()
    response = client.get(
        "/api/recruitment-performance/leaderboard?period=2026-Q3",
        headers=auth_headers,
    )

    assert response.status_code == 200
    combined = client.get("/api/recruitment-performance/report?period=2026-Q3", headers=auth_headers)
    assert combined.json()["overview"] == client.get(
        "/api/recruitment-performance/me?period=2026-Q3", headers=auth_headers,
    ).json()
    assert combined.json()["leaderboard"] == response.json()
    assert response.json()["entries"] == [
        {
            "rank": 1,
            "name": test_user.full_name,
            "achievement_rate": 0.0,
            "is_current_user": True,
        }
    ]


@pytest.mark.parametrize("settled", [False, True])
def test_deleted_hr_leaves_ranking_but_keeps_history(
    client, db, admin_auth_headers, test_user, test_position, settled,
):
    test_position.created_at = datetime(2026, 7, 1, tzinfo=timezone.utc)
    sync_position_slots(db, test_position, assigned_at=test_position.created_at)
    test_position.status = PositionStatus.CLOSED
    db.commit()
    user_path = f"/api/auth/users/{test_user.id}"
    email = test_user.email
    overview = "/api/recruitment-performance/overview?period=2026-Q3"
    ranking = "/api/recruitment-performance/leaderboard?period=2026-Q3"
    snapshot = client.get(overview, headers=admin_auth_headers).json()
    combined = client.get("/api/recruitment-performance/report?period=2026-Q3", headers=admin_auth_headers)
    assert combined.json()["overview"] == snapshot
    assert combined.json()["leaderboard"] == client.get(ranking, headers=admin_auth_headers).json()
    if settled:
        snapshot.update(status="settled", settlement_version=1)
        db.add(RecruitmentSettlement(
            tenant_id=test_user.tenant_id, period="2026-Q3", version=1, snapshot=snapshot,
        ))
        db.commit()

    def entries():
        response = client.get(ranking, headers=admin_auth_headers)
        assert response.status_code == 200
        return response.json()["entries"]

    original = entries()
    assert len(original) == 1
    assert client.delete(user_path, headers=admin_auth_headers).status_code == 200
    assert entries() == []
    history = client.get(overview, headers=admin_auth_headers).json()
    assert history["people"][0]["user_id"] == snapshot["people"][0]["user_id"]
    assert client.post(user_path + "/restore", json={"email": email}, headers=admin_auth_headers).status_code == 200
    assert entries() == original


def test_interviewer_cannot_view_leaderboard(client, interviewer_auth_headers):
    response = client.get(
        "/api/recruitment-performance/leaderboard?period=2026-Q3",
        headers=interviewer_auth_headers,
    )

    assert response.status_code == 403


def test_leaderboard_uses_confirmed_tie_breakers_and_excludes_invalid_people():
    first = make_person("同名", 1.2, score=100, onboarded_count=1)
    second = make_person("同名", 1.2, score=90, onboarded_count=3)
    third = make_person("安琪", 1.2, score=90, onboarded_count=2)
    fourth = make_person("周明", 1.1, score=200, onboarded_count=5)
    no_rate = make_person("无达成率", None)
    no_task = make_person("无任务", 2.0, task_points=0)
    people = [fourth, no_rate, third, second, no_task, first]
    overview = PerformanceOverview(
        period="2026-Q3",
        as_of="2026-08-20",
        status="trial",
        people=people,
    )

    result = build_leaderboard(
        overview,
        current_user_id=third.user_id,
        eligible_user_ids={person.user_id for person in people},
    )

    assert [(entry.rank, entry.name, entry.achievement_rate) for entry in result.entries] == [
        (1, "同名", 1.2),
        (2, "同名", 1.2),
        (3, "安琪", 1.2),
        (4, "周明", 1.1),
    ]
    assert [entry.rank for entry in result.entries if entry.is_current_user] == [3]


def test_report_keeps_other_owners_details_private(
    client, db, test_admin, test_position, auth_headers, admin_auth_headers, interviewer_auth_headers,
):
    test_position.hiring_manager_id = test_admin.id
    test_position.created_at = datetime(2026, 7, 1, tzinfo=timezone.utc)
    sync_position_slots(db, test_position, assigned_at=test_position.created_at)
    db.commit()
    path = "/api/recruitment-performance/report?period=2026-Q3"
    admin = client.get(path, headers=admin_auth_headers).json()
    assert str(test_admin.id) in {person["user_id"] for person in admin["overview"]["people"]}
    hr = client.get(path, headers=auth_headers).json()
    assert hr["overview"]["people"] == []
    assert test_admin.email not in str(hr)
    assert str(test_position.id) not in str(hr)
    assert client.get(path, headers=interviewer_auth_headers).status_code == 403
