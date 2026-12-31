import base64
from unittest.mock import Mock

import pytest
from solders.hash import Hash
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.transaction import VersionedTransaction

from acedatacloud_x402 import SolanaKeypairSigner, create_x402_payment_handler
from acedatacloud_x402.signing import solana


@pytest.mark.parametrize("scheme", ["exact", "upto"])
def test_evm_receiver_pin_precedes_signing(scheme):
    signer = Mock()
    handler = create_x402_payment_handler(
        network="base", evm_signer=signer, expected_pay_to="0x" + "a" * 40
    )
    with pytest.raises(ValueError, match="Unexpected x402"):
        handler(
            {"accepts": [{"network": "eip155:8453", "scheme": scheme, "payTo": "0x" + "b" * 40}]}
        )
    signer.sign_typed_data.assert_not_called()


def test_vault_pda_and_case_sensitive_pin(monkeypatch):
    owner = Pubkey.find_program_address([b"x402-vault-v1"], Pubkey.from_bytes(bytes([9]) * 32))[0]
    assert not owner.is_on_curve()
    mint = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
    req = {
        "network": "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp",
        "scheme": "exact",
        "asset": mint,
        "amount": "10000000000",
        "payTo": str(owner),
        "extra": {"feePayer": str(Keypair().pubkey())},
    }
    handler = create_x402_payment_handler(
        network="solana",
        solana_signer=SolanaKeypairSigner.from_secret_key(bytes(Keypair())),
        expected_pay_to=str(owner),
    )
    accounts = Mock()
    monkeypatch.setattr(solana, "_assert_token_accounts_exist", accounts)
    monkeypatch.setattr(solana, "_get_latest_blockhash", lambda _: Hash.default())
    with pytest.raises(ValueError, match="Unexpected x402"):
        handler({"accepts": [{**req, "payTo": str(owner).lower()}]})
    accounts.assert_not_called()
    import json

    result = handler({"accepts": [req]})
    data = json.loads(base64.b64decode(result["headers"]["PAYMENT-SIGNATURE"]))
    tx = VersionedTransaction.from_bytes(base64.b64decode(data["payload"]["transaction"]))
    assert tx.message.account_keys[tx.message.instructions[2].accounts[2]] == solana._find_ata(
        owner, Pubkey.from_string(mint)
    )
