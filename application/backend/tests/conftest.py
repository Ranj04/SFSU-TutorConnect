import os

import pytest
from sqlalchemy import BigInteger, create_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


os.environ["DATABASE_URL"] = "sqlite+pysqlite://"
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["API_ENV"] = "test"


@compiles(BigInteger, "sqlite")
def compile_big_integer_as_integer(element, compiler, **kwargs):
    """Give BigInteger primary keys SQLite's INTEGER autoincrement behavior."""
    return "INTEGER"


from app.db.database import Base, get_db  # noqa: E402
from app.db.models import Course, Message, Posting, Subject, User  # noqa: E402
from app.main import app  # noqa: E402
from app.routes.auth import login_limiter, register_limiter  # noqa: E402
from app.services.auth import hash_password  # noqa: E402
from app.services.tokens import create_access_token  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402


test_engine = create_engine(
    "sqlite+pysqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=test_engine,
)


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


app.dependency_overrides[get_db] = override_get_db


@pytest.fixture(autouse=True)
def reset_database():
    Base.metadata.drop_all(bind=test_engine)
    Base.metadata.create_all(bind=test_engine)
    login_limiter._hits.clear()
    register_limiter._hits.clear()
    yield


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def db():
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def make_user(db):
    def factory(
        email,
        *,
        first_name="Test",
        last_name="User",
        is_admin=False,
    ):
        user = User(
            email=email,
            password_hash=hash_password("password123"),
            first_name=first_name,
            last_name=last_name,
            account_status="active",
            is_admin=is_admin,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user

    return factory


@pytest.fixture
def course(db):
    subject = Subject(name="Computer Science", slug="computer-science")
    db.add(subject)
    db.flush()
    course_value = Course(
        department="CSC",
        course_number="648",
        title="Software Engineering",
        subject_id=subject.id,
    )
    db.add(course_value)
    db.commit()
    db.refresh(course_value)
    return course_value


@pytest.fixture
def make_posting(db, course):
    def factory(owner, *, status="approved", title="Tutor listing"):
        posting = Posting(
            user_id=owner.id,
            course_id=course.id,
            title=title,
            description="Experienced tutor",
            status=status,
            review_count=0,
        )
        db.add(posting)
        db.commit()
        db.refresh(posting)
        return posting

    return factory


@pytest.fixture
def make_message(db):
    def factory(sender, recipient, posting):
        message = Message(
            sender_user_id=sender.id,
            recipient_user_id=recipient.id,
            posting_id=posting.id,
            posting_title_snapshot=posting.title,
            message_text="I would like tutoring help.",
            contact_info=sender.email,
        )
        db.add(message)
        db.commit()
        db.refresh(message)
        return message

    return factory


@pytest.fixture
def auth_headers():
    def factory(user):
        return {"Authorization": f"Bearer {create_access_token(user.id)}"}

    return factory
