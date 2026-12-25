from decimal import Decimal

from flask import Flask
from html.parser import HTMLParser

from sqlalchemy import select

from app.models import User, db, Transaction
from app.core.security import hash_password
from app.services.accounts.account_service import create_account
from app.services.transfers.transfer_service import is_valid_idempotency_key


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



def test_add_transaction_with_valid_csrf_token_saves_record(app: Flask) -> None:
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

    response = client.post(
        "/transactions-add",
        data={
            "csrf_token": parser.token,
            "txn_type": "income",
            "amount": "500.00",
            "currency_code": "USD",
            "category": "salary",
            "method": "cash",
            "date_paid": "2026-01-15",
            "period_month": "2026-01",
            "note": "Test income",
        },
    )

    assert response.status_code == 302

    with app.app_context():
        transactions = db.session.scalars(
            select(Transaction).where(Transaction.user_id == user_id)
        ).all()

        assert len(transactions) == 1

        saved_transaction = transactions[0]

        assert saved_transaction.txn_type == "income"
        assert saved_transaction.amount == Decimal("500.00")
        assert saved_transaction.currency == "USD"
        assert saved_transaction.category == "salary"
        assert saved_transaction.note == "Test income"



def test_add_transaction_without_csrf_token_saves_nothing(app: Flask) -> None:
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

    response = client.post(
        "/transactions-add",
        data={
            "txn_type": "income",
            "amount": "500.00",
            "currency_code": "USD",
            "category": "salary",
            "method": "cash",
            "date_paid": "2026-01-15",
            "period_month": "2026-01",
            "note": "Test income",
        },
    )

    assert response.status_code == 400

    with app.app_context():
        transactions = db.session.scalars(
            select(Transaction).where(Transaction.user_id == user_id)
        ).all()

        assert len(transactions) == 0



class TransferFormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.idempotency_key: str | None = None
        self.current_select: str | None = None
        self.options: dict[str, list[str]] = {
            "from_account_id": [],
            "to_account_id": [],
        }

    def handle_starttag(self, tag: str, attrs: list) -> None:
        attributes = dict(attrs)

        if tag == "input" and attributes.get("name") == "idempotency_key":
            self.idempotency_key = attributes.get("value")

        if tag == "select":
            self.current_select = attributes.get("name")

        if tag == "option" and self.current_select in self.options:
            value = attributes.get("value")
            if value:  # Skip the empty "Choose an account" option.
                self.options[self.current_select].append(value)

    def handle_endtag(self, tag: str) -> None:
        if tag == "select":
            self.current_select = None



def test_transfer_form_displays_users_accounts(app: Flask) -> None:
    email = "nobody@example.com"
    password = "hash_password"

    with app.app_context():
        # Create the user who will sign in.
        user = User(
            username="TestUser",
            email=email,
            password_hash=hash_password(password),
            home_currency="USD",
            location="North",
        )
        db.session.add(user)
        db.session.commit()
        user_id = user.id

        # Create financial accounts for the signed-in user.
        checking = create_account(
            user_id=user_id,
            account_type="checking",
            currency="CAD",
            opening_balance=Decimal("0.00"),
        )
        savings = create_account(
            user_id=user_id,
            account_type="savings",
            currency="CAD",
            opening_balance=Decimal("0.00"),
        )

        checking_id = checking.id
        savings_id = savings.id

        # Create another user and an account that must not appear.
        other_user = User(
            username="OtherUser",
            email="other@example.com",
            password_hash="test-hash",
            home_currency="USD",
            location="South",
        )
        db.session.add(other_user)
        db.session.commit()

        other_account = create_account(
            user_id=other_user.id,
            account_type="checking",
            currency="CAD",
            opening_balance=Decimal("0.00"),
        )
        other_account_id = other_account.id

    # Load the login form and obtain its CSRF token.
    client = app.test_client()

    response = client.get("/auth/login")
    assert response.status_code == 200

    csrf_parser = CsrfTokenParser()
    csrf_parser.feed(response.get_data(as_text=True))
    assert csrf_parser.token

    # Log in as the first user.
    response = client.post(
        "/auth/login",
        data={
            "csrf_token": csrf_parser.token,
            "email": email,
            "password": password,
        },
    )
    assert response.status_code == 302

    with client.session_transaction() as session:
        assert session.get("_user_id") == str(user_id)

    # Load the transfer form.
    response = client.get("/transfers/new")
    assert response.status_code == 200

    html = response.get_data(as_text=True)

    # Check the form has a CSRF token.
    csrf_parser = CsrfTokenParser()
    csrf_parser.feed(html)
    assert csrf_parser.token

    # Inspect the idempotency key and account selectors.
    form_parser = TransferFormParser()
    form_parser.feed(html)

    assert form_parser.idempotency_key
    assert is_valid_idempotency_key(form_parser.idempotency_key)

    expected_ids = {str(checking_id), str(savings_id)}

    assert set(form_parser.options["from_account_id"]) == expected_ids
    assert set(form_parser.options["to_account_id"]) == expected_ids

    # The other user's account existed before the page was loaded.
    assert str(other_account_id) not in form_parser.options["from_account_id"]
    assert str(other_account_id) not in form_parser.options["to_account_id"]












