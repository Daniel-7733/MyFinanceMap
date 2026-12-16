from decimal import Decimal
import pytest
from flask import Flask, session
from sqlalchemy import select, event, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session
from app.models import User, Account, Transfer, Transaction, db
from app.services.accounts.account_service import create_account
from app.services.transfers.transfer_service import transfer_money, is_valid_idempotency_key, \
    is_duplicate_idempotency_key_error
from threading import Thread, Barrier, local



def test_successful_transfer_between_accounts(app: Flask, user: User) -> None:
    with app.app_context():

        # Step 1: Create two real Accounts.
        checking = create_account(
            user_id=user.id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("10000.00"),
        )

        savings = create_account(
            user_id=user.id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("2000.00"),
        )

        checking_id = checking.id
        savings_id = savings.id

        # Step 2: Execute the transfer.
        transfer_money(
            user_id=user.id,
            from_account_id=checking_id,
            to_account_id=savings_id,
            amount=Decimal("3000.00"),
            reason="Saving Money",
            idempotency_key="transfer-test-1",
        )

        # Step 3: Expire cached ORM state.
        db.session.expire_all()

        saved_checking = db.session.get(Account, checking_id)
        saved_savings = db.session.get(Account, savings_id)

        assert saved_checking is not None
        assert saved_savings is not None

        # Step 4: Verify balances.
        assert saved_checking.balance == Decimal("7000.00")
        assert saved_savings.balance == Decimal("5000.00")

        # Step 5: Verify conservation of money.
        assert (
            saved_checking.balance + saved_savings.balance
            == Decimal("12000.00")
        )

        # Step 6: Verify the transfer history.
        transfers = db.session.scalars(
            select(Transfer).where(Transfer.user_id == user.id)
        ).all()

        assert len(transfers) == 1

        saved_transfer = transfers[0]

        assert saved_transfer.from_account_id == checking_id
        assert saved_transfer.to_account_id == savings_id
        assert saved_transfer.amount == Decimal("3000.00")
        assert saved_transfer.currency == "TRY"
        assert saved_transfer.reason == "Saving Money"
        assert saved_transfer.idempotency_key == "transfer-test-1"

        # Step 7: Transfers must not create income/expense records.
        transactions = db.session.scalars(
            select(Transaction).where(Transaction.user_id == user.id)
        ).all()

        assert len(transactions) == 0



def test_transfer_rejects_insufficient_funds(app: Flask, user: User) -> None:
    with app.app_context():
        checking = create_account(
            user_id=user.id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("1000.00"),
        )

        savings = create_account(
            user_id=user.id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("500.00"),
        )

        # Your task:
        # 1. Attempt to transfer 1500 TRY.
        # 2. Assert that ValueError is raised.
        with pytest.raises(ValueError, match=r"^Insufficient funds\.$"):
            transfer_money(
                user.id,
                checking.id,
                savings.id,
                Decimal("1500.00"),
                idempotency_key = "transfer-test-1",
            )
        # 3. Reload both Accounts from the database.
        db.session.expire_all()
        # 4. Verify that their balances are unchanged.
        assert checking.balance == Decimal("1000.00")
        assert savings.balance == Decimal("500.00")
        # 5. Verify that no Transfer record was created.
        transfers = db.session.scalars(
            select(Transfer).where(
                Transfer.user_id == user.id
            )
        ).all()

        assert len(transfers) == 0



def test_invalid_currency(app: Flask, user: User) -> None:
    with app.app_context():
        checking = create_account(
            user_id=user.id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
        )

        savings = create_account(
            user_id=user.id,
            account_type="savings",
            currency="CAD",
            opening_balance=Decimal("100.00"),
        )

        with pytest.raises(ValueError, match=r"^Currencies are different\.$"):
            transfer_money(
                user.id,
                checking.id,
                savings.id,
                Decimal("1000.00"),
                idempotency_key = "transfer-test-1",
            )

        db.session.expire_all()

        assert checking.balance == Decimal("5000.00")
        assert savings.balance == Decimal("100.00")

        transfers = db.session.scalars(
            select(Transfer)
            .where(
                Transfer.user_id == user.id
            )
        ).all()

        assert len(transfers) == 0



def test_transfer_rejects_account_owned_by_another_user(app: Flask, user: User) -> None:
    with app.app_context():

        # Create another user.
        other_user = User(
            username="other_user",
            email="other@example.com",
            password_hash="test-hash",
            home_currency="TRY",
            location="Test",
        )

        db.session.add(other_user)
        db.session.commit()

        # Checking belongs to our original user.
        checking = create_account(
            user_id=user.id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("1000.00"),
        )

        # Savings belongs to the other user.
        savings = create_account(
            user_id=other_user.id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("500.00"),
        )

        # Original user attempts to transfer into another user's Account.
        with pytest.raises(LookupError, match=r"^Account does not exist or does not belong to user\.$"):
            transfer_money(
                user.id,
                checking.id,
                savings.id,
                Decimal("1000.00"),
                idempotency_key="transfer-test-1",
            )

        # Reload Account balances.
        db.session.expire_all()

        # Neither balance should change.
        assert checking.balance == Decimal("1000.00")
        assert savings.balance == Decimal("500.00")

        # No Transfer record should exist.
        transfers = db.session.scalars(
            select(Transfer)
        ).all()

        assert len(transfers) == 0



def test_transfer_rejects_same_account(app: Flask, user: User) -> None:
    with app.app_context():
        checking = create_account(
            user_id=user.id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("1000.00"),
        )

        with pytest.raises(ValueError, match=r"^Account IDs cannot be the same$"):
            transfer_money(
                user_id=user.id,
                from_account_id=checking.id,
                to_account_id=checking.id,
                amount=Decimal("500.00"),
                idempotency_key="transfer-test-1",
            )

        db.session.expire_all()

        assert checking.balance == Decimal("1000.00")

        transfers = db.session.scalars(
            select(Transfer)
            .where(
                Transfer.user_id == user.id
            )
        ).all()

        assert len(transfers) == 0



def test_beyond_maximum_limit_account_balance(app: Flask, user: User) -> None:
    with app.app_context():
        checking = create_account(
            user_id=user.id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("2000.00"),
        )

        savings = create_account(
            user_id=user.id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("9999999000.00"),
        )

        with pytest.raises(ValueError, match=r"^Destination balance exceeds the maximum\.$"):
            transfer_money(
                user_id=user.id,
                from_account_id=checking.id,
                to_account_id=savings.id,
                amount=Decimal("2000.00"),
                idempotency_key="transfer-test-1",
            )

        db.session.expire_all()
        assert checking.balance == Decimal("2000.00")
        assert savings.balance == Decimal("9999999000.00")

        transfers = db.session.scalars(
            select(Transfer)
            .where(
                Transfer.user_id == user.id
            )
        ).all()

        assert len(transfers) == 0


def test_transfer_allows_exact_maximum_destination_balance(app: Flask, user: User) -> None:
    with app.app_context():
        checking = create_account(
            user_id=user.id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("1000.00"),
        )

        savings = create_account(
            user_id=user.id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("9999999000.00"),
        )

        transfer_money(
            user_id=user.id,
            from_account_id=checking.id,
            to_account_id=savings.id,
            amount=Decimal("999.99"),
            idempotency_key="transfer-test-1",
        )

        db.session.expire_all()

        assert checking.balance == Decimal("0.01")
        assert savings.balance == Decimal("9_999_999_999.99")


        transfers = db.session.scalars(
            select(Transfer)
            .where(
                Transfer.user_id == user.id
            )
        ).all()

        assert len(transfers) == 1

        saved_transfer = transfers[0]

        assert saved_transfer.from_account_id == checking.id
        assert saved_transfer.to_account_id == savings.id
        assert saved_transfer.amount == Decimal("999.99")
        assert saved_transfer.currency == "TRY"



def test_transfer_rolls_back_when_commit_fails(app: Flask, user: User, monkeypatch: pytest.MonkeyPatch) -> None:
    with app.app_context():
        checking = create_account(
            user_id=user.id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
        )

        savings = create_account(
            user_id=user.id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("2000.00"),
        )

        checking_id = checking.id
        savings_id = savings.id

        # Simulate a failure whenever commit() is called.
        def failing_commit() -> None:
            raise RuntimeError("Simulated commit failure")

        # Replace the real commit method temporarily.
        with monkeypatch.context() as patch:
            patch.setattr(db.session, "commit", failing_commit)

            # The transfer should fail during commit.
            with pytest.raises(RuntimeError, match=r"^Simulated commit failure$"):
                transfer_money(
                    user_id=user.id,
                    from_account_id=checking_id,
                    to_account_id=savings_id,
                    amount=Decimal("500.00"),
                    idempotency_key="transfer-test-1",
                )

        # Reload the persisted Account state.
        db.session.expire_all()

        saved_checking = db.session.get(Account, checking_id)
        saved_savings = db.session.get(Account, savings_id)

        assert saved_checking is not None
        assert saved_savings is not None

        assert saved_checking.balance == Decimal("5000.00")
        assert saved_savings.balance == Decimal("2000.00")

        # No Transfer record should have been persisted.
        transfers = db.session.scalars(
            select(Transfer).where(
                Transfer.user_id == user.id
            )
        ).all()

        assert len(transfers) == 0

        # Try "transfer_money()" but this time it will be succeeded.
        transfer_money(
            user_id=user.id,
            from_account_id=checking.id,
            to_account_id=savings_id,
            amount=Decimal("500.00"),
            idempotency_key="transfer-test-2",
        )

        db.session.expire_all()

        saved_checking = db.session.get(Account, checking_id)
        saved_savings = db.session.get(Account, savings_id)

        assert saved_checking.balance == Decimal("4500.00") # Checking is 5,000 - 500 = 4,500
        assert saved_savings.balance == Decimal("2500.00")  # Saving is   2,000 + 500 = 2,500

        # There should be one successful transfer
        transfers = db.session.scalars(
            select(Transfer)
            .where(
                Transfer.user_id == user.id
            )
        ).all()

        assert len(transfers) == 1

        saved_transfer = transfers[0]
        assert saved_transfer.from_account_id == checking.id
        assert saved_transfer.to_account_id == savings_id
        assert saved_transfer.amount == Decimal("500.00")
        assert saved_transfer.currency == "TRY"




def test_transfer_rolls_back_on_database_constraint_failure(app: Flask, user: User) -> None:
    with app.app_context():
        checking = create_account(
            user_id=user.id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
        )

        savings = create_account(
            user_id=user.id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("2000.00"),
        )

        checking_id = checking.id
        savings_id = savings.id

        # This listener deliberately corrupts the Transfer amount
        # immediately before SQLAlchemy generates the INSERT.
        def force_invalid_amount(mapper, connection, target):
            target.amount = Decimal("-1000.00")

        event.listen(Transfer, "before_insert", force_invalid_amount)

        try:
            with pytest.raises(IntegrityError, match="ck_transfers_amount_positive"):
                transfer_money(
                    user_id=user.id,
                    from_account_id=checking_id,
                    to_account_id=savings_id,
                    amount=Decimal("1000.00"),
                    idempotency_key="transfer-test-1",
                )
        finally:
            # Always remove the listener, even if the test fails.
            event.remove(Transfer, "before_insert", force_invalid_amount)

        db.session.expire_all()

        saved_checking = db.session.get(Account, checking_id)
        saved_savings = db.session.get(Account, savings_id)

        assert saved_checking is not None
        assert saved_savings is not None

        assert saved_checking.balance == Decimal("5000.00")
        assert saved_savings.balance == Decimal("2000.00")

        transfers = db.session.scalars(
            select(Transfer)
            .where(
                Transfer.user_id == user.id
            )
        ).all()

        assert len(transfers) == 0



def test_transfer_rolls_back_when_destination_exceeds_limit(app: Flask, user: User) -> None:
    with app.app_context():
        checking = create_account(
            user_id=user.id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
        )

        savings = create_account(
            user_id=user.id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("9999999500.00"),
        )

        with pytest.raises(ValueError, match=r"^Destination balance exceeds the maximum\.$"):
            transfer_money(
                user_id=user.id,
                from_account_id=checking.id,
                to_account_id=savings.id,
                amount=Decimal("1000.00"),
                idempotency_key="transfer-test-1",
            )

        db.session.expire_all()

        assert checking.balance == Decimal("5000.00")
        assert savings.balance == Decimal("9999999500.00")

        transfers = db.session.scalars(
            select(Transfer)
            .where(
                Transfer.user_id == user.id
            )
        ).all()

        assert len(transfers) == 0



def test_two_transfers_cannot_overspend_same_source(app: Flask, user: User) -> None:

    with app.app_context():
        checking = create_account(
            user_id=user.id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
        )

        savings = create_account(
            user_id=user.id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("0.00"),
        )

        transfer_money(
            user_id=user.id,
            from_account_id=checking.id,
            to_account_id=savings.id,
            amount=Decimal("4000.00"),
            idempotency_key="transfer-test-1",
        )


        with pytest.raises(ValueError, match=r"^Insufficient funds\.$"):
            transfer_money(
                user_id=user.id,
                from_account_id=checking.id,
                to_account_id=savings.id,
                amount=Decimal("3000.00"),
                idempotency_key="transfer-test-2",
            )

        db.session.expire_all()
        assert checking.balance == Decimal("1000.00")
        assert savings.balance == Decimal("4000.00")

        transfers = db.session.scalars(
            select(Transfer)
            .where(
                Transfer.user_id == user.id
            )
        ).all()


        assert len(transfers) == 1
        saved_transfer = transfers[0]

        assert saved_transfer.from_account_id == checking.id
        assert saved_transfer.to_account_id == savings.id
        assert saved_transfer.amount == Decimal("4000.00")
        assert saved_transfer.currency == "TRY"



def test_two_threads_can_read_same_account(app: Flask, user: User) -> None:
    with app.app_context():
        checking = create_account(
            user_id=user.id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
        )

        account_id = checking.id

    barrier = Barrier(2)

    results: dict[str, Decimal] = {}
    errors: list[Exception] = []

    def worker(name: str) -> None:
        try:
            with app.app_context():
                barrier.wait(timeout=5)

                account = db.session.get(Account, account_id)

                if account is None:
                    raise LookupError("Account not found")

                results[name] = account.balance

        except Exception as exc:
            errors.append(exc)

    # Create thread_a and thread_b.
    thread_a = Thread(target=worker, args=("A",))
    thread_b = Thread(target=worker, args=("B",))
    # Start both.
    thread_a.start()
    thread_b.start()
    # Join both.
    thread_a.join(timeout=10)
    thread_b.join(timeout=10)

    assert not thread_a.is_alive()
    assert not thread_b.is_alive()

    assert len(results) == 2

    # Verify results and errors.
    assert not errors
    assert results == {
        "A": Decimal("5000.00"),
        "B": Decimal("5000.00"),
    }



def test_concurrent_database_setup(concurrent_app: Flask) -> None:
    with concurrent_app.app_context():
        assert db.engine.url.database is not None
        assert db.engine.url.database.endswith("concurrency.db")





def test_concurrent_transfers_cannot_overspend(concurrent_app: Flask) -> None:
    """
    Test that two concurrent transfers cannot overspend one account.

    Initial balances:
        Checking: 5000 TRY
        Savings:     0 TRY

    Concurrent requests:
        Thread A: Transfer 2000 TRY
        Thread B: Transfer 4000 TRY

    Financial invariants:
        1. Neither account becomes negative.
        2. Total money remains 5000 TRY.
        3. Both transfers cannot succeed.
        4. Successful transfers match database balances.
        5. Transfer history matches committed transfers.
    """

    # --------------------------------------------------
    # STEP 1: Prepare the test database
    # --------------------------------------------------

    with concurrent_app.app_context():
        test_user = User(
            username="test_user",
            email="test_user@example.com",
            password_hash="test-hash",
            home_currency="TRY",
            location="Test",
        )

        db.session.add(test_user)
        db.session.commit()

        checking = create_account(
            user_id=test_user.id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
        )

        savings = create_account(
            user_id=test_user.id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("0.00"),
        )

        # Save plain IDs rather than sharing ORM objects
        # between different thread Sessions.
        user_id = test_user.id
        checking_id = checking.id
        savings_id = savings.id

        # Ensure account setup is committed before workers run.
        db.session.commit()

    # --------------------------------------------------
    # STEP 2: Prepare synchronization and results
    # --------------------------------------------------

    barrier = Barrier(2)

    # Successful transfers are recorded here.
    results: dict[str, Decimal] = {}

    # Failed transfers are recorded here.
    errors: dict[str, Exception] = {}

    # --------------------------------------------------
    # STEP 3: Define the worker
    # --------------------------------------------------

    def worker(name: str, amount: Decimal) -> None:
        try:
            # Each worker needs its own Flask application context.
            with concurrent_app.app_context():

                # Wait until both threads are ready.
                barrier.wait(timeout=5)

                # Attempt the transfer.
                transfer_money(
                    user_id=user_id,
                    from_account_id=checking_id,
                    to_account_id=savings_id,
                    amount=amount,
                    idempotency_key=f"transfer-{name}",
                )

                # Record success only after transfer_money returns.
                # This assumes the service commits before returning.
                results[name] = amount

        except Exception as exc:
            errors[name] = exc

    # --------------------------------------------------
    # STEP 4: Create and start both threads
    # --------------------------------------------------

    thread_a = Thread(
        target=worker,
        args=("A", Decimal("2000.00")),
    )

    thread_b = Thread(
        target=worker,
        args=("B", Decimal("4000.00")),
    )

    thread_a.start()
    thread_b.start()

    # Wait for both threads to finish.
    thread_a.join(timeout=10)
    thread_b.join(timeout=10)

    assert not thread_a.is_alive(), "Thread A did not finish."
    assert not thread_b.is_alive(), "Thread B did not finish."

    # --------------------------------------------------
    # STEP 5: Inspect worker outcomes
    # --------------------------------------------------

    print("\n--- Concurrent Transfer Results ---")
    print("Successful transfers:", results)

    for name, error in errors.items():
        print(f"Thread {name} failed: {type(error).__name__}: {error}")

    # Only expected business rejections or SQLite lock errors
    # are acceptable outcomes for this experiment.
    for name, error in errors.items():
        if isinstance(error, ValueError):
            assert str(error) == "Insufficient funds.", (
                f"Unexpected business rejection in thread {name}: {error}"
            )

        elif isinstance(error, OperationalError):
            # SQLite can report lock contention during
            # concurrent writes. Keep this visible.
            assert "locked" in str(error).lower(), (
                f"Unexpected database error in thread {name}: {error}"
            )

        else:
            pytest.fail(
                f"Unexpected exception in thread {name}: "
                f"{type(error).__name__}: {error}"
            )

    # Every worker must have exactly one recorded outcome.
    assert len(results) + len(errors) == 2

    # Both transfers total 6000 TRY, exceeding the available 5000.
    assert not ("A" in results and "B" in results), (
        "Critical failure: Both transfers succeeded!"
    )

    # --------------------------------------------------
    # STEP 6: Reload the committed database state
    # --------------------------------------------------

    with concurrent_app.app_context():
        db_checking = db.session.get(Account, checking_id)
        db_savings = db.session.get(Account, savings_id)

        assert db_checking is not None
        assert db_savings is not None

        # INVARIANT 1: No negative balances.
        assert db_checking.balance >= Decimal("0.00")
        assert db_savings.balance >= Decimal("0.00")

        # INVARIANT 2: Money must be conserved.
        total_balance = db_checking.balance + db_savings.balance

        assert total_balance == Decimal("5000.00"), (
            f"Money conservation failed: {total_balance}"
        )

        # INVARIANT 3: Balances match successful transfers.
        successful_amount = sum(
            results.values(),
            Decimal("0.00"),
        )

        assert db_checking.balance == (
            Decimal("5000.00") - successful_amount
        )

        assert db_savings.balance == successful_amount

        # --------------------------------------------------
        # STEP 7: Verify Transfer history
        # --------------------------------------------------

        transfers = db.session.scalars(
            select(Transfer).where(
                Transfer.user_id == user_id
            )
        ).all()

        # INVARIANT 4: Each successful transfer has one record.
        assert len(transfers) == len(results)

        # INVARIANT 5: Recorded amounts match successful requests.
        assert sorted(
            transfer.amount for transfer in transfers
        ) == sorted(results.values())

        # INVARIANT 6: Every record references the correct accounts.
        for transfer in transfers:
            assert transfer.from_account_id == checking_id
            assert transfer.to_account_id == savings_id
            assert transfer.currency == "TRY"

        print("\n--- Final Database State ---")
        print("Checking:", db_checking.balance)
        print("Savings:", db_savings.balance)
        print("Transfer records:", len(transfers))

    # --------------------------------------------------
    # STEP 8: Verify a transfer actually succeeded
    # --------------------------------------------------

    # We want to demonstrate successful financial processing,
    # not merely that both requests encountered database errors.
    assert len(results) == 1, (
        f"Expected one successful transfer, got {len(results)}. "
        f"Errors: {errors}"
    )




def test_account_balance_remains_stale_until_refreshed(concurrent_app: Flask) -> None:
    with concurrent_app.app_context():
        user = User(
            username="user",
            email="user@example.com",
            password_hash="test-hash",
            home_currency="TRY",
            location="Test",
        )

        db.session.add(user)
        db.session.commit()

        checking = create_account(
            user_id=user.id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
        )

        checking_id = checking.id

        # Create two independent sessions.
        # Load Checking into account_a using session_a and into account_b using session_b.
        with Session(db.engine) as session_a, Session(db.engine) as session_b:
            account_a = session_a.get(Account, checking_id)
            account_b = session_b.get(Account, checking_id)

            # Set account_a.balance to 3000 and commit session_a.
            account_a.balance = Decimal("3000.00")
            session_a.commit()

            # Check B's existing object
            assert account_b.balance == Decimal("5000.00")

            # Ask B's session to reload its object
            session_b.refresh(account_b)

            # Check the reloaded object
            assert account_b.balance == Decimal("3000.00")



def test_competing_transfers_after_both_read_same_balance(concurrent_app: Flask) -> None:
    with concurrent_app.app_context():
        engine = db.engine

        user = User(
            username="user",
            email="user@example.com",
            password_hash="test-hash",
            home_currency="TRY",
            location="Test",
        )

        db.session.add(user)
        db.session.commit()
        user_id = user.id

        checking = create_account(
            user_id=user_id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
        )

        savings = create_account(
            user_id=user_id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("0.00"),
        )

        checking_id = checking.id
        savings_id = savings.id

    barrier = Barrier(2)

    # Adding a listener
    worker_state = local()
    workers_at_debit: set[str] = set()

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        # Ignore SQL executed outside our worker threads.
        if not getattr(worker_state, "is_worker", False):
            return

        # Only stop at the first UPDATE in each worker (tracked independently per thread).
        # +------------+------------------------+-------------------+---------------+--------------------------------------+
        # | Run        | Inside worker_state    | getattr() returns | not getattr() | Enters if block?                     |
        # +------------+------------------------+-------------------+---------------+--------------------------------------+
        # | 1st UPDATE | is_worker = True       | False (default)   | True          | Yes (sets debit_seen = True & waits) |
        # |            | (debit_seen missing)   |                   |               |                                      |
        # +------------+------------------------+-------------------+---------------+--------------------------------------+
        # | 2nd UPDATE | is_worker = True       | True (from attr)  | False         | No (skips waiting)                   |
        # |            | debit_seen = True      |                   |               |                                      |
        # +------------+------------------------+-------------------+---------------+--------------------------------------+

        if (
                not getattr(worker_state, "debit_seen", False)
                and statement.lstrip().upper().startswith("UPDATE")
        ):
            worker_state.debit_seen = True
            workers_at_debit.add(worker_state.name)
            barrier.wait(timeout=5)

    event.listen(engine, "before_cursor_execute", before_cursor_execute)

    balances_read: dict[str, Decimal] = {}
    results: dict[str, Decimal] = {}
    errors: list[Exception] = []

    def worker(name: str, amount: Decimal) -> None:
        try:
            with concurrent_app.app_context():
                account = db.session.get(Account, checking_id)

                if account is None:
                    raise LookupError("Account not found")

                balances_read[name] = account.balance

                worker_state.is_worker = True
                worker_state.name = name

                transfer_money(
                    user_id=user_id,
                    from_account_id=checking_id,
                    to_account_id=savings_id,
                    amount=amount,
                    idempotency_key=f"transfer-{name}",
                )
                results[name] = amount

        except Exception as exc:
            errors.append(exc)

    thread_a = Thread(
        target=worker,
        args=("Thread_A", Decimal("2000.00")),
    )
    thread_b = Thread(
        target=worker,
        args=("Thread_B", Decimal("4000.00")),
    )

    try:
        thread_a.start()
        thread_b.start()

        thread_a.join(timeout=10)
        thread_b.join(timeout=10)

    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)

    assert workers_at_debit == {"Thread_A", "Thread_B"}
    assert not thread_a.is_alive()
    assert not thread_b.is_alive()

    # Both workers read the original balance before attempting transfers.
    assert balances_read == {
        "Thread_A": Decimal("5000.00"),
        "Thread_B": Decimal("5000.00"),
    }

    # Exactly one transfer should succeed; we do not choose which one.
    assert len(results) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], ValueError)
    assert str(errors[0]) == "Insufficient funds."

    with concurrent_app.app_context():
        checking = db.session.get(Account, checking_id)
        savings = db.session.get(Account, savings_id)

        assert checking is not None
        assert savings is not None

        successful_amount = sum(results.values(), Decimal("0.00"))

        # check what the database actually saved
        # |--------------------------------------------------------------|
        # | Successful transfer | Checking afterward | Savings afterward |
        # |--------------------------------------------------------------|
        # | A: 2,000 TRY        | 3,000 TRY          | 2,000 TRY         |
        # | B: 4,000 TRY        | 1,000 TRY          | 4,000 TRY         |
        # |--------------------------------------------------------------|
        assert savings.balance == successful_amount
        assert checking.balance == Decimal("5000.00") - successful_amount

        # Transfer record
        # ----------------
        # The balances may be correct while the record is missing or contains the wrong amount,
        # so we want to verify that the database saved exactly one record matching the successful transfer.

        # |----------------------------------------------------------------------------------------------|
        # | Successful transfer | Total rows | from_account_id | to_account_id | currency | amount       |
        # |----------------------------------------------------------------------------------------------|
        # | A: 2,000 TRY        | 1          | checking_id     | savings_id    | "TRY"    | 2,000.00 TRY |
        # | B: 4,000 TRY        | 1          | checking_id     | savings_id    | "TRY"    | 4,000.00 TRY |
        # |----------------------------------------------------------------------------------------------|

        transfers = db.session.scalars(
            select(Transfer)
            .where(Transfer.user_id == user_id)
        ).all()

        assert len(transfers) == 1
        assert len(transfers) == len(results)

        # Check that the recorded amount matches the successful transfer.
        transfer = transfers[0]

        assert transfer.from_account_id == checking_id
        assert transfer.to_account_id == savings_id
        assert transfer.currency == "TRY"
        assert transfer.amount == successful_amount



def test_database_rejects_negative_account_balance(app: Flask, user: User) -> None:
    with app.app_context():
        checking = create_account(
            user_id=user.id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
        )

        # TODO: Check if account accept negative amount;
        #  This goes against the Account rule from database not python rules:
        #  CheckConstraint( "balance >= 0", name="ck_accounts_balance_nonnegative",),
        checking.balance = Decimal("-1.00")

        with pytest.raises(IntegrityError, match="ck_accounts_balance_nonnegative"):
            db.session.flush()

        db.session.rollback()
        db.session.refresh(checking)

        assert checking.balance == Decimal("5000.00")



def test_database_rejects_duplicate_account_combination(app: Flask, user: User) -> None:
    """
    Same user + checking + TRY
    Same user + checking + TRY  ← duplicate

    This test should prove that no duplicated account is allow.
    Also, I directly work with database to prove that.
    """
    with app.app_context():
        original = create_account(
            user_id=user.id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
        )

        original_id = original.id

        # TODO: Build a second Account with the same user account type, and currency.
        #  Add duplicate
        duplicate = Account(
            account_type="checking",
            currency="TRY",
            balance=Decimal("10.00"),
            user_id=user.id,
        )
        db.session.add(duplicate)
        # TODO: Expect IntegrityError on flush,
        #  then roll back.
        with pytest.raises(IntegrityError) as exe_info:
            db.session.flush()
        print(exe_info.value)

        db.session.rollback()
        db.session.refresh(original)

        # TODO: Reload original_id and check it still exists.TODO: check that the original account still exist
        saved_account = db.session.get(Account, original_id)

        assert saved_account is not None
        assert saved_account.balance == Decimal("5000.00")

        # TODO: check the total accounts (checking)
        accounts = db.session.scalars(
            select(Account)
            .where(
                Account.user_id == user.id,
                Account.account_type == "checking",
                Account.currency == "TRY",
            )
        ).all()

        assert len(accounts) == 1
        assert accounts[0].id == original_id



def test_user_can_have_checking_accounts_in_different_currencies(app: Flask, user: User) -> None:
    """
    Same user + checking + TRY
    Same user + checking + USD  ← different currency

    Verify that a user can create checking accounts in different currencies.
    """
    with app.app_context():
        create_account(
            user_id=user.id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
        )

        create_account(
            user_id=user.id,
            account_type="checking",
            currency="USD",
            opening_balance=Decimal("0.00"),
        )

        accounts = db.session.scalars(
            select(Account)
            .where(
                Account.user_id == user.id,
                Account.account_type == "checking",
            )
        ).all()

        assert len(accounts) == 2

        result: set[str] = {account.currency for account in accounts}
        assert result == {"TRY", "USD"}



def test_database_rejects_invalid_account_type(app: Flask, user: User) -> None:
    """Rejecting an invalid account type"""
    with app.app_context():
        invalid_account = Account(
            account_type="investment", # Invalid account type (Valid are "checking" and "savings")
            currency="TRY",
            balance=Decimal("0.00"),
            user_id=user.id,
        )

        db.session.add(invalid_account)

        with pytest.raises(IntegrityError, match="ck_accounts_type"):
            db.session.flush()

        db.session.rollback()

        accounts = db.session.scalars(
            select(Account)
            .where(
                Account.user_id == user.id,
            )
        ).all()

        assert len(accounts) == 0



def test_sqlite_foreign_keys_are_enabled(app: Flask) -> None:
    """
    Checking SQL foreign key setting.
        -> 1 means enforcement is enabled on that connection.
        -> 0 means it is disabled on that connection.
    """
    with app.app_context():
        enabled = db.session.execute(
            text("PRAGMA foreign_keys")
        ).scalar_one()

        print(f"Foreign-key enforcement: {enabled}")

        # PRAGMA foreign_keys returns 1 → test passes
        # PRAGMA foreign_keys returns 0 → test fails
        assert enabled == 1



def test_concurrent_connections_have_foreign_keys_enabled(concurrent_app: Flask,) -> None:
    with concurrent_app.app_context():
        with db.engine.connect() as connection_a:
            with db.engine.connect() as connection_b:
                enabled_a = connection_a.execute(
                    text("PRAGMA foreign_keys")
                ).scalar_one()

                enabled_b = connection_b.execute(
                    text("PRAGMA foreign_keys")
                ).scalar_one()

            assert enabled_a == 1
            assert enabled_b == 1

        violations = db.session.execute(text("PRAGMA foreign_key_check")).all()
        # Because of concurrent_app make a fresh and new test database, this line of code, unfortunately,
        # doesn't yet tell us anything about existence database
        # assert len(violations) == 0
        assert violations == [], f"Foreign-key violations: {violations}" # This one give clearer failure messages

        # To test on real database, I use this command:
        # Note: It should be on one line and Each line is connected to the line above it by a "space".
        # What to expect:
        # 1. Foreign - key violations: [] means no violations were found among the database’s declared foreign keys.
        # 2. If rows appear, share the output, and we’ll interpret them before making any changes.
        # --------------- The Line --------------- #
        # python -c "import sqlite3; from pathlib import Path; p = Path('instance/myfinancemap.db').resolve();
        # print('Database:', p); c = sqlite3.connect(p.as_uri() + '?mode=ro', uri=True);
        # print('Foreign-key violations:', c.execute('PRAGMA foreign_key_check').fetchall()); c.close()"



def test_database_rejects_account_with_missing_user(app: Flask) -> None:
    with app.app_context():
        missing_user_id = 999999
        assert db.session.get(User, missing_user_id) is None

        invalid_account = Account(
            account_type="checking",
            currency="TRY",
            balance=Decimal("0.00"),
            user_id=missing_user_id,
        )

        db.session.add(invalid_account)

        with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"):
            db.session.flush()

        db.session.rollback()

        accounts = db.session.scalars(
            select(Account)
            .where(
                Account.user_id == missing_user_id
            )
        ).all()

        assert len(accounts) == 0



@pytest.mark.parametrize(
    "key, expected",
    [
        ("ABS", True),
        ("A" * 64, True),
        ("", False),
        ("A" * 65, False),
        (" ABC", False),
        ("ABC ", False),
        ("AB C", False),
        (None, False),
    ]
)
def test_is_valid_idempotency_key(key: object, expected: bool) -> None:
    result = is_valid_idempotency_key(key)
    assert result == expected



def test_retry_with_same_key_returns_original_transfer(app: Flask, user: User) -> None:
    with app.app_context():
        checking = create_account(
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
            user_id=user.id,
        )

        savings = create_account(
            user_id=user.id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("2000.00"),
        )

        checking_id = checking.id
        savings_id = savings.id
        key: str = "retry-test-1"

        first_transfer = transfer_money(
            user_id=user.id,
            from_account_id=checking_id,
            to_account_id=savings_id,
            amount=Decimal("500.00"),
            idempotency_key=key,
            reason="First transfer.",
        )

        db.session.expire_all()

        retry_transfer = transfer_money(
            user_id=user.id,
            from_account_id=checking_id,
            to_account_id=savings_id,
            amount=Decimal("500.00"),
            idempotency_key=key,
            reason="First transfer.",
        )
        db.session.expire_all()

        assert first_transfer.id is not None
        assert first_transfer.id == retry_transfer.id

        saved_checking = db.session.get(Account, checking_id)
        saved_savings = db.session.get(Account, savings_id)

        assert saved_checking is not None
        assert saved_savings is not None

        # Step 4: Verify balances.
        assert saved_checking.balance == Decimal("4500.00")
        assert saved_savings.balance == Decimal("2500.00")
        assert saved_checking.balance + saved_savings.balance == Decimal("7000.00")

        transfers = db.session.scalars(
            select(Transfer)
            .where(Transfer.user_id == user.id)
        ).all()

        assert len(transfers) == 1

        saved_transfer = transfers[0]

        assert saved_transfer.from_account_id == checking_id
        assert saved_transfer.to_account_id == savings_id
        assert saved_transfer.amount == Decimal("500.00")
        assert saved_transfer.currency == "TRY"
        assert saved_transfer.reason == "First transfer."
        assert saved_transfer.idempotency_key == key

        transactions = db.session.scalars(
            select(Transaction).where(Transaction.user_id == user.id)
        ).all()

        assert len(transactions) == 0



def test_same_key_with_different_amount_is_rejected(app: Flask, user: User) -> None:
    with app.app_context():
        checking = create_account(
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
            user_id=user.id,
        )

        savings = create_account(
            user_id=user.id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("2000.00"),
        )

        checking_id = checking.id
        savings_id = savings.id
        key: str = "same-key"

        first_transfer = transfer_money(
            user_id=user.id,
            from_account_id=checking_id,
            to_account_id=savings_id,
            amount=Decimal("500.00"),
            idempotency_key=key,
            reason="first-different-amount-transfer.",
        )

        db.session.expire_all()

        with pytest.raises(ValueError, match="Idempotency key conflicts with the existing transfer"):
            transfer_money(
                user_id=user.id,
                from_account_id=checking_id,
                to_account_id=savings_id,
                amount=Decimal("900.00"),
                idempotency_key=key,
                reason="first-different-amount-transfer.",
            )

        db.session.expire_all()
        saved_checking = db.session.get(Account, checking_id)
        saved_saving = db.session.get(Account, savings_id)

        assert first_transfer.id is not None
        assert saved_checking is not None
        assert saved_saving is not None

        assert saved_checking.balance == Decimal("4500.00")
        assert saved_saving.balance == Decimal("2500.00")
        assert saved_checking.balance + saved_saving.balance == Decimal("7000.00")


        transfers = db.session.scalars(
            select(Transfer)
            .where(Transfer.user_id == user.id)
        ).all()

        assert len(transfers) == 1
        transfer = transfers[0]

        assert transfer.from_account_id == checking_id
        assert transfer.to_account_id == savings_id
        assert transfer.amount == Decimal("500.00")
        assert transfer.currency == "TRY"
        assert transfer.reason == "first-different-amount-transfer."
        assert transfer.idempotency_key == key

        transactions = db.session.scalars(
            select(Transaction)
            .where(Transaction.user_id == user.id)
        ).all()

        assert len(transactions) == 0



def test_two_requests_at_same_time_with_same_key(concurrent_app: Flask) -> None:
    with concurrent_app.app_context():
        engine = db.engine

        proxima_centauri = User(
            username="TestUser",
            email="TestUser@test.com",
            password_hash="TestUser_pass-hash",
            home_currency="TRY",
            location="4.25LY-southern_constellation_of_Centaurus-proxima_centauri",
        )

        db.session.add(proxima_centauri)
        db.session.commit()

        proxima_centauri_id = proxima_centauri.id

        checking = create_account(
            user_id=proxima_centauri_id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
        )

        savings = create_account(
            user_id=proxima_centauri_id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("0.00"),
        )

        checking_id = checking.id
        savings_id = savings.id
        key: str = "two-request-at-same-time-with-same-key"

        barrier = Barrier(2)
        worker_state = local()
        workers_at_debit: set[str] = set()

        def before_cursor_execute(conn, cursor, statement, parameters, context, executemany) -> None:
            if not getattr(worker_state, "is_worker", False):
                return

            if (
                    not getattr(worker_state, "debit_seen", False)
                    and statement.lstrip().upper().startswith("UPDATE")
            ):
                worker_state.debit_seen = True
                workers_at_debit.add(worker_state.name)
                barrier.wait(timeout=5)

        event.listen(engine, "before_cursor_execute", before_cursor_execute)

        balances_read: dict[str, Decimal] = {}
        results: dict[str, int] = {}
        errors: list[Exception] = []


        def worker(name: str, amount: Decimal) -> None:
            try:
                with concurrent_app.app_context():
                    account = db.session.get(Account, checking_id)
                    if account is None:
                        raise LookupError(f"Account not found")

                    balances_read[name] = account.balance
                    worker_state.is_worker = True
                    worker_state.name = name

                    transfer = transfer_money(
                        user_id=proxima_centauri_id,
                        from_account_id=checking_id,
                        to_account_id=savings_id,
                        idempotency_key=key,
                        amount=amount,
                    )
                    results[name] = transfer.id

            except Exception as exc:
                errors.append(exc)


        thread_a = Thread(target=worker, args=("Thread_A", Decimal("500.00")))
        thread_b = Thread(target=worker, args=("Thread_B", Decimal("500.00")))


        try:
            thread_a.start()
            thread_b.start()
            thread_a.join(timeout=10)
            thread_b.join(timeout=10)

        finally:
            event.remove(engine, "before_cursor_execute", before_cursor_execute)


        assert workers_at_debit == {"Thread_A", "Thread_B"}
        assert not thread_a.is_alive()
        assert not thread_b.is_alive()

        assert not errors, f"Worker errors: {errors}"
        assert len(results) == 2
        assert results["Thread_A"] == results["Thread_B"]

        with concurrent_app.app_context():
            saved_checking = db.session.get(Account, checking_id)
            saved_savings = db.session.get(Account, savings_id)

            assert saved_checking is not None
            assert saved_savings is not None

            assert saved_checking.balance == Decimal("4500.00")
            assert saved_savings.balance == Decimal("500.00")

            transfers = db.session.scalars(
                select(Transfer)
                .where(Transfer.user_id == proxima_centauri_id)
            ).all()

            assert len(transfers) == 1

            transfer = transfers[0]

            assert transfer.amount == Decimal("500.00")
            assert transfer.currency == "TRY"
            assert transfer.idempotency_key == key
            assert transfer.id == results["Thread_A"]



def test_recognizes_duplicate_idempotency_key_error(app: Flask, user: User) -> None:
    with app.app_context():
        checking = create_account(
            user_id=user.id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
        )

        savings = create_account(
            user_id=user.id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("0.00"),
        )

        checking_id = checking.id
        savings_id = savings.id
        key: str = "Another-request-key"

        saved_checking = db.session.get(Account, checking_id)
        saved_savings = db.session.get(Account, savings_id)

        assert saved_checking is not None
        assert saved_savings is not None

        transfer_money(
            user_id=user.id,
            from_account_id=checking_id,
            to_account_id=savings_id,
            idempotency_key=key,
            amount=Decimal("500.00"),
        )

        duplicate = Transfer(
            user_id=user.id,
            from_account_id=checking_id,
            to_account_id=savings_id,
            amount=Decimal("500.00"),
            currency="TRY",
            idempotency_key=key,
        )
        db.session.add(duplicate)

        with pytest.raises(IntegrityError) as exc_info:
            db.session.flush()
        db.session.rollback()

        assert is_duplicate_idempotency_key_error(exc_info.value) is True

        assert checking.balance == Decimal("4500.00")
        assert savings.balance == Decimal("500.00")

        transfers = db.session.scalars(
            select(Transfer)
            .where(Transfer.user_id == user.id)
        ).all()

        assert len(transfers) == 1

        transfer = transfers[0]
        assert transfer.amount == Decimal("500.00")
        assert transfer.currency == "TRY"
        assert transfer.idempotency_key == key



def test_negative_amount_error_is_not_duplicate_key_error(app: Flask, user: User) -> None:
    """In this case, I test CheckConstraint("amount > 0", name="ck_transfers_amount_positive")"""
    with app.app_context():
        checking = create_account(
            user_id=user.id,
            account_type="checking",
            currency="CAD",
            opening_balance=Decimal("1000.00"),
        )

        savings = create_account(
            user_id=user.id,
            account_type="savings",
            currency="CAD",
            opening_balance=Decimal("0.00"),
        )

        checking_id = checking.id
        savings_id = savings.id
        key: str = "Another-request-key-for-negative-amount"

        saved_checking = db.session.get(Account, checking_id)
        saved_savings = db.session.get(Account, savings_id)

        assert saved_checking is not None
        assert saved_savings is not None

        invalid_transfer = Transfer(
            user_id=user.id,
            from_account_id=checking_id,
            to_account_id=savings_id,
            amount=Decimal("-500.00"),
            currency="CAD",
            idempotency_key=key,
        )
        db.session.add(invalid_transfer)

        with pytest.raises(IntegrityError) as exc_info:
            db.session.flush()
        db.session.rollback()

        assert is_duplicate_idempotency_key_error(exc_info.value) is False
        assert "ck_transfers_amount_positive" in str(exc_info.value.orig)

        assert checking.balance == Decimal("1000.00")
        assert savings.balance == Decimal("0.00")

        transfers = db.session.scalars(
            select(Transfer)
            .where(Transfer.user_id == user.id)
        ).all()

        assert len(transfers) == 0



def test_concurrent_retry_when_first_transfer_uses_full_balance(concurrent_app: Flask) -> None:
    with concurrent_app.app_context():
        engine = db.engine

        vega = User(
            username="TestUser",
            email="TestUser@test.com",
            password_hash="TestUser_pass-hash",
            home_currency="TRY",
            location="25LY-northern-constellation-Lyra-vega",
        )

        db.session.add(vega)
        db.session.commit()

        vega_id = vega.id

        checking = create_account(
            user_id=vega_id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("500.00"),
        )

        savings = create_account(
            user_id=vega_id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("0.00"),
        )

        checking_id = checking.id
        savings_id = savings.id
        key: str = "Race-request-2"

        barrier = Barrier(2)
        worker_state = local()
        workers_at_debit: set[str] = set()

        def before_cursor_execute(conn, cursor, statement, parameters, context, executemany) -> None:
            if not getattr(worker_state, "is_worker", False):
                return

            if (
                    not getattr(worker_state, "debit_seen", False)
                    and statement.lstrip().upper().startswith("UPDATE")
            ):
                worker_state.debit_seen = True
                workers_at_debit.add(worker_state.name)
                barrier.wait(timeout=5)

        event.listen(engine, "before_cursor_execute", before_cursor_execute)

        balances_read: dict[str, Decimal] = {}
        results: dict[str, int] = {}
        errors: list[Exception] = []

        def worker(name: str, amount: Decimal) -> None:
            try:
                with concurrent_app.app_context():
                    account = db.session.get(Account, checking_id)
                    if account is None:
                        raise LookupError(f"Account not found")

                    balances_read[name] = account.balance
                    worker_state.is_worker = True
                    worker_state.name = name

                    transfer = transfer_money(
                        user_id=vega_id,
                        from_account_id=checking_id,
                        to_account_id=savings_id,
                        idempotency_key=key,
                        amount=amount,
                    )
                    results[name] = transfer.id

            except Exception as exc:
                errors.append(exc)

        thread_a = Thread(target=worker, args=("Thread_A", Decimal("500.00")))
        thread_b = Thread(target=worker, args=("Thread_B", Decimal("500.00")))

        try:
            thread_a.start()
            thread_b.start()
            thread_a.join(timeout=10)
            thread_b.join(timeout=10)

        finally:
            event.remove(engine, "before_cursor_execute", before_cursor_execute)

        assert workers_at_debit == {"Thread_A", "Thread_B"}
        assert not thread_a.is_alive()
        assert not thread_b.is_alive()

        assert not errors, f"Worker errors: {errors}"
        assert len(results) == 2
        assert results["Thread_A"] == results["Thread_B"]

        with concurrent_app.app_context():
            saved_checking = db.session.get(Account, checking_id)
            saved_savings = db.session.get(Account, savings_id)

            assert saved_checking is not None
            assert saved_savings is not None

            assert saved_checking.balance == Decimal("0.00")
            assert saved_savings.balance == Decimal("500.00")

            transfers = db.session.scalars(
                select(Transfer)
                .where(Transfer.user_id == vega_id)
            ).all()

            assert len(transfers) == 1

            transfer = transfers[0]

            assert transfer.amount == Decimal("500.00")
            assert transfer.currency == "TRY"
            assert transfer.idempotency_key == key
            assert transfer.id == results["Thread_A"]




def test_two_concurrent_requests_with_the_same_key_but_different_details(concurrent_app: Flask) -> None:
    with concurrent_app.app_context():
        engine = db.engine

        capella = User(
            username="capella",
            email="capella@test.com",
            password_hash="capella_pass-hash",
            home_currency="USD",
            location="42.9LY-constellation-Auriga-Capella",
        )

        db.session.add(capella)
        db.session.commit()

        capella_id = capella.id

        checking = create_account(
            user_id=capella_id,
            account_type="checking",
            currency="USD",
            opening_balance=Decimal("5000.00"),
        )

        savings = create_account(
            user_id=capella_id,
            account_type="savings",
            currency="USD",
            opening_balance=Decimal("0.00"),
        )

        checking_id = checking.id
        savings_id = savings.id
        key: str = "two-request-key-withDifferentAmount"

        barrier = Barrier(2)
        worker_state = local()
        workers_at_debit: set[str] = set()

        def before_cursor_execute(conn, cursor, statement, parameters, context, executemany) -> None:
            if not getattr(worker_state, "is_worker", False):
                return

            if (
                    not getattr(worker_state, "debit_seen", False)
                    and statement.lstrip().upper().startswith("UPDATE")
            ):
                worker_state.debit_seen = True
                workers_at_debit.add(worker_state.name)
                barrier.wait(timeout=5)

        event.listen(engine, "before_cursor_execute", before_cursor_execute)

        balances_read: dict[str, Decimal] = {}
        results: dict[str, int] = {}
        errors: list[Exception] = []

        def worker(name: str, amount: Decimal) -> None:
            try:
                with concurrent_app.app_context():
                    account = db.session.get(Account, checking_id)
                    if account is None:
                        raise LookupError(f"Account not found")

                    balances_read[name] = account.balance
                    worker_state.is_worker = True
                    worker_state.name = name

                    transfer = transfer_money(
                        user_id=capella_id,
                        from_account_id=checking_id,
                        to_account_id=savings_id,
                        idempotency_key=key,
                        amount=amount,
                    )
                    results[name] = transfer.id

            except Exception as exc:
                errors.append(exc)

        thread_a = Thread(target=worker, args=("Thread_A", Decimal("500.00")))
        thread_b = Thread(target=worker, args=("Thread_B", Decimal("900.00")))

        try:
            thread_a.start()
            thread_b.start()
            thread_a.join(timeout=10)
            thread_b.join(timeout=10)

        finally:
            event.remove(engine, "before_cursor_execute", before_cursor_execute)

        assert workers_at_debit == {"Thread_A", "Thread_B"}
        assert not thread_a.is_alive()
        assert not thread_b.is_alive()

        assert len(results) == 1
        assert len(errors) == 1
        assert isinstance(errors[0], ValueError)
        assert str(errors[0]) == "Idempotency key conflicts with the existing transfer."

        with concurrent_app.app_context():
            saved_checking = db.session.get(Account, checking_id)
            saved_savings = db.session.get(Account, savings_id)

            assert saved_checking is not None
            assert saved_savings is not None

            transfers = db.session.scalars(
                select(Transfer).where(Transfer.user_id == capella_id)
            ).all()

            assert len(transfers) == 1

            transfer = transfers[0]

            assert transfer.amount in (Decimal("500.00"), Decimal("900.00"))
            assert saved_checking.balance == Decimal("5000.00") - transfer.amount
            assert saved_savings.balance == Decimal("0.00") + transfer.amount
            assert transfer.currency == "USD"
            assert transfer.idempotency_key == key
            assert transfer.id == next(iter(results.values()))



def test_two_concurrent_transfers_with_different_keys(concurrent_app: Flask) -> None:
    with concurrent_app.app_context():
        engine = db.engine

        alpha = User(
            username="alpha",
            email="alpha@test.com",
            password_hash="alpha_pass-hash",
            home_currency="USD",
            location="4.37LY-constellation-Auriga-alpha",
        )
        db.session.add(alpha)
        db.session.commit()

        alpha_id = alpha.id

        checking = create_account(
            user_id=alpha_id,
            account_type="checking",
            currency="USD",
            opening_balance=Decimal("5000.00"),
        )
        savings = create_account(
            user_id=alpha_id,
            account_type="savings",
            currency="USD",
            opening_balance=Decimal("0.00"),
        )

        checking_id = checking.id
        savings_id = savings.id
        first_key = "first-request"
        second_key = "second-request"

        barrier = Barrier(2)
        worker_state = local()
        workers_at_debit: set[str] = set()

        def before_cursor_execute(conn, cursor, statement, parameters, context, executemany) -> None:
            if not getattr(worker_state, "is_worker", False):
                return

            if (
                not getattr(worker_state, "debit_seen", False)
                and statement.lstrip().upper().startswith("UPDATE")
            ):
                worker_state.debit_seen = True
                workers_at_debit.add(worker_state.name)
                barrier.wait(timeout=5)

        event.listen(engine, "before_cursor_execute", before_cursor_execute)

        results: dict[str, int] = {}
        errors: list[Exception] = []

        def worker(name: str, key: str) -> None:
            try:
                with concurrent_app.app_context():
                    worker_state.is_worker = True
                    worker_state.name = name

                    transfer = transfer_money(
                        user_id=alpha_id,
                        from_account_id=checking_id,
                        to_account_id=savings_id,
                        idempotency_key=key,
                        amount=Decimal("500.00"),
                    )
                    results[name] = transfer.id

            except Exception as exc:
                errors.append(exc)

        thread_a = Thread(target=worker, args=("Thread_A", first_key))
        thread_b = Thread(target=worker, args=("Thread_B", second_key))

        try:
            thread_a.start()
            thread_b.start()

            thread_a.join(timeout=10)
            thread_b.join(timeout=10)
        finally:
            event.remove(engine, "before_cursor_execute", before_cursor_execute)

        assert not thread_a.is_alive()
        assert not thread_b.is_alive()
        assert workers_at_debit == {"Thread_A", "Thread_B"}

        assert not errors, f"Worker errors: {errors}"
        assert len(results) == 2
        assert results["Thread_A"] != results["Thread_B"]

    # Open a fresh context to inspect the committed database state.
    with concurrent_app.app_context():
        saved_checking = db.session.get(Account, checking_id)
        saved_savings = db.session.get(Account, savings_id)

        assert saved_checking is not None
        assert saved_savings is not None

        assert saved_checking.balance == Decimal("4000.00")
        assert saved_savings.balance == Decimal("1000.00")

        transfers = db.session.scalars(
            select(Transfer).where(Transfer.user_id == alpha_id)
        ).all()

        assert len(transfers) == 2

        for transfer in transfers:
            assert transfer.from_account_id == checking_id
            assert transfer.to_account_id == savings_id
            assert transfer.amount == Decimal("500.00")
            assert transfer.currency == "USD"

        assert {transfer.idempotency_key for transfer in transfers} == {
            first_key,
            second_key,
        }
        assert {transfer.id for transfer in transfers} == set(results.values())



def test_same_key_with_different_reason_is_rejected(concurrent_app: Flask):
    with concurrent_app.app_context():
        betelgeuse = User(
            username="betelgeuse",
            email="betelgeuse@test.com",
            password_hash="betelgeuse_pass-hash",
            home_currency="TRY",
            location="725LY-constellation-Orion-betelgeuse",
        )

        db.session.add(betelgeuse)
        db.session.commit()

        betelgeuse_id = betelgeuse.id

        checking = create_account(
            user_id=betelgeuse_id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
        )

        savings = create_account(
            user_id=betelgeuse_id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("0.00"),
        )

        checking_id = checking.id
        savings_id = savings.id
        key = "SameKeyForTwoRequest"


        transfer_money(
            user_id=betelgeuse_id,
            from_account_id=checking_id,
            to_account_id=savings_id,
            idempotency_key=key,
            amount=Decimal("500.00"),
            reason="Holiday savings"
        )

        with pytest.raises(ValueError, match="Idempotency key conflicts with the existing transfer"):
            transfer_money(
                user_id=betelgeuse_id,
                from_account_id=checking_id,
                to_account_id=savings_id,
                idempotency_key=key,
                amount=Decimal("500.00"),
                reason="Emergency savings",
            )
        db.session.expire_all()

        saved_checking = db.session.get(Account, checking_id)
        saved_savings = db.session.get(Account, savings_id)

        assert saved_checking is not None
        assert saved_savings is not None


        transfers = db.session.scalars(
            select(Transfer).where(Transfer.user_id == betelgeuse_id)
        ).all()

        assert len(transfers) == 1
        transfer = transfers[0]

        assert saved_checking.balance == Decimal("4500.00")
        assert saved_savings.balance == Decimal("500.00")
        assert transfer.from_account_id == checking_id
        assert transfer.to_account_id == savings_id
        assert transfer.amount == Decimal("500.00")
        assert transfer.idempotency_key == key
        assert transfer.reason == "Holiday savings"



def test_retry_accepts_matching_reason_after_stripping_spaces(concurrent_app: Flask):
    with concurrent_app.app_context():
        antares = User(
            username="antares",
            email="antares@test.com",
            password_hash="antares_pass-hash",
            home_currency="TRY",
            location="550LY-constellation-Scorpius-antares",
        )

        db.session.add(antares)
        db.session.commit()

        antares_id = antares.id

        checking = create_account(
            user_id=antares_id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
        )

        savings = create_account(
            user_id=antares_id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("0.00"),
        )

        checking_id = checking.id
        savings_id = savings.id
        key = "KeyFor-Spaces"

        first_transfer = transfer_money(
            user_id=antares_id,
            from_account_id=checking_id,
            to_account_id=savings_id,
            idempotency_key=key,
            amount=Decimal("500.00"),
            reason="  Holiday savings  ",
        )

        retry_transfer = transfer_money(
            user_id=antares_id,
            from_account_id=checking_id,
            to_account_id=savings_id,
            idempotency_key=key,
            amount=Decimal("500.00"),
            reason="Holiday savings",
        )

        assert first_transfer.id is not None
        assert retry_transfer.id == first_transfer.id

        db.session.expire_all()

        saved_checking = db.session.get(Account, checking_id)
        saved_savings = db.session.get(Account, savings_id)

        assert saved_checking is not None
        assert saved_savings is not None


        transfers = db.session.scalars(
            select(Transfer).where(Transfer.user_id == antares_id)
        ).all()

        assert len(transfers) == 1
        transfer = transfers[0]

        assert saved_checking.balance == Decimal("4500.00")
        assert saved_savings.balance == Decimal("500.00")
        assert transfer.from_account_id == checking_id
        assert transfer.to_account_id == savings_id
        assert transfer.amount == Decimal("500.00")
        assert transfer.idempotency_key == key
        assert transfer.reason == "Holiday savings"



def test_same_key_different_destination(concurrent_app: Flask):
    with concurrent_app.app_context():
        key = "same_key_different-destination"

        betelgeuse = User(
            username="betelgeuse",
            email="betelgeuse@test.com",
            password_hash="betelgeuse_pass-hash",
            home_currency="TRY",
            location="650LY-orion-constellation-betelgeuse",
        )

        db.session.add(betelgeuse)
        db.session.commit()

        betelgeuse_id = betelgeuse.id

        # ---------- Account A ---------- #
        checking_a = create_account(
            user_id=betelgeuse_id,
            account_type="checking",
            currency="USD",
            opening_balance=Decimal("5000.00"),
        )

        savings_a = create_account(
            user_id=betelgeuse_id,
            account_type="savings",
            currency="USD",
            opening_balance=Decimal("0.00"),
        )


        checking_a_id = checking_a.id
        savings_a_id = savings_a.id


        # ---------- Account B ---------- #
        arcturus = User(
            username="arcturus",
            email="arcturus@test.com",
            password_hash="arcturus_pass-hash",
            home_currency="TRY",
            location="36.7LY-constellation-Bootes-arcturus",
        )

        db.session.add(arcturus)
        db.session.commit()
        arcturus_id = arcturus.id

        checking_b = create_account(
            user_id=arcturus_id,
            account_type="checking",
            currency="USD",
            opening_balance=Decimal("5000.00"),
        )

        savings_b = create_account(
            user_id=arcturus_id,
            account_type="savings",
            currency="USD",
            opening_balance=Decimal("0.00"),
        )
        checking_b_id = checking_b.id
        savings_b_id = savings_b.id


        # -------- Transfer -------- #
        transfer_money(
            user_id=betelgeuse_id,
            from_account_id=checking_a_id,
            to_account_id=savings_a_id,
            idempotency_key=key,
            amount=Decimal("500.00"),
            reason="Save for car maintenance",
        )

        with pytest.raises(ValueError, match="Idempotency key conflicts with the existing transfer"):
            transfer_money(
                user_id=betelgeuse_id,             # Same user
                from_account_id=checking_a_id,     # Same source
                to_account_id=savings_b_id,        # Different destination
                idempotency_key=key,               # Same key
                amount=Decimal("500.00"),          # Same amount
                reason="Save for car maintenance", # Same reason
            )
        db.session.expire_all()

        # ------- Check if both new fresh account have their original amount ----------- #
        assert checking_b.balance == Decimal("5000.00")
        assert savings_b.balance == Decimal("0.00")


        # ------- Check the successful account ----------- #
        saved_checking = db.session.get(Account, checking_a_id)
        saved_savings = db.session.get(Account, savings_a_id)

        assert saved_checking is not None
        assert saved_savings is not None


        transfers = db.session.scalars(
            select(Transfer).where(Transfer.user_id == betelgeuse_id)
        ).all()

        assert len(transfers) == 1
        transfer = transfers[0]

        assert saved_checking.balance == Decimal("4500.00")
        assert saved_savings.balance == Decimal("500.00")
        assert transfer.from_account_id == checking_a_id
        assert transfer.to_account_id == savings_a_id
        assert transfer.amount == Decimal("500.00")
        assert transfer.idempotency_key == key
        assert transfer.reason == "Save for car maintenance"



def test_same_key_different_user_with_their_own_transfer(concurrent_app: Flask):
    with concurrent_app.app_context():
        key = "same_key_different-destination"

        betelgeuse = User(
            username="betelgeuse",
            email="betelgeuse@test.com",
            password_hash="betelgeuse_pass-hash",
            home_currency="TRY",
            location="650LY-orion-constellation-betelgeuse",
        )

        db.session.add(betelgeuse)
        db.session.commit()

        betelgeuse_id = betelgeuse.id

        # ---------- Account A ---------- #
        checking_a = create_account(
            user_id=betelgeuse_id,
            account_type="checking",
            currency="USD",
            opening_balance=Decimal("5000.00"),
        )

        savings_a = create_account(
            user_id=betelgeuse_id,
            account_type="savings",
            currency="USD",
            opening_balance=Decimal("0.00"),
        )


        checking_a_id = checking_a.id
        savings_a_id = savings_a.id


        # ---------- Account B ---------- #
        arcturus = User(
            username="arcturus",
            email="arcturus@test.com",
            password_hash="arcturus_pass-hash",
            home_currency="TRY",
            location="36.7LY-constellation-Bootes-arcturus",
        )

        db.session.add(arcturus)
        db.session.commit()
        arcturus_id = arcturus.id

        checking_b = create_account(
            user_id=arcturus_id,
            account_type="checking",
            currency="USD",
            opening_balance=Decimal("5000.00"),
        )

        savings_b = create_account(
            user_id=arcturus_id,
            account_type="savings",
            currency="USD",
            opening_balance=Decimal("0.00"),
        )
        checking_b_id = checking_b.id
        savings_b_id = savings_b.id


        # -------- Transfer -------- #
        transfer_a = transfer_money(
            user_id=betelgeuse_id,
            from_account_id=checking_a_id,
            to_account_id=savings_a_id,
            idempotency_key=key,
            amount=Decimal("500.00"),
            reason="Save for car maintenance",
        )

        transfer_b = transfer_money(
            user_id=arcturus_id,
            from_account_id=checking_b_id,
            to_account_id=savings_b_id,
            idempotency_key=key,
            amount=Decimal("500.00"),
            reason="Save for car maintenance",
        )

        assert transfer_a.id is not None
        assert transfer_b.id is not None
        assert transfer_a.id != transfer_b.id

        db.session.expire_all()

        # ------- Verify Balances ------- #
        saved_checking_a = db.session.get(Account, checking_a_id)
        saved_savings_a = db.session.get(Account, savings_a_id)
        assert saved_checking_a is not None
        assert saved_savings_a is not None
        assert saved_checking_a.balance == Decimal("4500.00")
        assert saved_savings_a.balance == Decimal("500.00")

        saved_checking_b = db.session.get(Account, checking_b_id)
        saved_savings_b = db.session.get(Account, savings_b_id)
        assert saved_checking_b is not None
        assert saved_savings_b is not None
        assert saved_checking_b.balance == Decimal("4500.00")
        assert saved_savings_b.balance == Decimal("500.00")

        # ------- Verify Transfer Records ------- #
        transfers = db.session.scalars(
            select(Transfer).where(
                Transfer.user_id.in_([betelgeuse_id, arcturus_id])
            )
        ).all()

        assert len(transfers) == 2

        transfers_by_user = {t.user_id: t for t in transfers}
        assert set(transfers_by_user.keys()) == {betelgeuse_id, arcturus_id}

        record_a = transfers_by_user[betelgeuse_id]
        assert record_a.id == transfer_a.id
        assert record_a.from_account_id == checking_a_id
        assert record_a.to_account_id == savings_a_id
        assert record_a.amount == Decimal("500.00")
        assert record_a.idempotency_key == key
        assert record_a.reason == "Save for car maintenance"

        record_b = transfers_by_user[arcturus_id]
        assert record_b.id == transfer_b.id
        assert record_b.from_account_id == checking_b_id
        assert record_b.to_account_id == savings_b_id
        assert record_b.amount == Decimal("500.00")
        assert record_b.idempotency_key == key
        assert record_b.reason == "Save for car maintenance"




"""
                                            Three important test
                                            
1. Destination reaches its maximum: two matching concurrent requests; one fills the destination, and the retry should resolve to the original transfer.
2. Genuine destination overflow: a new request that would exceed the limit must still be rejected, with balances unchanged.
3. Database lock or unexpected error: verify the service doesn’t report a transfer as successful when it cannot confirm one.

"""

def test_concurrent_retry_when_first_transfer_fills_destination(concurrent_app: Flask) -> None:
    with concurrent_app.app_context():
        engine = db.engine

        vega = User(
            username="TestUser",
            email="TestUser@test.com",
            password_hash="TestUser_pass-hash",
            home_currency="TRY",
            location="25LY-northern-constellation-Lyra-vega",
        )

        db.session.add(vega)
        db.session.commit()

        vega_id = vega.id

        checking = create_account(
            user_id=vega_id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
        )

        savings = create_account(
            user_id=vega_id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("9_999_999_499.99"),
        )

        checking_id = checking.id
        savings_id = savings.id
        key: str = "Race-request-2"

        barrier = Barrier(2)
        worker_state = local()
        workers_at_debit: set[str] = set()

        def before_cursor_execute(conn, cursor, statement, parameters, context, executemany) -> None:
            if not getattr(worker_state, "is_worker", False):
                return

            if (
                    not getattr(worker_state, "debit_seen", False)
                    and statement.lstrip().upper().startswith("UPDATE")
            ):
                worker_state.debit_seen = True
                workers_at_debit.add(worker_state.name)
                barrier.wait(timeout=5)

        event.listen(engine, "before_cursor_execute", before_cursor_execute)

        balances_read: dict[str, Decimal] = {}
        results: dict[str, int] = {}
        errors: list[Exception] = []

        def worker(name: str, amount: Decimal) -> None:
            try:
                with concurrent_app.app_context():
                    account = db.session.get(Account, checking_id)
                    if account is None:
                        raise LookupError(f"Account not found")

                    balances_read[name] = account.balance
                    worker_state.is_worker = True
                    worker_state.name = name

                    transfer = transfer_money(
                        user_id=vega_id,
                        from_account_id=checking_id,
                        to_account_id=savings_id,
                        idempotency_key=key,
                        amount=amount,
                    )
                    results[name] = transfer.id

            except Exception as exc:
                errors.append(exc)

        thread_a = Thread(target=worker, args=("Thread_A", Decimal("500.00")))
        thread_b = Thread(target=worker, args=("Thread_B", Decimal("500.00")))

        try:
            thread_a.start()
            thread_b.start()
            thread_a.join(timeout=10)
            thread_b.join(timeout=10)

        finally:
            event.remove(engine, "before_cursor_execute", before_cursor_execute)

        assert workers_at_debit == {"Thread_A", "Thread_B"}
        assert not thread_a.is_alive()
        assert not thread_b.is_alive()

        assert not errors, f"Worker errors: {errors}"
        assert len(results) == 2
        assert results["Thread_A"] == results["Thread_B"]

        with concurrent_app.app_context():
            saved_checking = db.session.get(Account, checking_id)
            saved_savings = db.session.get(Account, savings_id)

            assert saved_checking is not None
            assert saved_savings is not None

            assert saved_checking.balance == Decimal("4500.00")
            assert saved_savings.balance == Decimal("9_999_999_999.99")

            transfers = db.session.scalars(
                select(Transfer)
                .where(Transfer.user_id == vega_id)
            ).all()

            assert len(transfers) == 1

            transfer = transfers[0]

            assert transfer.amount == Decimal("500.00")
            assert transfer.currency == "TRY"
            assert transfer.idempotency_key == key
            assert transfer.id == results["Thread_A"]



def test_locked_database_does_not_commit_transfer(concurrent_app: Flask) -> None:
    with concurrent_app.app_context():
        vega = User(
            username="TestUser",
            email="TestUser@test.com",
            password_hash="TestUser_pass-hash",
            home_currency="TRY",
            location="25LY-northern-constellation-Lyra-vega",
        )

        db.session.add(vega)
        db.session.commit()
        vega_id = vega.id

        checking = create_account(
            user_id=vega_id,
            account_type="checking",
            currency="TRY",
            opening_balance=Decimal("5000.00"),
        )

        savings = create_account(
            user_id=vega_id,
            account_type="savings",
            currency="TRY",
            opening_balance=Decimal("0.00"),
        )

        checking_id = checking.id
        savings_id = savings.id
        key: str = "OperationalError"

        with db.engine.connect() as connection_a:
            connection_a.exec_driver_sql("BEGIN IMMEDIATE")

            try:
                db.session.execute(text("PRAGMA busy_timeout = 100")) # 100 milliseconds of waiting
                with pytest.raises(OperationalError, match="locked"):
                    transfer_money(
                        user_id=vega_id,
                        from_account_id=checking_id,
                        to_account_id=savings_id,
                        idempotency_key=key,
                        amount=Decimal("500.00"),
                    )
            finally:
                connection_a.rollback()

        db.session.remove()

        saved_checking = db.session.get(Account, checking_id)
        saved_savings = db.session.get(Account, savings_id)

        assert saved_checking is not None
        assert saved_savings is not None
        assert saved_checking.balance == Decimal("5000.00")
        assert saved_savings.balance == Decimal("0.00")

        transfers = db.session.scalars(
            select(Transfer).where(Transfer.user_id == vega_id)
        ).all()

        assert len(transfers) == 0

































