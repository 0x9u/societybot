from datetime import date

from cryptography.fernet import Fernet

from database import Claim, Transaction
from database.verify import needs_encrypting


def test_names_are_encrypted_in_the_database_and_readable_in_the_bot(monkeypatch):
    monkeypatch.setattr("database.verify.fernet", Fernet(Fernet.generate_key()))
    transaction = Transaction(type="DR", person="Ash").model_dump(by_alias=True)
    claim = Claim(guild_id=1, submitter_id=2, amount="5", claimant_name="Ash", supplier="s", description="d",
                  expense_date=date(2026, 1, 1), category="c", receipt_id="r").model_dump(by_alias=True)

    assert transaction["person"] != "Ash" and claim["claimant_name"] != "Ash"
    assert Transaction.model_validate(transaction).person == "Ash"
    assert Claim.model_validate(claim).claimant_name == "Ash"
    # what the startup migration relies on, so it never encrypts twice
    assert needs_encrypting("Ash") and not needs_encrypting(transaction["person"])
