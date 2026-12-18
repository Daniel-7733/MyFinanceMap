from flask import Flask
from html.parser import HTMLParser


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



