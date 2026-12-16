import sqlite3
from decimal import Decimal

from sqlalchemy.engine import cursor

from app.models import Transfer, db, Account
from sqlalchemy import select, update, true
from sqlalchemy.exc import IntegrityError
from app.services.accounts.account_service import (
    integer_validator, string_validator, decimal_validator, MAX_ACCOUNT_BALANCE,
)


def transfer_money(user_id: int, from_account_id: int, to_account_id: int,
                   amount: Decimal, idempotency_key: str, reason: str | None = None) -> Transfer:
    # Step 1: Validate IDs and key.
    if not integer_validator(user_id):
        raise ValueError("Invalid user ID")

    if not integer_validator(from_account_id):
        raise ValueError("Invalid from account ID")

    if not integer_validator(to_account_id):
        raise ValueError("Invalid to account ID")

    if not is_valid_idempotency_key(idempotency_key):
        raise ValueError("Invalid idempotency key")

    # Step 2: Validate amount and reason.
    if not decimal_validator(amount) or amount <= 0:
        raise ValueError("Invalid transfer amount")

    if reason is not None and not string_validator(reason, 200):
        raise ValueError("Invalid reason")

    # Step 3: Check the accounts are different.
    if from_account_id == to_account_id:
        raise ValueError("Account IDs cannot be the same")

    # Step 4: Normalize the reason.
    normalized_reason = reason.strip() if reason is not None else None

    # Step 5: Look for an existing transfer with this user's key.
    existing_transfer = find_transfer_by_key(user_id, idempotency_key)

    if existing_transfer is not None:
        ensure_transfer_matches_request(existing_transfer, from_account_id, to_account_id, amount, normalized_reason)
        return existing_transfer

    # Step 6: Verify accounts and ownership.
    from_account = get_owned_account(user_id, from_account_id)
    to_account = get_owned_account(user_id, to_account_id)

    if from_account is None or to_account is None:
        raise LookupError("Account does not exist or does not belong to user.")

    # Step 5: Validate transfer rules.
    # Both Accounts must use the same currency.
    if not is_same_currency(from_account, to_account):
        raise ValueError("Currencies are different.")

    # Step 6: Execute the transfer atomically.
    try:
        # Update both Account balances.
        result = db.session.execute(
            update(Account)
            .where(
                Account.id == from_account_id,
                Account.user_id == user_id,
                Account.balance >= amount,
            )
            .values(
                balance=Account.balance - amount
            )
        )

        if result.rowcount != 1:
            db.session.rollback()

            existing_transfer = find_transfer_by_key(user_id, idempotency_key)

            if existing_transfer is not None:
                ensure_transfer_matches_request(existing_transfer, from_account_id, to_account_id, amount, normalized_reason)
                return existing_transfer

            raise ValueError("Insufficient funds.")

        # Credit the destination Account only if its balance
        # will remain within the maximum supported limit.
        second_result = db.session.execute(
            update(Account)
            .where(
                Account.id == to_account_id,
                Account.user_id == user_id,
                Account.balance <= MAX_ACCOUNT_BALANCE - amount,
            )
            .values(
                balance=Account.balance + amount
            )
        )

        # ------------------------------------------------------------------------
        # The important part is the order:
        #   1. Roll back the debit from this unsuccessful attempt.
        #   2. Look up the key again in case the other request committed.
        #   3. If found, compare its details before returning it.
        #   4. If not found, preserve the genuine destination-maximum error.
        # ------------------------------------------------------------------------
        if second_result.rowcount != 1:
            # Undo this attempt's debit before checking for an earlier transfer.
            db.session.rollback()

            existing_transfer = find_transfer_by_key(user_id, idempotency_key)
            if existing_transfer is not None:
                ensure_transfer_matches_request(existing_transfer, from_account_id, to_account_id, amount, normalized_reason)
                return existing_transfer

            raise ValueError("Destination balance exceeds the maximum.")

        # Create the historical transfer record.
        transfer = Transfer(
            user_id=user_id,
            idempotency_key=idempotency_key,
            from_account_id=from_account.id,
            to_account_id=to_account.id,
            amount=amount,
            currency=from_account.currency,
            reason=normalized_reason,
        )

        db.session.add(transfer)

        # Persist all changes together.
        db.session.commit()



    except IntegrityError as exc:
        db.session.rollback()

        if not is_duplicate_idempotency_key_error(exc):
            raise

        existing_transfer = find_transfer_by_key(user_id, idempotency_key)
        if existing_transfer is None:
            raise

        ensure_transfer_matches_request(existing_transfer, from_account_id, to_account_id, amount, normalized_reason)

        return existing_transfer

    except Exception:
        db.session.rollback()
        raise

    return transfer


# ------------------- Helper functions ------------------- #
def get_owned_account(user_id: int, account_id: int) -> Account | None:
    """Return an Account only when it belongs to the given user."""
    return db.session.scalar(
        select(Account).where(
            Account.id == account_id,
            Account.user_id == user_id,
        )
    )



def is_same_currency(from_account: Account, to_account: Account) -> bool:
    return from_account.currency == to_account.currency



def is_valid_idempotency_key(key: object) -> bool:
    """
    Key should be string and shouldn't be empty or longer than 64 characters.
    In addition, it shouldn't have any whitespace anywhere. Example:

    >>> Key        |    Result    |    Why
    >>> "ABC"      |    True      |    Nonempty, short enough, no surrounding spaces
    >>> "A" * 64   |    True      |	   Right length
    >>> ""         |    False     |	   Empty
    >>> " ABC "	   |    False     |	   Surrounding spaces
    >>> " "		   |    False     |	   Surrounding whitespace
    >>> "A" * 65   |    False     |	   Too long
    >>> "AB C"     |    False     |	   Space inside the string
    >>> None       |    False     |	   There is None

    :param key: accept string or any type argument as input.
    :return: True if key is string, it is 1 to 64 character long otherwise False.
    """
    if not isinstance(key, str):
        return False
    return bool(key) and len(key) <= 64 and not any(char.isspace() for char in key)



def find_transfer_by_key(user_id: int, idempotency_key: str) -> Transfer | None:
    """Retrieve a transfer matching the given user ID and idempotency key.

    Args:
        user_id: The ID of the user who initiated the transfer.
        idempotency_key: The unique key used to prevent duplicate transfers.

    Returns:
        The matching Transfer object if found, otherwise None.
    """
    stmt = select(Transfer).where(
        Transfer.user_id == user_id,
        Transfer.idempotency_key == idempotency_key,
    )
    return db.session.scalar(stmt)



def ensure_transfer_matches_request(transfer: Transfer, from_account_id: int, to_account_id: int,
                                    amount: Decimal, normalized_reason: str | None) -> None:
    if transfer.from_account_id != from_account_id:
        raise ValueError("Idempotency key conflicts with the existing transfer.")
    if transfer.to_account_id != to_account_id:
        raise ValueError("Idempotency key conflicts with the existing transfer.")
    if transfer.amount != amount:
        raise ValueError("Idempotency key conflicts with the existing transfer.")
    if transfer.reason != normalized_reason:
        raise ValueError("Idempotency key conflicts with the existing transfer.")



def is_duplicate_idempotency_key_error(exc: IntegrityError) -> bool:
    original = exc.orig

    if not isinstance(original, sqlite3.IntegrityError):
        return False

    if getattr(original, "sqlite_errorcode", None) != sqlite3.SQLITE_CONSTRAINT_UNIQUE:
        return False

    # Check that this is the idempotency-key constraint.
    return str(original) == "UNIQUE constraint failed: transfers.user_id, transfers.idempotency_key"



