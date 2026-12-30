"""Judgment, appeal, and validator-consensus tests with mocked LLM/web calls."""

from tests.direct.conftest import (
    AMOUNT,
    GOOD_TEXT,
    WEAK_TEXT,
    mock_scores,
    open_sample_job,
    submit_text,
)


def _dispute_ready(contract, direct_vm, client, worker, text=GOOD_TEXT):
    job_id = open_sample_job(contract, direct_vm, client, worker)
    submit_text(contract, direct_vm, worker, job_id, text=text)
    direct_vm.sender = client
    contract.dispute(job_id, "The delivery does not match the acceptance criteria.")
    return job_id


def test_cannot_judge_during_review_without_dispute(
    direct_vm, direct_deploy, direct_alice, direct_bob
):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = open_sample_job(contract, direct_vm, direct_alice, direct_bob)
    submit_text(contract, direct_vm, direct_bob, job_id)
    with direct_vm.expect_revert("review window"):
        contract.judge(job_id)


def test_judge_release_after_dispute(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = _dispute_ready(contract, direct_vm, direct_alice, direct_bob)
    mock_scores(direct_vm, [2, 2, 2], "All criteria are met.")
    contract.judge(job_id)

    job = contract.get_job(job_id)
    assert job["status"] == "judged"
    assert job["verdict"] == "release"
    assert job["worker_bps"] == 10000
    assert job["criteria_scores"] == "[2, 2, 2]"
    assert "All criteria" in job["rationale"]
    assert job["evidence_hash"]
    assert direct_vm.run_validator() is True


def test_judge_refund_for_weak_delivery(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = _dispute_ready(contract, direct_vm, direct_alice, direct_bob, text=WEAK_TEXT)
    mock_scores(direct_vm, [0, 0, 0], "The page does not address the spec.")
    contract.judge(job_id)
    job = contract.get_job(job_id)
    assert job["verdict"] == "refund"
    assert job["worker_bps"] == 0


def test_judge_split_for_partial_delivery(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = _dispute_ready(contract, direct_vm, direct_alice, direct_bob)
    # weights 2,2,1: scores 2,1,0 => earned 4+2+0=6, max 10, bps=6000 => split
    mock_scores(direct_vm, [2, 1, 0], "Name is present, flow is partial, outcomes missing.")
    contract.judge(job_id)
    job = contract.get_job(job_id)
    assert job["verdict"] == "split"
    # The 6000 bps score picks the verdict. The verdict alone sets the payout.
    assert job["worker_bps"] == 5000
    preview = contract.preview_payout(job_id)
    assert preview["worker_amount"] == AMOUNT // 2
    assert preview["client_amount"] == AMOUNT - preview["worker_amount"]


def test_silent_client_allows_judgment_after_review_window(
    direct_vm, direct_deploy, direct_alice, direct_bob
):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = open_sample_job(contract, direct_vm, direct_alice, direct_bob)
    submit_text(contract, direct_vm, direct_bob, job_id)
    direct_vm.warp("2099-01-01T00:00:00Z")
    mock_scores(direct_vm, [2, 2, 2])
    direct_vm.sender = direct_bob
    contract.judge(job_id)
    assert contract.get_job(job_id)["status"] == "judged"


def test_url_deliverable_is_fetched(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = open_sample_job(contract, direct_vm, direct_alice, direct_bob)
    submit_text(
        contract,
        direct_vm,
        direct_bob,
        job_id,
        text="",
        url="https://example.com/verdict-escrow",
    )
    direct_vm.sender = direct_alice
    contract.dispute(job_id, "Please verify the live page.")
    direct_vm.mock_web(
        r".*example\.com/verdict-escrow.*",
        {"status": 200, "body": GOOD_TEXT},
    )
    mock_scores(direct_vm, [2, 2, 2], "The fetched page meets the criteria.")
    contract.judge(job_id)
    assert contract.get_job(job_id)["verdict"] == "release"


def test_malformed_llm_scores_revert(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = _dispute_ready(contract, direct_vm, direct_alice, direct_bob)
    mock_scores(direct_vm, [2, 2], "too few scores")
    with direct_vm.expect_revert("Expected 3 scores"):
        contract.judge(job_id)


def test_settle_after_appeal_window(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = _dispute_ready(contract, direct_vm, direct_alice, direct_bob)
    mock_scores(direct_vm, [2, 1, 0])
    contract.judge(job_id)

    with direct_vm.expect_revert("Appeal window is still open"):
        contract.settle(job_id)

    direct_vm.warp("2099-01-01T00:00:00Z")
    contract.settle(job_id)
    job = contract.get_job(job_id)
    assert job["status"] == "settled"
    assert job["verdict"] == "split"


def test_both_parties_can_waive_appeal(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = _dispute_ready(contract, direct_vm, direct_alice, direct_bob)
    mock_scores(direct_vm, [2, 2, 2])
    contract.judge(job_id)

    direct_vm.sender = direct_alice
    contract.waive_appeal(job_id)
    with direct_vm.expect_revert("Appeal window is still open"):
        contract.settle(job_id)

    direct_vm.sender = direct_bob
    contract.waive_appeal(job_id)
    contract.settle(job_id)
    assert contract.get_job(job_id)["status"] == "settled"


def test_appeal_requires_exact_bond(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = _dispute_ready(contract, direct_vm, direct_alice, direct_bob)
    mock_scores(direct_vm, [0, 0, 0])
    contract.judge(job_id)

    bond = contract.required_appeal_bond(job_id)
    assert bond == AMOUNT // 10

    direct_vm.sender = direct_bob
    direct_vm.value = bond - 1
    with direct_vm.expect_revert("Appeal bond"):
        contract.appeal(job_id, "The page was complete; please rescore.")
    direct_vm.value = 0


def test_successful_appeal_changes_bucket(
    direct_vm, direct_deploy, direct_alice, direct_bob
):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = _dispute_ready(contract, direct_vm, direct_alice, direct_bob, text=WEAK_TEXT)
    mock_scores(direct_vm, [0, 0, 0], "First pass found nothing.")
    contract.judge(job_id)
    assert contract.get_job(job_id)["verdict"] == "refund"

    bond = contract.required_appeal_bond(job_id)
    direct_vm.sender = direct_bob
    direct_vm.value = bond
    contract.appeal(job_id, "The submitted text was ignored. Please rescore.")
    direct_vm.value = 0
    assert contract.get_job(job_id)["status"] == "appealed"

    direct_vm.clear_mocks()
    mock_scores(direct_vm, [2, 2, 2], "On appeal the criteria are met.")
    contract.resolve_appeal(job_id)
    job = contract.get_job(job_id)
    assert job["status"] == "settled"
    assert job["verdict"] == "release"
    assert job["appeal_verdict"] == "release"
    assert job["appeal_bond"] == 0


def test_failed_appeal_keeps_original_bucket(
    direct_vm, direct_deploy, direct_alice, direct_bob
):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = _dispute_ready(contract, direct_vm, direct_alice, direct_bob)
    mock_scores(direct_vm, [2, 2, 2], "Complete.")
    contract.judge(job_id)

    bond = contract.required_appeal_bond(job_id)
    direct_vm.sender = direct_alice
    direct_vm.value = bond
    contract.appeal(job_id, "I still think this should be refunded.")
    direct_vm.value = 0

    direct_vm.clear_mocks()
    mock_scores(direct_vm, [2, 2, 1], "Still a release.")
    contract.resolve_appeal(job_id)
    job = contract.get_job(job_id)
    assert job["status"] == "settled"
    assert job["verdict"] == "release"


def test_validator_disagrees_when_bucket_changes(
    direct_vm, direct_deploy, direct_alice, direct_bob
):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = _dispute_ready(contract, direct_vm, direct_alice, direct_bob)
    mock_scores(direct_vm, [2, 2, 2], "Leader thinks this is complete.")
    contract.judge(job_id)
    assert direct_vm.run_validator() is True

    direct_vm.clear_mocks()
    mock_scores(direct_vm, [0, 0, 0], "Validator thinks this fails.")
    assert direct_vm.run_validator() is False


def test_validator_accepts_different_scores_with_same_verdict(
    direct_vm, direct_deploy, direct_alice, direct_bob
):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = _dispute_ready(contract, direct_vm, direct_alice, direct_bob)
    mock_scores(direct_vm, [2, 1, 0])  # 6000 bps, split
    contract.judge(job_id)

    direct_vm.clear_mocks()
    mock_scores(direct_vm, [2, 1, 1])  # 7000 bps, still split
    assert direct_vm.run_validator() is True


def test_stranger_cannot_appeal(direct_vm, direct_deploy, direct_alice, direct_bob, direct_charlie):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = _dispute_ready(contract, direct_vm, direct_alice, direct_bob)
    mock_scores(direct_vm, [2, 2, 2])
    contract.judge(job_id)
    bond = contract.required_appeal_bond(job_id)
    direct_vm.sender = direct_charlie
    direct_vm.value = bond
    with direct_vm.expect_revert("Only the client or worker"):
        contract.appeal(job_id, "I am not a party.")
    direct_vm.value = 0
