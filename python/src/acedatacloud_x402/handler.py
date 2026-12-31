"""SDK adapter: turn X402 credentials into a ``payment_handler`` for the SDK.

Compatible with both the sync and async :class:`AceDataCloud` clients in
the ``acedatacloud`` package. The returned callable matches the
``SyncPaymentHandler`` signature; the async client will happily await a
sync result too.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable, Sequence
from typing import Any

from .signing.evm import EVMAccountSigner, sign_evm_payment, sign_evm_upto_payment
from .signing.solana import SolanaKeypairSigner, sign_solana_payment
from .types import Network, PaymentRequirement, X402PaymentEnvelope

PaymentHandlerResult = dict[str, dict[str, str]]
NETWORK_ALIASES = {
    "base": "eip155:8453",
    "arbitrum": "eip155:42161",
    "solana": "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp",
}


def _encode_payment_header(envelope: X402PaymentEnvelope) -> str:
    serialized = json.dumps(envelope, separators=(",", ":"))
    return base64.b64encode(serialized.encode("utf-8")).decode("ascii")


def _select_requirement(
    accepts: Sequence[PaymentRequirement],
    network: str,
    *,
    prefer_scheme: str | None = None,
) -> PaymentRequirement | None:
    """Pick the best matching accept entry for ``network``.

    If ``prefer_scheme`` is provided and a match exists, that variant wins.
    Otherwise the first network match is returned (preserving server ordering).
    """
    matches = [req for req in accepts if req.get("network") == network]
    if not matches:
        return None
    if prefer_scheme:
        for req in matches:
            if req.get("scheme") == prefer_scheme:
                return req
    return matches[0]


def create_x402_payment_handler(
    *,
    network: Network,
    evm_signer: EVMAccountSigner | None = None,
    solana_signer: SolanaKeypairSigner | None = None,
    rpc_url: str | None = None,
    prefer_scheme: str | None = None,
    expected_pay_to: str | None = None,
) -> Callable[[dict[str, Any]], PaymentHandlerResult]:
    """Build a ``payment_handler`` function the SDK can invoke on 402.

    Args:
        network: Target payment network. The ``"solana"``, ``"base"``, and
            ``"arbitrum"`` aliases map to canonical CAIP-2 wire network IDs.
        evm_signer: Required for EVM networks.
        solana_signer: Required for ``solana``.
        rpc_url: Optional Solana RPC override.
        expected_pay_to: Independently verified receiver address for this network.
            For Solana use the vault owner PDA, not the token account.
        prefer_scheme: When the server offers multiple schemes for the chosen
            network, prefer this one (e.g. ``"upto"`` for chat APIs with
            metered billing, ``"exact"`` for fixed-price endpoints). Falls
            back to the first entry the server returns.

    Returns:
        A callable ``(ctx) -> {"headers": {"PAYMENT-SIGNATURE": "..."}}`` suitable
        for :class:`acedatacloud.AceDataCloud` /
        :class:`acedatacloud.AsyncAceDataCloud`.
    """
    canonical_network = NETWORK_ALIASES.get(network, network)
    if canonical_network not in NETWORK_ALIASES.values():
        raise ValueError(f"Unsupported payment network: {network}")
    is_solana = canonical_network.startswith("solana:")
    is_evm = canonical_network.startswith("eip155:")
    if is_solana and solana_signer is None:
        raise ValueError('solana_signer is required when network="solana"')
    if is_evm and evm_signer is None:
        raise ValueError(f'evm_signer is required when network="{network}"')

    if expected_pay_to is not None:
        pattern = r"0x[0-9a-fA-F]{40}" if is_evm else r"[1-9A-HJ-NP-Za-km-z]{32,44}"
        if not re.fullmatch(pattern, expected_pay_to) or expected_pay_to in {
            "0x" + "0" * 40,
            "1" * 32,
        }:
            raise ValueError("Invalid expected x402 receiver")

    def handler(ctx: dict[str, Any]) -> PaymentHandlerResult:
        accepts: Sequence[PaymentRequirement] = ctx.get("accepts") or []
        requirement = _select_requirement(accepts, canonical_network, prefer_scheme=prefer_scheme)
        if requirement is None:
            available = ", ".join(str(r.get("network")) for r in accepts) or "<none>"
            raise RuntimeError(
                f'X402: no payment requirement for network "{canonical_network}". '
                f"Available: {available}"
            )

        if expected_pay_to is not None:
            pay_to = requirement.get("payTo")
            if not isinstance(pay_to, str) or (
                pay_to.lower() != expected_pay_to.lower() if is_evm else pay_to != expected_pay_to
            ):
                raise ValueError("Unexpected x402 payment recipient")
            requirement = {**requirement, "payTo": expected_pay_to}

        if is_solana:
            assert solana_signer is not None  # guarded above
            envelope = sign_solana_payment(requirement, solana_signer, rpc_url=rpc_url)
        else:
            assert evm_signer is not None  # guarded above
            if requirement.get("scheme") == "upto":
                envelope = sign_evm_upto_payment(requirement, evm_signer)
            else:
                envelope = sign_evm_payment(requirement, evm_signer)

        return {"headers": {"PAYMENT-SIGNATURE": _encode_payment_header(envelope)}}

    return handler
