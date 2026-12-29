# v0.4.0
# { "Depends": "py-genlayer:kzybg95x1gn21dw72m7hyg0maaap04n4nx55j9yt6fkdqxtz6bz0" }

"""Verdict Escrow — funded work settled by validator judgment.

A client locks GEN against a plain-language spec and weighted acceptance
criteria. The worker submits text, a URL, or both. The client may accept,
ask for one revision, or dispute. If the parties cannot agree, validators
independently fetch the deliverable, score each criterion, and the contract
turns those scores into a release, refund, or split. An appeal window and
a bonded second judgment sit in front of the payout.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json

import genlayer as gl
from genlayer.storage import DynArray, TreeMap
from genlayer.types import *


# ---------------------------------------------------------------------------
# Consensus and lifecycle constants
# ---------------------------------------------------------------------------

ERROR_EXPECTED = "[EXPECTED]"
ERROR_EXTERNAL = "[EXTERNAL]"
ERROR_TRANSIENT = "[TRANSIENT]"
ERROR_LLM = "[LLM_ERROR]"

STATUS_OPEN = "open"
STATUS_SUBMITTED = "submitted"
STATUS_REVISION = "revision"
STATUS_DISPUTED = "disputed"
STATUS_JUDGED = "judged"
STATUS_APPEALED = "appealed"
STATUS_SETTLED = "settled"
STATUS_CANCELLED = "cancelled"
STATUS_RECLAIMED = "reclaimed"

VERDICT_RELEASE = "release"
VERDICT_SPLIT = "split"
VERDICT_REFUND = "refund"
VERDICT_ACCEPTED = "accepted"

# Score 2 = met, 1 = partial, 0 = unmet. Payout uses the weighted average.
SCORE_MET = 2
SCORE_PARTIAL = 1
SCORE_UNMET = 0

# Full release at 80% of weighted points, full refund at 20% or below.
RELEASE_BPS = 8000
REFUND_BPS = 2000
BPS_TOLERANCE = 1500

MAX_CRITERIA = 8
MAX_TITLE = 120
MAX_SPEC = 4000
MAX_CRITERIA_TEXT = 2000
MAX_DELIVERABLE = 8000
MAX_URL = 500
MAX_NOTE = 1000
MAX_EVIDENCE = 12000

MIN_WINDOW = 60  # seconds; short enough to try in Studio
MAX_SUBMIT_WINDOW = 90 * 24 * 3600
MAX_REVIEW_WINDOW = 30 * 24 * 3600
MAX_APPEAL_WINDOW = 14 * 24 * 3600

APPEAL_BOND_BPS = 1000  # 10% of the escrowed amount
BPS_DENOM = 10000


@gl.storage.allow
@dataclass
class Job:
    """One funded engagement. Addresses are stored as hex strings."""

    job_id: str
    client: str
    worker: str
    title: str
    spec: str
    criteria: str
    amount: u256
    status: str
    created_at: u256
    submit_by: u256
    review_seconds: u256
    appeal_seconds: u256
    review_deadline: u256
    appeal_deadline: u256
    submitted_at: u256
    judged_at: u256
    deliverable_text: str
    deliverable_url: str
    worker_note: str
    client_note: str
    revision_used: bool
    appealer: str
    appeal_statement: str
    appeal_bond: u256
    client_waived_appeal: bool
    worker_waived_appeal: bool
    verdict: str
    worker_bps: u256
    rationale: str
    criteria_scores: str
    evidence_hash: str
    appeal_verdict: str
    appeal_rationale: str


def _now() -> int:
    """Transaction timestamp. Validators see the same clock."""
    return int(datetime.now(timezone.utc).timestamp())


def _hex(addr: Address) -> str:
    return addr.as_hex.lower()


def _parse_address(value: str) -> str:
    """Accept a 0x-prefixed address and store a lowercase hex form."""
    try:
        return _hex(Address(value))
    except Exception:
        raise gl.vm.UserError(f"{ERROR_EXPECTED} Invalid address")


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise gl.vm.UserError(f"{ERROR_EXPECTED} {message}")


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit]


def _parse_criteria(criteria: str) -> list:
    """Parse newline-separated criteria.

    Each line is either `description` or `description | weight`.
    Weights are integers from 1 to 10. Empty lines are ignored.
    """
    items = []
    for raw in criteria.splitlines():
        line = raw.strip()
        if not line:
            continue
        weight = 1
        text = line
        if "|" in line:
            left, right = line.rsplit("|", 1)
            right = right.strip()
            if right.isdigit():
                weight = int(right)
                text = left.strip()
        _require(len(text) > 0, "Each criterion needs a description")
        _require(1 <= weight <= 10, "Criterion weights must be between 1 and 10")
        items.append((text, weight))
    _require(len(items) >= 1, "Provide at least one acceptance criterion")
    _require(len(items) <= MAX_CRITERIA, "At most 8 acceptance criteria")
    return items


def _worker_bps(scores: list, weights: list) -> int:
    total_weight = 0
    earned = 0
    for score, weight in zip(scores, weights):
        total_weight += weight
        earned += int(score) * weight
    if total_weight == 0:
        return 0
    return (earned * BPS_DENOM) // (SCORE_MET * total_weight)


def _bucket(worker_bps: int) -> str:
    if worker_bps >= RELEASE_BPS:
        return VERDICT_RELEASE
    if worker_bps <= REFUND_BPS:
        return VERDICT_REFUND
    return VERDICT_SPLIT


def _payout_amounts(amount: int, verdict: str, worker_bps: int) -> tuple:
    """Return (worker_amount, client_amount) for a settled verdict."""
    if verdict == VERDICT_RELEASE or verdict == VERDICT_ACCEPTED:
        return amount, 0
    if verdict == VERDICT_REFUND:
        return 0, amount
    worker_amount = (amount * worker_bps) // BPS_DENOM
    return worker_amount, amount - worker_amount


def _error_text(err) -> str:
    if isinstance(err, gl.vm.UserError):
        data = err.data
        return data if isinstance(data, str) else str(data)
    if isinstance(err, gl.vm.VMError):
        return err.message
    return ""


def _handle_leader_error(leaders_res, leader_fn) -> bool:
    """Compare a failed leader run with an independent validator rerun."""
    leader_msg = _error_text(leaders_res)
    try:
        leader_fn()
        return False
    except gl.vm.UserError as exc:
        validator_msg = _error_text(exc)
        if validator_msg.startswith(ERROR_EXPECTED) or validator_msg.startswith(
            ERROR_EXTERNAL
        ):
            return validator_msg == leader_msg
        if validator_msg.startswith(ERROR_TRANSIENT) and leader_msg.startswith(
            ERROR_TRANSIENT
        ):
            return True
        return False
    except Exception:
        return False


def _parse_llm_json(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        raise gl.vm.UserError(f"{ERROR_LLM} LLM returned {type(raw).__name__}")
    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
        text = text.strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise gl.vm.UserError(f"{ERROR_LLM} LLM response was not JSON")
    try:
        parsed = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        raise gl.vm.UserError(f"{ERROR_LLM} LLM JSON could not be parsed")
    if not isinstance(parsed, dict):
        raise gl.vm.UserError(f"{ERROR_LLM} LLM JSON was not an object")
    return parsed


def _coerce_score(value) -> int:
    try:
        score = int(round(float(str(value).strip())))
    except (TypeError, ValueError):
        raise gl.vm.UserError(f"{ERROR_LLM} Non-numeric criterion score: {value}")
    if score < SCORE_UNMET or score > SCORE_MET:
        raise gl.vm.UserError(f"{ERROR_LLM} Criterion score out of range: {score}")
    return score


def _extract_scores(payload: dict, expected: int) -> list:
    raw_scores = payload.get("scores")
    if raw_scores is None:
        raw_scores = payload.get("criteria_scores")
    if not isinstance(raw_scores, list):
        raise gl.vm.UserError(f"{ERROR_LLM} Missing scores list")
    if len(raw_scores) != expected:
        raise gl.vm.UserError(
            f"{ERROR_LLM} Expected {expected} scores, got {len(raw_scores)}"
        )
    scores = []
    for item in raw_scores:
        if isinstance(item, dict):
            value = item.get("score", item.get("value"))
            scores.append(_coerce_score(value))
        else:
            scores.append(_coerce_score(item))
    return scores


def _fetch_url(url: str) -> str:
    """Fetch a deliverable URL. 4xx is evidence failure; 5xx is transient."""
    response = gl.nondet.web.get(url)
    status = int(response.status)
    if 400 <= status < 500:
        return f"[UNAVAILABLE] The deliverable URL returned HTTP {status}."
    if status >= 500:
        raise gl.vm.UserError(f"{ERROR_TRANSIENT} Deliverable URL returned HTTP {status}")
    body = response.body
    if body is None:
        return ""
    if isinstance(body, bytes):
        return body.decode("utf-8", errors="replace")
    return str(body)


def _build_evidence(deliverable_text: str, deliverable_url: str) -> str:
    parts = []
    if deliverable_text.strip():
        parts.append("Submitted text:\n" + deliverable_text.strip())
    if deliverable_url.strip():
        fetched = _fetch_url(deliverable_url.strip())
        parts.append(
            "Fetched URL (" + deliverable_url.strip() + "):\n" + _clip(fetched, MAX_EVIDENCE)
        )
    evidence = "\n\n".join(parts).strip()
    if not evidence:
        return "[EMPTY] No deliverable text or URL content was available."
    return _clip(evidence, MAX_EVIDENCE)


def _judgment_prompt(
    title: str,
    spec: str,
    criteria_items: list,
    evidence: str,
    worker_note: str,
    client_note: str,
    appeal_statement: str,
    previous_rationale: str,
) -> str:
    numbered = []
    for index, (text, weight) in enumerate(criteria_items, start=1):
        numbered.append(f"{index}. (weight {weight}) {text}")
    appeal_block = ""
    if appeal_statement.strip():
        appeal_block = (
            "\nThis is an appeal of an earlier judgment.\n"
            f"Previous rationale: {previous_rationale}\n"
            f"Appeal statement: {appeal_statement}\n"
            "Re-score from the evidence. Do not defer to the previous verdict.\n"
        )
    return f"""You are an impartial reviewer of freelance or AI-agent work.

Job title: {title}

Specification:
{spec}

Acceptance criteria:
{chr(10).join(numbered)}

Worker note: {worker_note or "(none)"}
Client note: {client_note or "(none)"}
{appeal_block}
Deliverable evidence:
{evidence}

Score every criterion independently:
- 2 if the criterion is met
- 1 if it is only partly met
- 0 if it is unmet or the evidence is missing

Return JSON only:
{{
  "scores": [<{len(criteria_items)} integers, each 0, 1, or 2>],
  "rationale": "<short explanation grounded in the evidence>"
}}
The scores array must follow the criterion order above.
"""


class VerdictEscrow(gl.contract.Contract):
    """Registry of verdict-escrow jobs."""

    jobs: TreeMap[str, Job]
    job_ids: DynArray[str]
    next_id: u256
    settled_count: u256
    released_volume: u256

    def __init__(self):
        self.next_id = u256(1)
        self.settled_count = u256(0)
        self.released_volume = u256(0)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _job(self, job_id: str) -> Job:
        _require(job_id in self.jobs, "Unknown job id")
        return self.jobs[job_id]

    def _sender(self) -> str:
        return _hex(gl.message.sender_address)

    def _pay(self, recipient_hex: str, amount: int) -> None:
        if amount <= 0:
            return
        gl.chain.Account(Address(recipient_hex)).emit_transfer(u256(amount))

    def _job_view(self, job: Job) -> dict:
        return {
            "job_id": job.job_id,
            "client": job.client,
            "worker": job.worker,
            "title": job.title,
            "spec": job.spec,
            "criteria": job.criteria,
            "amount": int(job.amount),
            "status": job.status,
            "created_at": int(job.created_at),
            "submit_by": int(job.submit_by),
            "review_seconds": int(job.review_seconds),
            "appeal_seconds": int(job.appeal_seconds),
            "review_deadline": int(job.review_deadline),
            "appeal_deadline": int(job.appeal_deadline),
            "submitted_at": int(job.submitted_at),
            "judged_at": int(job.judged_at),
            "deliverable_text": job.deliverable_text,
            "deliverable_url": job.deliverable_url,
            "worker_note": job.worker_note,
            "client_note": job.client_note,
            "revision_used": bool(job.revision_used),
            "appealer": job.appealer,
            "appeal_statement": job.appeal_statement,
            "appeal_bond": int(job.appeal_bond),
            "client_waived_appeal": bool(job.client_waived_appeal),
            "worker_waived_appeal": bool(job.worker_waived_appeal),
            "verdict": job.verdict,
            "worker_bps": int(job.worker_bps),
            "rationale": job.rationale,
            "criteria_scores": job.criteria_scores,
            "evidence_hash": job.evidence_hash,
            "appeal_verdict": job.appeal_verdict,
            "appeal_rationale": job.appeal_rationale,
        }

    def _settle_job(self, job: Job, verdict: str, worker_bps: int) -> None:
        amount = int(job.amount)
        worker_amount, client_amount = _payout_amounts(amount, verdict, worker_bps)
        self._pay(job.worker, worker_amount)
        self._pay(job.client, client_amount)
        job.status = STATUS_SETTLED
        job.verdict = verdict
        job.worker_bps = u256(worker_bps)
        self.settled_count = self.settled_count + u256(1)
        self.released_volume = self.released_volume + u256(worker_amount)
        self.jobs[job.job_id] = job

    def _run_judgment(self, job: Job, appeal_statement: str) -> dict:
        """Leader/validator judgment. Storage is copied out before the nondet block."""
        title = job.title
        spec = job.spec
        criteria_items = _parse_criteria(job.criteria)
        weights = [weight for _, weight in criteria_items]
        deliverable_text = job.deliverable_text
        deliverable_url = job.deliverable_url
        worker_note = job.worker_note
        client_note = job.client_note
        previous_rationale = job.rationale
        criterion_count = len(criteria_items)

        def leader_fn():
            evidence = _build_evidence(deliverable_text, deliverable_url)
            prompt = _judgment_prompt(
                title,
                spec,
                criteria_items,
                evidence,
                worker_note,
                client_note,
                appeal_statement,
                previous_rationale,
            )
            raw = gl.nondet.exec_prompt(prompt, response_format="json")
            payload = _parse_llm_json(raw)
            scores = _extract_scores(payload, criterion_count)
            rationale = str(payload.get("rationale", "")).strip()
            if not rationale:
                rationale = "No rationale provided."
            bps = _worker_bps(scores, weights)
            digest = hashlib.sha256(evidence.encode("utf-8")).hexdigest()
            return {
                "scores": scores,
                "worker_bps": bps,
                "verdict": _bucket(bps),
                "rationale": _clip(rationale, MAX_NOTE),
                "evidence_hash": digest,
            }

        def validator_fn(leaders_res: gl.vm.Result) -> bool:
            if not isinstance(leaders_res, gl.vm.Return):
                return _handle_leader_error(leaders_res, leader_fn)
            leader_data = leaders_res.calldata
            if not isinstance(leader_data, dict):
                return False
            try:
                validator_data = leader_fn()
            except Exception:
                return False
            leader_verdict = str(leader_data.get("verdict", ""))
            validator_verdict = str(validator_data.get("verdict", ""))
            if leader_verdict != validator_verdict:
                return False
            if leader_verdict not in (VERDICT_RELEASE, VERDICT_SPLIT, VERDICT_REFUND):
                return False
            try:
                leader_bps = int(leader_data.get("worker_bps"))
                validator_bps = int(validator_data.get("worker_bps"))
            except (TypeError, ValueError):
                return False
            # The contract recomputes the bucket from scores, so a leader
            # cannot smuggle a payout that the scores do not support.
            leader_scores = leader_data.get("scores")
            if not isinstance(leader_scores, list) or len(leader_scores) != criterion_count:
                return False
            try:
                recomputed = _worker_bps(
                    [_coerce_score(score) for score in leader_scores], weights
                )
            except Exception:
                return False
            if recomputed != leader_bps or _bucket(recomputed) != leader_verdict:
                return False
            if abs(leader_bps - validator_bps) > BPS_TOLERANCE:
                return False
            return True

        return gl.vm.run_nondet(leader_fn, validator_fn)

    def _apply_judgment(self, job: Job, result: dict, appeal: bool) -> None:
        scores = [int(score) for score in result["scores"]]
        weights = [weight for _, weight in _parse_criteria(job.criteria)]
        bps = _worker_bps(scores, weights)
        verdict = _bucket(bps)
        if appeal:
            job.appeal_verdict = verdict
            job.appeal_rationale = str(result.get("rationale", ""))
        job.verdict = verdict
        job.worker_bps = u256(bps)
        job.rationale = str(result.get("rationale", ""))
        job.criteria_scores = json.dumps(scores)
        job.evidence_hash = str(result.get("evidence_hash", ""))
        job.judged_at = u256(_now())

    # ------------------------------------------------------------------
    # Write methods
    # ------------------------------------------------------------------

    @gl.public.write.payable
    def open_job(
        self,
        worker: str,
        title: str,
        spec: str,
        criteria: str,
        submit_seconds: int,
        review_seconds: int,
        appeal_seconds: int,
    ) -> str:
        """Lock GEN and open a job for a designated worker. Returns the job id."""
        amount = int(gl.message.value)
        _require(amount > 0, "Deposit GEN to open a job")
        client = self._sender()
        worker_hex = _parse_address(worker)
        _require(worker_hex != client, "Client and worker must be different addresses")
        title = title.strip()
        spec = spec.strip()
        criteria = criteria.strip()
        _require(0 < len(title) <= MAX_TITLE, "Title is required and must be short")
        _require(0 < len(spec) <= MAX_SPEC, "Spec is required and must fit the limit")
        _require(
            0 < len(criteria) <= MAX_CRITERIA_TEXT,
            "Criteria are required and must fit the limit",
        )
        _parse_criteria(criteria)
        _require(
            MIN_WINDOW <= int(submit_seconds) <= MAX_SUBMIT_WINDOW,
            "submit_seconds is out of range",
        )
        _require(
            MIN_WINDOW <= int(review_seconds) <= MAX_REVIEW_WINDOW,
            "review_seconds is out of range",
        )
        _require(
            MIN_WINDOW <= int(appeal_seconds) <= MAX_APPEAL_WINDOW,
            "appeal_seconds is out of range",
        )

        now = _now()
        job_id = str(int(self.next_id))
        self.next_id = self.next_id + u256(1)
        job = Job(
            job_id=job_id,
            client=client,
            worker=worker_hex,
            title=title,
            spec=spec,
            criteria=criteria,
            amount=u256(amount),
            status=STATUS_OPEN,
            created_at=u256(now),
            submit_by=u256(now + int(submit_seconds)),
            review_seconds=u256(int(review_seconds)),
            appeal_seconds=u256(int(appeal_seconds)),
            review_deadline=u256(0),
            appeal_deadline=u256(0),
            submitted_at=u256(0),
            judged_at=u256(0),
            deliverable_text="",
            deliverable_url="",
            worker_note="",
            client_note="",
            revision_used=False,
            appealer="",
            appeal_statement="",
            appeal_bond=u256(0),
            client_waived_appeal=False,
            worker_waived_appeal=False,
            verdict="",
            worker_bps=u256(0),
            rationale="",
            criteria_scores="",
            evidence_hash="",
            appeal_verdict="",
            appeal_rationale="",
        )
        self.jobs[job_id] = job
        self.job_ids.append(job_id)
        return job_id

    @gl.public.write
    def cancel_job(self, job_id: str) -> None:
        """Client reclaims funds if the worker has not submitted."""
        job = self._job(job_id)
        _require(self._sender() == job.client, "Only the client can cancel")
        _require(job.status == STATUS_OPEN, "Only an unsubmitted job can be cancelled")
        amount = int(job.amount)
        job.amount = u256(0)
        job.status = STATUS_CANCELLED
        self.jobs[job_id] = job
        self._pay(job.client, amount)

    @gl.public.write
    def reclaim_expired(self, job_id: str) -> None:
        """Client reclaims funds after the worker misses the submission deadline."""
        job = self._job(job_id)
        _require(self._sender() == job.client, "Only the client can reclaim")
        _require(
            job.status in (STATUS_OPEN, STATUS_REVISION),
            "Job is not waiting on a submission",
        )
        _require(_now() > int(job.submit_by), "Submission deadline has not passed")
        amount = int(job.amount)
        job.amount = u256(0)
        job.status = STATUS_RECLAIMED
        self.jobs[job_id] = job
        self._pay(job.client, amount)

    @gl.public.write
    def submit_deliverable(
        self, job_id: str, deliverable_text: str, deliverable_url: str, note: str
    ) -> None:
        """Worker submits text, a URL, or both, before the submission deadline."""
        job = self._job(job_id)
        _require(self._sender() == job.worker, "Only the worker can submit")
        _require(
            job.status in (STATUS_OPEN, STATUS_REVISION),
            "Job is not accepting a submission",
        )
        _require(_now() <= int(job.submit_by), "Submission deadline has passed")
        text = deliverable_text.strip()
        url = deliverable_url.strip()
        note = note.strip()
        _require(len(text) <= MAX_DELIVERABLE, "Deliverable text is too long")
        _require(len(url) <= MAX_URL, "Deliverable URL is too long")
        _require(len(note) <= MAX_NOTE, "Note is too long")
        _require(len(text) > 0 or len(url) > 0, "Submit text, a URL, or both")
        if url:
            _require(
                url.startswith("https://") or url.startswith("http://"),
                "Deliverable URL must be http or https",
            )

        now = _now()
        job.deliverable_text = text
        job.deliverable_url = url
        job.worker_note = note
        job.submitted_at = u256(now)
        job.review_deadline = u256(now + int(job.review_seconds))
        job.status = STATUS_SUBMITTED
        self.jobs[job_id] = job

    @gl.public.write
    def accept_deliverable(self, job_id: str) -> None:
        """Client accepts the work and pays the worker in full. No LLM call."""
        job = self._job(job_id)
        _require(self._sender() == job.client, "Only the client can accept")
        _require(job.status == STATUS_SUBMITTED, "Nothing is waiting for acceptance")
        self._settle_job(job, VERDICT_ACCEPTED, BPS_DENOM)

    @gl.public.write
    def request_revision(self, job_id: str, note: str) -> None:
        """Client asks for one revision. The worker gets a fresh submission window."""
        job = self._job(job_id)
        _require(self._sender() == job.client, "Only the client can request a revision")
        _require(job.status == STATUS_SUBMITTED, "A revision can only follow a submission")
        _require(not job.revision_used, "The revision round has already been used")
        _require(_now() <= int(job.review_deadline), "The review window has closed")
        note = note.strip()
        _require(0 < len(note) <= MAX_NOTE, "Explain the requested revision")
        now = _now()
        job.client_note = note
        job.revision_used = True
        job.status = STATUS_REVISION
        job.submit_by = u256(now + int(job.review_seconds))
        job.deliverable_text = ""
        job.deliverable_url = ""
        self.jobs[job_id] = job

    @gl.public.write
    def dispute(self, job_id: str, note: str) -> None:
        """Client rejects the submission and asks validators to judge it."""
        job = self._job(job_id)
        _require(self._sender() == job.client, "Only the client can dispute")
        _require(job.status == STATUS_SUBMITTED, "Only a submission can be disputed")
        _require(_now() <= int(job.review_deadline), "The review window has closed")
        note = note.strip()
        _require(0 < len(note) <= MAX_NOTE, "Explain the dispute")
        job.client_note = note
        job.status = STATUS_DISPUTED
        self.jobs[job_id] = job

    @gl.public.write
    def judge(self, job_id: str) -> None:
        """Run validator judgment. Allowed after a dispute or a silent review window."""
        job = self._job(job_id)
        now = _now()
        if job.status == STATUS_DISPUTED:
            pass
        elif job.status == STATUS_SUBMITTED:
            _require(
                now > int(job.review_deadline),
                "Wait for a dispute or for the review window to close",
            )
        else:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Job is not ready for judgment")

        result = self._run_judgment(job, "")
        self._apply_judgment(job, result, appeal=False)
        job.status = STATUS_JUDGED
        job.appeal_deadline = u256(_now() + int(job.appeal_seconds))
        self.jobs[job_id] = job

    @gl.public.write.payable
    def appeal(self, job_id: str, statement: str) -> None:
        """Client or worker posts a bond and a statement during the appeal window."""
        job = self._job(job_id)
        sender = self._sender()
        _require(sender in (job.client, job.worker), "Only the client or worker can appeal")
        _require(job.status == STATUS_JUDGED, "Only a first judgment can be appealed")
        _require(_now() <= int(job.appeal_deadline), "The appeal window has closed")
        statement = statement.strip()
        _require(0 < len(statement) <= MAX_NOTE, "Appeal statement is required")
        bond_due = (int(job.amount) * APPEAL_BOND_BPS) // BPS_DENOM
        if bond_due < 1:
            bond_due = 1
        _require(int(gl.message.value) == bond_due, "Appeal bond must equal 10% of the escrow")
        job.appealer = sender
        job.appeal_statement = statement
        job.appeal_bond = u256(bond_due)
        job.status = STATUS_APPEALED
        self.jobs[job_id] = job

    @gl.public.write
    def resolve_appeal(self, job_id: str) -> None:
        """Re-judge an appealed job and settle. Bond returns only if the bucket changes."""
        job = self._job(job_id)
        _require(job.status == STATUS_APPEALED, "No appeal is waiting")
        first_verdict = job.verdict
        result = self._run_judgment(job, job.appeal_statement)
        self._apply_judgment(job, result, appeal=True)
        bond = int(job.appeal_bond)
        appealer = job.appealer
        other = job.worker if appealer == job.client else job.client
        # Settle the escrow first, then the bond, so a failed transfer cannot
        # leave the job marked settled while the escrow is still held.
        self._settle_job(job, job.verdict, int(job.worker_bps))
        job = self._job(job_id)
        if job.verdict != first_verdict:
            self._pay(appealer, bond)
        else:
            self._pay(other, bond)
        job.appeal_bond = u256(0)
        self.jobs[job_id] = job

    @gl.public.write
    def waive_appeal(self, job_id: str) -> None:
        """A party declines to appeal. When both waive, the job can settle early."""
        job = self._job(job_id)
        sender = self._sender()
        _require(job.status == STATUS_JUDGED, "Appeal waiver is only open after judgment")
        _require(sender in (job.client, job.worker), "Only the client or worker can waive")
        if sender == job.client:
            job.client_waived_appeal = True
        else:
            job.worker_waived_appeal = True
        self.jobs[job_id] = job

    @gl.public.write
    def settle(self, job_id: str) -> None:
        """Pay out a judged job after the appeal window, or after both waivers."""
        job = self._job(job_id)
        _require(job.status == STATUS_JUDGED, "Job is not waiting to settle")
        both_waived = job.client_waived_appeal and job.worker_waived_appeal
        _require(
            both_waived or _now() > int(job.appeal_deadline),
            "Appeal window is still open",
        )
        self._settle_job(job, job.verdict, int(job.worker_bps))

    # ------------------------------------------------------------------
    # Views
    # ------------------------------------------------------------------

    @gl.public.view
    def get_job(self, job_id: str) -> dict:
        return self._job_view(self._job(job_id))

    @gl.public.view
    def get_job_count(self) -> int:
        return len(self.job_ids)

    @gl.public.view
    def list_jobs(self, offset: int, limit: int) -> list:
        _require(offset >= 0, "offset must be >= 0")
        _require(1 <= limit <= 50, "limit must be between 1 and 50")
        ids = list(self.job_ids)
        selected = ids[offset : offset + limit]
        return [self._job_view(self.jobs[job_id]) for job_id in selected]

    @gl.public.view
    def jobs_for(self, party: str) -> list:
        party_hex = _parse_address(party)
        matched = []
        for job_id in self.job_ids:
            job = self.jobs[job_id]
            if job.client == party_hex or job.worker == party_hex:
                matched.append(self._job_view(job))
        return matched

    @gl.public.view
    def preview_payout(self, job_id: str) -> dict:
        """Show how the stored verdict would split the escrow, without paying."""
        job = self._job(job_id)
        if job.verdict == "":
            return {
                "ready": False,
                "verdict": "",
                "worker_bps": 0,
                "worker_amount": 0,
                "client_amount": 0,
            }
        worker_amount, client_amount = _payout_amounts(
            int(job.amount), job.verdict, int(job.worker_bps)
        )
        return {
            "ready": True,
            "verdict": job.verdict,
            "worker_bps": int(job.worker_bps),
            "worker_amount": worker_amount,
            "client_amount": client_amount,
        }

    @gl.public.view
    def required_appeal_bond(self, job_id: str) -> int:
        job = self._job(job_id)
        bond = (int(job.amount) * APPEAL_BOND_BPS) // BPS_DENOM
        return bond if bond >= 1 else 1

    @gl.public.view
    def get_stats(self) -> dict:
        open_jobs = 0
        locked = 0
        for job_id in self.job_ids:
            job = self.jobs[job_id]
            if job.status not in (
                STATUS_SETTLED,
                STATUS_CANCELLED,
                STATUS_RECLAIMED,
            ):
                open_jobs += 1
                locked += int(job.amount) + int(job.appeal_bond)
        return {
            "job_count": len(self.job_ids),
            "open_jobs": open_jobs,
            "settled_count": int(self.settled_count),
            "locked_amount": locked,
            "released_volume": int(self.released_volume),
        }
