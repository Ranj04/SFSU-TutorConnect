def test_send_message_rejects_self_missing_and_mismatched_postings(
    client,
    make_user,
    make_posting,
    auth_headers,
):
    sender = make_user("sender@sfsu.edu")
    tutor = make_user("tutor@sfsu.edu")
    other_tutor = make_user("other@sfsu.edu")
    posting = make_posting(tutor)
    headers = auth_headers(sender)

    self_message = client.post(
        "/api/messages",
        headers=headers,
        json={
            "recipient_user_id": sender.id,
            "posting_id": posting.id,
            "message_text": "Message to myself",
        },
    )
    missing = client.post(
        "/api/messages",
        headers=headers,
        json={
            "recipient_user_id": tutor.id,
            "posting_id": 999999,
            "message_text": "Missing posting",
        },
    )
    mismatch = client.post(
        "/api/messages",
        headers=headers,
        json={
            "recipient_user_id": other_tutor.id,
            "posting_id": posting.id,
            "message_text": "Wrong tutor",
        },
    )
    valid = client.post(
        "/api/messages",
        headers=headers,
        json={
            "recipient_user_id": tutor.id,
            "posting_id": posting.id,
            "message_text": "Please help with this course",
        },
    )

    assert self_message.status_code == 400
    assert missing.status_code == 404
    assert mismatch.status_code == 400
    assert valid.status_code == 201


def test_send_message_rejects_unapproved_postings(
    client,
    make_user,
    make_posting,
    auth_headers,
):
    sender = make_user("sender@sfsu.edu")
    tutor = make_user("tutor@sfsu.edu")
    pending = make_posting(tutor, status="pending", title="Secret pending")

    response = client.post(
        "/api/messages",
        headers=auth_headers(sender),
        json={
            "recipient_user_id": tutor.id,
            "posting_id": pending.id,
            "message_text": "Hello",
        },
    )

    assert response.status_code == 404
    assert "Secret pending" not in response.text


def test_review_requires_message_to_posting_owner(
    client,
    make_user,
    make_posting,
    make_message,
    auth_headers,
):
    student = make_user("student@sfsu.edu")
    tutor = make_user("tutor@sfsu.edu")
    wrong_recipient = make_user("wrong@sfsu.edu")
    posting = make_posting(tutor)
    make_message(student, wrong_recipient, posting)

    rejected = client.post(
        "/api/reviews",
        headers=auth_headers(student),
        json={"posting_id": posting.id, "rating": 5},
    )
    assert rejected.status_code == 400

    make_message(student, tutor, posting)
    accepted = client.post(
        "/api/reviews",
        headers=auth_headers(student),
        json={"posting_id": posting.id, "rating": 5},
    )
    assert accepted.status_code == 201
    assert accepted.json()["data"]["review_count"] == 1


def test_posting_owner_cannot_review_own_posting(
    client,
    make_user,
    make_posting,
    auth_headers,
):
    tutor = make_user("owner@sfsu.edu")
    posting = make_posting(tutor)

    response = client.post(
        "/api/reviews",
        headers=auth_headers(tutor),
        json={"posting_id": posting.id, "rating": 5},
    )

    assert response.status_code == 403


def test_profile_email_is_hidden_except_from_self_and_admin(
    client,
    make_user,
    auth_headers,
):
    owner = make_user("owner@sfsu.edu")
    other = make_user("other@sfsu.edu")
    admin = make_user("admin@sfsu.edu", is_admin=True)
    url = f"/api/auth/users/{owner.id}/profile"

    assert client.get(url).json()["user"]["email"] is None
    assert client.get(url, headers=auth_headers(other)).json()["user"]["email"] is None
    assert client.get(url, headers=auth_headers(owner)).json()["user"]["email"] == owner.email
    assert client.get(url, headers=auth_headers(admin)).json()["user"]["email"] == owner.email


def test_posting_list_visibility_status_alias_and_email_hiding(
    client,
    make_user,
    make_posting,
    auth_headers,
):
    owner = make_user("owner@sfsu.edu")
    other = make_user("other@sfsu.edu")
    admin = make_user("admin@sfsu.edu", is_admin=True)
    approved = make_posting(owner, status="approved", title="Approved")
    pending = make_posting(owner, status="pending", title="Pending")
    rejected = make_posting(owner, status="rejected", title="Rejected")

    anonymous = client.get("/api/postings").json()
    assert [item["id"] for item in anonymous] == [approved.id]
    assert anonymous[0]["user_email"] is None

    non_owner = client.get(
        f"/api/postings?user_id={owner.id}",
        headers=auth_headers(other),
    ).json()
    assert [item["id"] for item in non_owner] == [approved.id]
    assert non_owner[0]["user_email"] is None

    own_pending = client.get(
        f"/api/postings?user_id={owner.id}&status=pending",
        headers=auth_headers(owner),
    ).json()
    assert [item["id"] for item in own_pending] == [pending.id]
    assert own_pending[0]["user_email"] == owner.email

    all_for_admin = client.get(
        "/api/postings",
        headers=auth_headers(admin),
    ).json()
    assert {item["id"] for item in all_for_admin} == {
        approved.id,
        pending.id,
        rejected.id,
    }
    assert all(item["user_email"] == owner.email for item in all_for_admin)


def test_pending_posting_detail_is_hidden_except_from_owner_and_admin(
    client,
    make_user,
    make_posting,
    auth_headers,
):
    owner = make_user("owner@sfsu.edu")
    other = make_user("other@sfsu.edu")
    admin = make_user("admin@sfsu.edu", is_admin=True)
    pending = make_posting(owner, status="pending")
    url = f"/api/postings/{pending.id}"

    assert client.get(url).status_code == 404
    assert client.get(url, headers=auth_headers(other)).status_code == 404

    owner_response = client.get(url, headers=auth_headers(owner))
    admin_response = client.get(url, headers=auth_headers(admin))
    assert owner_response.status_code == 200
    assert owner_response.json()["user_email"] == owner.email
    assert admin_response.status_code == 200
    assert admin_response.json()["user_email"] == owner.email


def test_posting_creation_rejects_overlong_fields(
    client,
    make_user,
    course,
    auth_headers,
):
    owner = make_user("owner@sfsu.edu")
    base = {
        "course_id": course.id,
        "title": "Valid title",
        "description": "Valid description",
    }

    for field, value in (
        ("description", "x" * 5001),
        ("subjects", ["x" * 121]),
        ("availability", ["x" * 51]),
        ("availability_notes", "x" * 256),
    ):
        response = client.post(
            "/api/postings",
            headers=auth_headers(owner),
            json={**base, field: value},
        )
        assert response.status_code == 400, (field, response.text)


def test_posting_creation_bounds_combined_availability(
    client,
    make_user,
    course,
    auth_headers,
):
    owner = make_user("owner@sfsu.edu")
    response = client.post(
        "/api/postings",
        headers=auth_headers(owner),
        json={
            "course_id": course.id,
            "title": "Calculus help",
            "description": "I tutor calculus",
            "availability": ["x" * 50] * 6,
        },
    )

    assert response.status_code == 400
