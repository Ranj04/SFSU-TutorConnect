from app.services.tokens import create_access_token, verify_access_token


def test_token_create_verify_and_reject_invalid_tokens():
    token = create_access_token(42)

    assert verify_access_token(token) == 42
    assert verify_access_token(f"{token}tampered") is None
    assert verify_access_token(create_access_token(42, expires_in=-1)) is None


def test_required_auth_rejects_missing_and_bad_tokens(client):
    missing = client.get("/api/messages/conversations")
    bad = client.get(
        "/api/messages/conversations",
        headers={"Authorization": "Bearer invalid"},
    )

    assert missing.status_code == 401
    assert bad.status_code == 401


def test_optional_auth_treats_a_bad_token_as_anonymous(
    client,
    make_user,
    make_posting,
):
    owner = make_user("owner@sfsu.edu")
    approved = make_posting(owner, status="approved", title="Approved")
    make_posting(owner, status="pending", title="Pending")

    response = client.get(
        "/api/postings",
        params={"user_id": owner.id},
        headers={"Authorization": "Bearer invalid"},
    )

    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [approved.id]
    assert response.json()[0]["user_email"] is None


def test_register_and_login_normalize_uppercase_email(client):
    registration = client.post(
        "/api/auth/register",
        json={
            "email": "  Student@SFSU.EDU  ",
            "password": "password123",
            "first_name": "Student",
            "last_name": "One",
            "major": "Computer Science",
        },
    )

    assert registration.status_code == 201
    assert registration.json()["user"]["email"] == "student@sfsu.edu"

    login = client.post(
        "/api/auth/login",
        json={"email": " STUDENT@SFSU.EDU ", "password": "password123"},
    )
    assert login.status_code == 200
    assert login.json()["user"]["email"] == "student@sfsu.edu"


def test_registration_rejects_non_sfsu_email(client):
    response = client.post(
        "/api/auth/register",
        json={
            "email": "student@example.com",
            "password": "password123",
            "first_name": "Student",
            "last_name": "One",
        },
    )

    assert response.status_code == 400


def test_profile_photo_accepts_only_empty_data_image_or_https(
    client,
    make_user,
    auth_headers,
):
    user = make_user("photo@sfsu.edu")
    headers = auth_headers(user)

    for value in (
        "",
        "https://images.example.test/photo.png",
        "data:image/png;base64,AAAA",
        "data:image/jpeg;base64,AAAA",
        "data:image/webp;base64,AAAA",
        "data:image/gif;base64,AAAA",
    ):
        response = client.patch(
            f"/api/auth/users/{user.id}/profile-photo",
            headers=headers,
            json={"profile_photo_url": value},
        )
        assert response.status_code == 200, (value, response.text)

    for value in (
        "javascript:alert(1)",
        "http://images.example.test/photo.png",
        "data:image/svg+xml;base64,AAAA",
        "data:image/png;base64,not valid!",
        "relative/photo.png",
    ):
        response = client.patch(
            f"/api/auth/users/{user.id}/profile-photo",
            headers=headers,
            json={"profile_photo_url": value},
        )
        assert response.status_code == 400, (value, response.text)


def test_profile_and_tutor_input_lengths_are_bounded(
    client,
    make_user,
    auth_headers,
):
    user = make_user("limits@sfsu.edu")
    headers = auth_headers(user)

    major = client.patch(
        f"/api/auth/users/{user.id}/profile",
        headers=headers,
        json={"major": "x" * 101},
    )
    tutoring_format = client.patch(
        f"/api/auth/users/{user.id}/tutor-profile",
        headers=headers,
        json={"tutoring_format": "phone"},
    )

    assert major.status_code == 400
    assert tutoring_format.status_code == 400
