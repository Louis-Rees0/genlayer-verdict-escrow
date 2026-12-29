"""Shared helpers for Verdict Escrow direct-mode tests.

Do not import genlayer at module import time. The SDK is only on sys.path
after direct_deploy loads a contract.
"""

import json


AMOUNT = 10**18  # 1 GEN in wei
SUBMIT_SECONDS = 3600
REVIEW_SECONDS = 3600
APPEAL_SECONDS = 3600

SPEC = (
    "Deliver a public landing page for the Verdict Escrow demo. "
    "The page must name the product, explain the escrow flow, and list the three payout outcomes."
)
CRITERIA = (
    "The page names the product Verdict Escrow | 2\n"
    "The page explains deposit, delivery, and judgment | 2\n"
    "The page lists release, split, and refund | 1\n"
)
GOOD_TEXT = (
    "Verdict Escrow is a GenLayer contract. A client deposits GEN, the worker "
    "delivers, and validators judge the work. Outcomes are release, split, or refund."
)
WEAK_TEXT = "Hello world. This is a blank page with no product details."


def llm_json(payload) -> str:
    """Wrap a JSON LLM reply for genlayer-test 0.30.x mock decoding."""
    return json.dumps(json.dumps(payload))


def to_hex(addr) -> str:
    """Normalize fixture addresses (bytes) and Address objects to 0x hex."""
    if hasattr(addr, "as_hex"):
        return addr.as_hex.lower()
    if isinstance(addr, (bytes, bytearray)):
        return "0x" + bytes(addr).hex()
    text = str(addr)
    if text.startswith("0x"):
        return text.lower()
    raise TypeError(f"Unsupported address value: {addr!r}")


def open_sample_job(contract, direct_vm, client, worker, amount=AMOUNT):
    direct_vm.sender = client
    direct_vm.value = amount
    job_id = contract.open_job(
        to_hex(worker),
        "Landing page",
        SPEC,
        CRITERIA,
        SUBMIT_SECONDS,
        REVIEW_SECONDS,
        APPEAL_SECONDS,
    )
    direct_vm.value = 0
    return job_id


def submit_text(contract, direct_vm, worker, job_id, text=GOOD_TEXT, url="", note="done"):
    direct_vm.sender = worker
    direct_vm.value = 0
    contract.submit_deliverable(job_id, text, url, note)


def mock_scores(direct_vm, scores, rationale="Scored against the criteria."):
    direct_vm.mock_llm(
        r".*impartial reviewer of freelance or AI-agent work.*",
        llm_json({"scores": scores, "rationale": rationale}),
    )
