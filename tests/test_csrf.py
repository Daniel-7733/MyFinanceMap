from flask import Flask
from html.parser import HTMLParser

from app.models import User, db
from app.core.security import hash_password


# ----------------------- Helper ----------------------- #
class CsrfTokenParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.token: str | None = None

    def handle_starttag(self, tag: str, attrs: list) -> None:
        attributes = dict(attrs)

        if tag == "input" and attributes.get("name") == "csrf_token":
            self.token = attributes.get("value")



# ----------------------------------------------------- #





def test_login_post_without_csrf_token_is_rejected(app: Flask) -> None:
    """
    Here’s what this function checks:

    POST to login without a token
             ↓
    CSRF protection rejects the request
             ↓
    HTTP response: 400
    :param app: Flask application
    :return: None
    """
    client = app.test_client()

    response = client.post(
        "/auth/login",
        data={
            "email": "test@example.com",
            "password": "test-password",
        },
    )

    assert response.status_code == 400




def test_login_post_with_valid_csrf_token_reaches_login(app: Flask) -> None:
    client = app.test_client()

    # Load the form so the client receives its session and CSRF token.
    response = client.get("/auth/login")
    assert response.status_code == 200

    parser = CsrfTokenParser()
    parser.feed(response.get_data(as_text=True))

    assert parser.token  # The rendered form must contain a nonempty token.

    # Submit with the same client that loaded the form.
    response = client.post(
        "/auth/login",
        data={
            "csrf_token": parser.token,
            "email": "nobody@example.com",
            "password": "incorrect-password",
        },
    )

    assert response.status_code == 200
    assert b"Invalid email or password" in response.data



def test_login_rejects_csrf_token_from_another_session(app: Flask) -> None:
    client_a = app.test_client()
    client_b = app.test_client()

    response = client_a.get("/auth/login")
    assert response.status_code == 200

    parser = CsrfTokenParser()
    parser.feed(response.get_data(as_text=True))
    assert parser.token

    # Give B its own session and CSRF token.
    response_b = client_b.get("/auth/login")
    assert response_b.status_code == 200

    # Submit A's token with B's session.
    response = client_b.post(
        "/auth/login",
        data={
            "csrf_token": parser.token,
            "email": "nobody@example.com",
            "password": "incorrect-password",
        },
    )

    assert response.status_code == 400




def test_login_with_valid_credentials_and_csrf_token_succeeds(app: Flask) -> None:
    email = "nobody@example.com"
    password = "hash_password"
    user_hash_password = hash_password(password)
    user = User(
            username="TestUser",
            email=email,
            password_hash=user_hash_password,
            home_currency="USD",
            location="North",
        )

    with app.app_context():
        db.session.add(user)
        db.session.commit()
        user_id = user.id

    client = app.test_client()

    response = client.get("/auth/login")
    assert response.status_code == 200

    parser = CsrfTokenParser()
    parser.feed(response.get_data(as_text=True))
    assert parser.token

    response = client.post(
        "/auth/login",
        data={
            "csrf_token": parser.token,
            "email": email,
            "password": password,
        },
    )

    assert response.status_code == 302

    with client.session_transaction() as session:
        assert session.get("_user_id") == str(user_id)



def test_add_transaction_form_contains_csrf_token(app: Flask) -> None:
    email = "nobody@example.com"
    password = "hash_password"
    user_hash_password = hash_password(password)
    user = User(
            username="TestUser",
            email=email,
            password_hash=user_hash_password,
            home_currency="USD",
            location="North",
        )

    with app.app_context():
        db.session.add(user)
        db.session.commit()
        user_id = user.id

    client = app.test_client()

    response = client.get("/auth/login")
    assert response.status_code == 200

    parser = CsrfTokenParser()
    parser.feed(response.get_data(as_text=True))
    assert parser.token

    response = client.post(
        "/auth/login",
        data={
            "csrf_token": parser.token,
            "email": email,
            "password": password,
        },
    )

    assert response.status_code == 302

    with client.session_transaction() as session:
        assert session.get("_user_id") == str(user_id)


    # ----------- Transaction part --------------- #
    response_to_other_page = client.get("/transactions-add")
    assert response_to_other_page.status_code == 200

    parser = CsrfTokenParser()
    parser.feed(response_to_other_page.get_data(as_text=True))
    assert parser.token





























