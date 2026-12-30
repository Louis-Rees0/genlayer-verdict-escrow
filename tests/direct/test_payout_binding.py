"""The payout must depend only on the verdict that validators agreed on."""

import pytest

from tests.direct.conftest import (
    AMOUNT,
    CRITERIA,
    DRIFT_CRITERIA,
    GOOD_TEXT,
    SCORES_4000,
    SCORES_5500,
    disputed_job,
    file_appeal,
    mock_scores,
    open_job,
    record_transfers,
    to_hex,
    waive_and_settle,
)

CONTRACT = "contracts/verdict_escrow.py"
HALF = AMOUNT // 2
BOND = AMOUNT // 10


@pytest.mark.parametrize(
    "leader,validator", [(SCORES_4000, SCORES_5500), (SCORES_5500, SCORES_4000)]
)
def test_split_pays_the_same_whichever_node_leads(
    direct_vm, direct_deploy, direct_alice, direct_bob, leader, validator
):
    """Regression: 4000 vs 5500 bps used to pass consensus and pay the leader's figure."""
    contract = direct_deploy(CONTRACT)
    sent = record_transfers(direct_vm)
    job_id = disputed_job(contract, direct_vm, direct_alice, direct_bob, DRIFT_CRITERIA)
    mock_scores(direct_vm, leader)
    contract.judge(job_id)

    direct_vm.clear_mocks()
    mock_scores(direct_vm, validator)
    assert direct_vm.run_validator() is True

    preview = contract.preview_payout(job_id)
    assert (preview["verdict"], preview["worker_bps"]) == ("split", 5000)
    assert (preview["worker_amount"], preview["client_amount"]) == (HALF, HALF)

    waive_and_settle(contract, direct_vm, direct_alice, direct_bob, job_id)
    assert sent == [(to_hex(direct_bob), HALF), (to_hex(direct_alice), HALF)]


@pytest.mark.parametrize(
    "leader,validator", [(SCORES_4000, SCORES_5500), (SCORES_5500, SCORES_4000)]
)
def test_appeal_split_pays_the_same_whichever_node_leads(
    direct_vm, direct_deploy, direct_alice, direct_bob, leader, validator
):
    contract = direct_deploy(CONTRACT)
    sent = record_transfers(direct_vm)
    job_id = disputed_job(contract, direct_vm, direct_alice, direct_bob, DRIFT_CRITERIA)
    mock_scores(direct_vm, [0, 0, 0])
    contract.judge(job_id)
    file_appeal(contract, direct_vm, direct_bob, job_id)

    direct_vm.clear_mocks()
    mock_scores(direct_vm, leader)
    contract.resolve_appeal(job_id)
    direct_vm.clear_mocks()
    mock_scores(direct_vm, validator)
    assert direct_vm.run_validator() is True

    # refund -> split changes the verdict, so the worker also recovers the bond.
    assert sent == [
        (to_hex(direct_bob), HALF),
        (to_hex(direct_alice), HALF),
        (to_hex(direct_bob), BOND),
    ]


@pytest.mark.parametrize(
    "scores,recipient", [([2, 2, 2], "worker"), ([0, 0, 0], "client")]
)
def test_release_and_refund_pay_one_side_in_full(
    direct_vm, direct_deploy, direct_alice, direct_bob, scores, recipient
):
    contract = direct_deploy(CONTRACT)
    sent = record_transfers(direct_vm)
    job_id = disputed_job(contract, direct_vm, direct_alice, direct_bob)
    mock_scores(direct_vm, scores)
    contract.judge(job_id)
    waive_and_settle(contract, direct_vm, direct_alice, direct_bob, job_id)
    party = direct_bob if recipient == "worker" else direct_alice
    assert sent == [(to_hex(party), AMOUNT)]


def test_failed_appeal_sends_bond_to_other_party(
    direct_vm, direct_deploy, direct_alice, direct_bob
):
    contract = direct_deploy(CONTRACT)
    sent = record_transfers(direct_vm)
    job_id = disputed_job(contract, direct_vm, direct_alice, direct_bob)
    mock_scores(direct_vm, [2, 2, 2])
    contract.judge(job_id)
    file_appeal(contract, direct_vm, direct_alice, job_id)
    contract.resolve_appeal(job_id)
    assert sent == [(to_hex(direct_bob), AMOUNT), (to_hex(direct_bob), BOND)]


def test_leader_verdict_must_match_its_own_scores(
    direct_vm, direct_deploy, direct_alice, direct_bob
):
    contract = direct_deploy(CONTRACT)
    job_id = disputed_job(contract, direct_vm, direct_alice, direct_bob)
    mock_scores(direct_vm, [2, 2, 2])
    contract.judge(job_id)
    forged = dict(direct_vm._captured_validators[-1][0], scores=[0, 0, 0])
    assert forged["verdict"] == "release"
    assert direct_vm.run_validator(leader_result=forged) is False


def test_one_line_criteria_match_multiline_criteria(
    direct_vm, direct_deploy, direct_alice, direct_bob
):
    """Studio inputs hold one line, so `;;` must separate criteria like a newline."""
    contract = direct_deploy(CONTRACT)
    one_line = " ;; ".join(CRITERIA.strip().splitlines())
    verdicts = []
    for criteria in (CRITERIA, one_line):
        job_id = disputed_job(
            contract, direct_vm, direct_alice, direct_bob, criteria, text=GOOD_TEXT
        )
        direct_vm.clear_mocks()
        mock_scores(direct_vm, [2, 1, 0])
        contract.judge(job_id)
        verdicts.append(contract.get_job(job_id)["verdict"])
    assert verdicts == ["split", "split"]


def test_one_line_criteria_still_limited_to_eight(
    direct_vm, direct_deploy, direct_alice, direct_bob
):
    contract = direct_deploy(CONTRACT)
    with direct_vm.expect_revert("At most 8"):
        open_job(contract, direct_vm, direct_alice, direct_bob, " ;; ".join(["x"] * 9))
