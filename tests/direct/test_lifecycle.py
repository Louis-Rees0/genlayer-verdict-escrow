"""Deterministic lifecycle tests: funding, submission, deadlines, views."""

from tests.direct.conftest import (
    AMOUNT,
    CRITERIA,
    GOOD_TEXT,
    SPEC,
    open_sample_job,
    submit_text,
    to_hex,
)


def test_open_job_records_terms(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = open_sample_job(contract, direct_vm, direct_alice, direct_bob)

    job = contract.get_job(job_id)
    assert job["job_id"] == "1"
    assert job["client"] == to_hex(direct_alice)
    assert job["worker"] == to_hex(direct_bob)
    assert job["status"] == "open"
    assert job["amount"] == AMOUNT
    assert job["title"] == "Landing page"
    assert job["spec"] == SPEC
    assert job["criteria"] == CRITERIA.strip()
    assert contract.get_job_count() == 1
    stats = contract.get_stats()
    assert stats["job_count"] == 1
    assert stats["open_jobs"] == 1
    assert stats["locked_amount"] == AMOUNT


def test_open_job_requires_deposit(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/verdict_escrow.py")
    direct_vm.sender = direct_alice
    direct_vm.value = 0
    with direct_vm.expect_revert("Deposit GEN"):
        contract.open_job(
            to_hex(direct_bob),
            "Landing page",
            SPEC,
            CRITERIA,
            3600,
            3600,
            3600,
        )


def test_open_job_rejects_self_deal(direct_vm, direct_deploy, direct_alice):
    contract = direct_deploy("contracts/verdict_escrow.py")
    direct_vm.sender = direct_alice
    direct_vm.value = AMOUNT
    with direct_vm.expect_revert("different addresses"):
        contract.open_job(
            to_hex(direct_alice),
            "Landing page",
            SPEC,
            CRITERIA,
            3600,
            3600,
            3600,
        )


def test_open_job_rejects_bad_criteria(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/verdict_escrow.py")
    direct_vm.sender = direct_alice
    direct_vm.value = AMOUNT
    with direct_vm.expect_revert("Criteria are required"):
        contract.open_job(
            to_hex(direct_bob),
            "Landing page",
            SPEC,
            "   \n  ",
            3600,
            3600,
            3600,
        )


def test_only_worker_can_submit(direct_vm, direct_deploy, direct_alice, direct_bob, direct_charlie):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = open_sample_job(contract, direct_vm, direct_alice, direct_bob)
    direct_vm.sender = direct_charlie
    with direct_vm.expect_revert("Only the worker"):
        contract.submit_deliverable(job_id, GOOD_TEXT, "", "nope")


def test_submit_and_accept_happy_path(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = open_sample_job(contract, direct_vm, direct_alice, direct_bob)
    submit_text(contract, direct_vm, direct_bob, job_id)

    job = contract.get_job(job_id)
    assert job["status"] == "submitted"
    assert job["deliverable_text"] == GOOD_TEXT

    direct_vm.sender = direct_alice
    contract.accept_deliverable(job_id)
    job = contract.get_job(job_id)
    assert job["status"] == "settled"
    assert job["verdict"] == "accepted"
    assert job["worker_bps"] == 10000
    preview = contract.preview_payout(job_id)
    assert preview["worker_amount"] == AMOUNT
    assert preview["client_amount"] == 0
    stats = contract.get_stats()
    assert stats["settled_count"] == 1
    assert stats["released_volume"] == AMOUNT
    assert stats["open_jobs"] == 0


def test_client_can_cancel_before_submission(
    direct_vm, direct_deploy, direct_alice, direct_bob
):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = open_sample_job(contract, direct_vm, direct_alice, direct_bob)
    direct_vm.sender = direct_alice
    contract.cancel_job(job_id)
    job = contract.get_job(job_id)
    assert job["status"] == "cancelled"
    assert job["amount"] == 0


def test_worker_cannot_cancel(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = open_sample_job(contract, direct_vm, direct_alice, direct_bob)
    direct_vm.sender = direct_bob
    with direct_vm.expect_revert("Only the client"):
        contract.cancel_job(job_id)


def test_reclaim_after_missed_deadline(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = open_sample_job(contract, direct_vm, direct_alice, direct_bob)
    direct_vm.warp("2099-01-01T00:00:00Z")
    direct_vm.sender = direct_alice
    contract.reclaim_expired(job_id)
    assert contract.get_job(job_id)["status"] == "reclaimed"


def test_cannot_reclaim_before_deadline(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = open_sample_job(contract, direct_vm, direct_alice, direct_bob)
    direct_vm.sender = direct_alice
    with direct_vm.expect_revert("deadline has not passed"):
        contract.reclaim_expired(job_id)


def test_revision_round_then_resubmit(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = open_sample_job(contract, direct_vm, direct_alice, direct_bob)
    submit_text(contract, direct_vm, direct_bob, job_id, text="draft only")

    direct_vm.sender = direct_alice
    contract.request_revision(job_id, "Please name the product and the three outcomes.")
    job = contract.get_job(job_id)
    assert job["status"] == "revision"
    assert job["revision_used"] is True
    assert job["deliverable_text"] == ""

    submit_text(contract, direct_vm, direct_bob, job_id, text=GOOD_TEXT)
    assert contract.get_job(job_id)["status"] == "submitted"

    direct_vm.sender = direct_alice
    with direct_vm.expect_revert("already been used"):
        contract.request_revision(job_id, "another round")


def test_jobs_for_and_list(direct_vm, direct_deploy, direct_alice, direct_bob, direct_charlie):
    contract = direct_deploy("contracts/verdict_escrow.py")
    open_sample_job(contract, direct_vm, direct_alice, direct_bob)
    open_sample_job(contract, direct_vm, direct_charlie, direct_bob)

    listed = contract.list_jobs(0, 10)
    assert len(listed) == 2
    alice_jobs = contract.jobs_for(to_hex(direct_alice))
    bob_jobs = contract.jobs_for(to_hex(direct_bob))
    charlie_jobs = contract.jobs_for(to_hex(direct_charlie))
    assert len(alice_jobs) == 1
    assert len(bob_jobs) == 2
    assert len(charlie_jobs) == 1


def test_submit_requires_text_or_url(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/verdict_escrow.py")
    job_id = open_sample_job(contract, direct_vm, direct_alice, direct_bob)
    direct_vm.sender = direct_bob
    with direct_vm.expect_revert("Submit text"):
        contract.submit_deliverable(job_id, "  ", "", "empty")
