"""Shared helpers for Verdict Escrow direct-mode tests.

Do not import genlayer at module import time. The SDK is only on sys.path
after direct_deploy loads a contract.
"""

from datetime import datetime, timezone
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


# ---------------------------------------------------------------------------
# Helpers for payouts, clocks, dead links, and prompt capture
# ---------------------------------------------------------------------------

DAY = 24 * 3600
URL = "https://example.com/work"
# Weights 5/4/1 allow scores worth exactly 4000 and 5500 bps.
DRIFT_CRITERIA = "Names the product | 5\nExplains the flow | 4\nLists outcomes | 1"
SCORES_4000 = [0, 2, 0]
SCORES_5500 = [2, 0, 1]


def warp_to(direct_vm, unix_seconds):
    moment = datetime.fromtimestamp(int(unix_seconds), timezone.utc)
    direct_vm.warp(moment.strftime("%Y-%m-%dT%H:%M:%SZ"))


def record_transfers(direct_vm):
    """Record native transfers the contract emits as (recipient, amount)."""
    sent = []

    def hook(_vm, request):
        message = request.get("EmitExternalMessage")
        if message is not None:
            sent.append((to_hex(message["address"]), int(message["value"])))
        return None

    direct_vm._gl_call_hook = hook
    return sent


def break_link(direct_vm, kind):
    """Make every page fetch fail with an HTTP status or a load error."""
    if kind == "load_error":
        direct_vm._live_web_handler = lambda _data: {
            "error": {"causes": ["WEBPAGE_LOAD_FAILED"], "ctx": {}}
        }
    else:
        direct_vm.mock_web(r".*example\.com.*", {"status": kind, "body": "server error"})


def capture_prompts(direct_vm, scores):
    """Answer every prompt with fixed scores and keep the prompt text."""
    prompts = []

    def handler(data):
        prompts.append(data["prompt"])
        return {"ok": json.dumps({"scores": scores, "rationale": "captured"})}

    direct_vm._live_llm_handler = handler
    return prompts


def open_job(contract, direct_vm, client, worker, criteria=CRITERIA, spec=SPEC, title="Landing page"):
    direct_vm.sender = client
    direct_vm.value = AMOUNT
    job_id = contract.open_job(
        to_hex(worker), title, spec, criteria, SUBMIT_SECONDS, REVIEW_SECONDS, APPEAL_SECONDS
    )
    direct_vm.value = 0
    return job_id


def disputed_job(
    contract, direct_vm, client, worker, criteria=CRITERIA, text=GOOD_TEXT, url="", note="Please judge."
):
    job_id = open_job(contract, direct_vm, client, worker, criteria)
    submit_text(contract, direct_vm, worker, job_id, text=text, url=url)
    direct_vm.sender = client
    contract.dispute(job_id, note)
    return job_id


def file_appeal(contract, direct_vm, party, job_id, statement="Please rescore."):
    direct_vm.sender = party
    direct_vm.value = contract.required_appeal_bond(job_id)
    contract.appeal(job_id, statement)
    direct_vm.value = 0


def waive_and_settle(contract, direct_vm, client, worker, job_id):
    for party in (client, worker):
        direct_vm.sender = party
        contract.waive_appeal(job_id)
    contract.settle(job_id)
