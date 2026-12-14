from app.models.models import PositionStatus, User


def test_delete_hr_with_history(client, db, test_user, test_position, admin_auth_headers, auth_headers):
    user_id, email = test_user.id, test_user.email
    test_position.status = PositionStatus.CLOSED
    db.commit()
    db.connection().exec_driver_sql("PRAGMA foreign_keys=ON")
    try:
        response = client.delete(f"/api/auth/users/{user_id}", headers=admin_auth_headers)
        assert response.status_code == 200, response.text
        for path in ("/api/auth/users", "/api/auth/interviewers"):
            listing = client.get(path, headers=admin_auth_headers)
            assert listing.status_code == 200
            assert all(row["id"] != str(user_id) for row in listing.json())
        db.expire_all()
        assert test_position.hiring_manager.id == user_id
        assert not test_position.hiring_manager.is_active
        assert db.query(User).filter_by(email=email).first() is None
        assert client.get("/api/auth/me", headers=auth_headers).status_code == 401
        assert client.put(f"/api/auth/users/{user_id}/status", headers=admin_auth_headers).status_code == 404
    finally:
        db.rollback()
        db.connection().exec_driver_sql("PRAGMA foreign_keys=OFF")


def test_delete_requires_handover(client, test_position, test_user, admin_auth_headers):
    response = client.delete(f"/api/auth/users/{test_user.id}", headers=admin_auth_headers)
    assert response.status_code == 409
    assert "转交" in response.json()["detail"]


def test_delete_without_history(client, test_user, admin_auth_headers):
    response = client.delete(f"/api/auth/users/{test_user.id}", headers=admin_auth_headers)
    assert response.status_code == 200


def test_restore_preserves_history_and_requires_activation(
    client, db, test_user, test_position, admin_auth_headers, auth_headers
):
    test_position.status = PositionStatus.CLOSED
    db.commit()
    email, uid = test_user.email, str(test_user.id)
    path = f"/api/auth/users/{uid}"
    assert client.delete(path, headers=admin_auth_headers).status_code == 200
    recycle = "/api/auth/users/recycle-bin"
    rows = client.get(recycle, headers=admin_auth_headers).json()
    assert len(rows) == 1
    assert rows[0]["deleted_email"] == email and rows[0]["deleted_at"]
    assert "hashed_password" not in rows[0]
    restored = client.post(path + "/restore", json={"email": email}, headers=admin_auth_headers)
    assert restored.status_code == 200
    assert restored.json()["id"] == uid and restored.json()["is_active"] is False
    assert client.get(recycle, headers=admin_auth_headers).json() == []
    assert client.post(path + "/restore", json={"email": email}, headers=admin_auth_headers).status_code == 404
    assert client.put(path + "/status", headers=admin_auth_headers).json()["is_active"]
    assert client.get("/api/auth/me", headers=auth_headers).status_code == 401
    db.expire_all()
    assert test_position.hiring_manager.email == email


def test_restore_email_conflict(client, test_user, test_admin, admin_auth_headers):
    path = f"/api/auth/users/{test_user.id}"
    assert client.delete(path, headers=admin_auth_headers).status_code == 200
    conflict = client.post(path + "/restore", json={"email": test_admin.email.upper()}, headers=admin_auth_headers)
    assert conflict.status_code == 409
    restored = client.post(path + "/restore", json={"email": "new@example.com"}, headers=admin_auth_headers)
    assert restored.json()["email"] == "new@example.com"


def test_recycle_bin_is_admin_and_tenant_scoped(client, db, tenant_b, auth_headers, admin_auth_headers):
    from datetime import datetime, timezone

    other = User(tenant_id=tenant_b.id, email="deleted@example.com", hashed_password="unused",
                 deleted_at=datetime.now(timezone.utc), is_active=False)
    db.add(other)
    db.commit()
    recycle = "/api/auth/users/recycle-bin"
    restore = f"/api/auth/users/{other.id}/restore"
    payload = {"email": "other@example.com"}
    assert client.get(recycle, headers=auth_headers).status_code == 403
    assert client.post(restore, json=payload, headers=auth_headers).status_code == 403
    assert client.get(recycle, headers=admin_auth_headers).json() == []
    assert client.post(restore, json=payload, headers=admin_auth_headers).status_code == 404
