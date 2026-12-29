# Verdict Escrow

A GenLayer Intelligent Contract that holds payment for freelance or AI-agent work and settles it with validator judgment.

A client deposits GEN against a plain-language spec and weighted acceptance criteria. The worker submits text, a public URL, or both. The client can accept, request one revision, or dispute. If the parties do not agree, validators independently fetch the deliverable, score each criterion, and the contract turns those scores into a **release**, **split**, or **refund**.

This is useful because ordinary escrow can hold money, but it cannot read a spec, open a URL, or decide whether the work is done. GenLayer can: the payout is an on-chain state change backed by independent validator re-execution, not a private chatbot answer.

## Why this design

Most "AI escrow" sketches ask a model for a single label (`release` / `refund` / `split`) and pay immediately. That is hard to audit and easy for one leader to game.

Verdict Escrow instead:

1. **Keeps the happy path cheap.** If the client is satisfied, `accept_deliverable` pays the worker with no LLM call.
2. **Scores criteria, then computes money in deterministic code.** Validators agree on 0 / 1 / 2 scores. The contract, not the model, converts weighted scores into basis points and a payout bucket.
3. **Protects both sides with clocks.** The worker must submit on time. The client gets a review window. If the client goes silent, anyone can trigger judgment. After judgment, funds stay locked through an appeal window.
4. **Makes appeals expensive and real.** An appeal posts a 10% bond and triggers a second independent judgment. The bond returns only if the payout bucket changes.
5. **Lets one deployment host many jobs.** Views cover a single job, a page of jobs, every job for an address, payout preview, and registry stats.

## Lifecycle

```
open ──submit──► submitted ──accept──► settled (worker paid in full)
  │                  │
  │                  ├── request_revision ──► revision ──submit──► submitted
  │                  ├── dispute ──► disputed ──judge──► judged
  │                  └── review window ends ──judge──► judged
  │
  ├── cancel (client, before submit)
  └── reclaim_expired (client, after submit deadline)

judged ──appeal + bond──► appealed ──resolve_appeal──► settled
  │
  ├── both parties waive_appeal ──settle──► settled
  └── appeal window ends ──settle──► settled
```

### Scoring and payout

Each criterion is a line of text, optionally with a weight:

```
The page names the product Verdict Escrow | 2
The page explains deposit, delivery, and judgment | 2
The page lists release, split, and refund | 1
```

Validators score each line:

| Score | Meaning |
| --- | --- |
| 2 | met |
| 1 | partial |
| 0 | unmet |

The contract computes:

```
worker_bps = 10000 * sum(score * weight) / (2 * sum(weight))
```

| `worker_bps` | Verdict | Payout |
| --- | --- | --- |
| 8000–10000 | `release` | 100% to the worker |
| 2001–7999 | `split` | `worker_bps` to the worker, remainder to the client |
| 0–2000 | `refund` | 100% to the client |

A client acceptance stores verdict `accepted` and pays 100% to the worker.

## Trust model

**What you trust**

- GenLayer consensus: a leader proposes scores; validators re-fetch the same URL, re-run the same scoring task, and accept only if they land in the same payout bucket and within 1500 bps.
- The contract's deterministic payout math. A leader cannot store a `release` that the scores do not support, because validators recompute `worker_bps` from the leader's scores.
- The parties' own signatures for accept, dispute, revision, appeal, and waiver.

**What you do not trust**

- A single LLM call.
- The leader's prose rationale. Rationales are stored for humans; consensus is on scores and the derived bucket.
- A mutable URL. Validators fetch the URL at judgment time. Prefer inline text, or a URL whose content will not change. A 4xx page is treated as missing evidence; a 5xx aborts so the call can be retried.

**Appeals.** The first judgment is not paid out immediately. Either party may appeal during the appeal window. The second judgment includes the appeal statement and rescores from evidence. If the bucket changes, the appellant recovers the bond. If it does not, the other party receives the bond.

**Deadlines** use the transaction timestamp. Every validator sees the same clock for a given transaction.

This contract is an experiment in automated settlement. It is not a court, not legal advice, and not a guarantee that every subjective brief will reach consensus.

## Equivalence Principle

Judgment uses a custom leader/validator pair (`gl.vm.run_nondet`):

1. **Leader** fetches the deliverable if a URL was submitted, asks the model to score each criterion, and returns scores, rationale, derived `worker_bps`, verdict bucket, and an evidence hash.
2. **Validator** repeats that work from scratch. It rejects the leader if:
   - the leader errored and the validator does not see the same class of error,
   - the leader's scores do not recompute to the leader's `worker_bps` and bucket,
   - the independently derived bucket differs,
   - or the two `worker_bps` values differ by more than 1500.

This is comparative validation. The validator does not merely check that the leader returned well-formed JSON.

## Project layout

```
contracts/verdict_escrow.py   Intelligent Contract
tests/direct/                 Direct-mode tests (mocked web and LLM)
requirements.txt
LICENSE                       MIT
```

## Local setup

Python 3.12+ is required.

```bash
python3 -m pip install -r requirements.txt
```

`genvm-linter` 0.12.0rc1 is pinned because current v0.4 contracts need a linter that understands `gl.contract.Contract`. `genlayer-test` 0.30.2 is the direct-mode runner.

### Lint

```bash
genvm-lint check contracts/verdict_escrow.py
```

### Test

```bash
GENVM_VERSION=v0.6.0-rc14 pytest tests/direct -v
```

Direct mode runs the contract in-process. Web and LLM calls are mocked. Validator logic is replayed with `direct_vm.run_validator()`. These tests do not need Docker or Studio.

## Deploy and try it in GenLayer Studio

The contract is pinned to the v0.4 runner that Studio currently ships:

```python
# v0.4.0
# { "Depends": "py-genlayer:kzybg95x1gn21dw72m7hyg0maaap04n4nx55j9yt6fkdqxtz6bz0" }
```

1. Open [https://studio.genlayer.com](https://studio.genlayer.com).
2. Create a new Intelligent Contract and paste `contracts/verdict_escrow.py`.
3. Deploy with **no constructor arguments**.
4. Use the faucet on two Studio accounts: one client, one worker.
5. Copy the worker address. In Studio, amounts are in wei (`1 GEN = 10^18`).

### Example: happy path

Client calls `open_job` and attaches `1000000000000000000` wei (1 GEN):

| Argument | Example |
| --- | --- |
| `worker` | worker account address |
| `title` | `Landing page` |
| `spec` | `Deliver a public landing page for the Verdict Escrow demo. The page must name the product, explain the escrow flow, and list the three payout outcomes.` |
| `criteria` | the three lines in the scoring section above |
| `submit_seconds` | `3600` |
| `review_seconds` | `3600` |
| `appeal_seconds` | `3600` |

The call returns a job id, starting at `"1"`.

Worker calls `submit_deliverable`:

| Argument | Example |
| --- | --- |
| `job_id` | `1` |
| `deliverable_text` | `Verdict Escrow is a GenLayer contract. A client deposits GEN, the worker delivers, and validators judge the work. Outcomes are release, split, or refund.` |
| `deliverable_url` | `` (empty) or a public `https://` URL |
| `note` | `First delivery` |

Client calls `accept_deliverable` with `job_id = 1`. Read `get_job("1")`: status `settled`, verdict `accepted`.

### Example: dispute and judgment

After a submission, the client calls `dispute("1", "The page never names the product.")`.

Anyone can then call `judge("1")`. Studio validators fetch any URL, score the criteria, and store the verdict. Funds stay locked until:

- both parties call `waive_appeal("1")` and anyone calls `settle("1")`, or
- `appeal_seconds` pass and anyone calls `settle("1")`.

To try a silent client, skip `dispute` and wait until `review_deadline`, then call `judge`.

### Example: appeal

After `judge`, the worker (or client) calls `appeal` with a statement and **exactly** `required_appeal_bond("1")` wei attached. For a 1 GEN job that bond is `100000000000000000` wei.

Anyone can then call `resolve_appeal("1")`. That second judgment settles the escrow and pays the bond.

### Useful views

| Method | Purpose |
| --- | --- |
| `get_job(job_id)` | Full job record, including scores, rationale, and deadlines |
| `list_jobs(offset, limit)` | Page through jobs (`limit` 1–50) |
| `jobs_for(party)` | Jobs where the address is client or worker |
| `preview_payout(job_id)` | Worker/client amounts implied by the stored verdict |
| `required_appeal_bond(job_id)` | Bond needed to appeal |
| `get_stats()` | Counts and locked / released volume |
| `get_job_count()` | Number of jobs ever opened |

Windows must be at least 60 seconds so a Studio walkthrough can use short clocks if you want to test expiry without waiting an hour.

## Write methods

| Method | Who | Notes |
| --- | --- | --- |
| `open_job(...)` | anyone, payable | Client is the sender. Worker must be a different address. |
| `cancel_job(job_id)` | client | Only while status is `open`. Refunds the deposit. |
| `reclaim_expired(job_id)` | client | After the submit deadline if nothing usable was submitted. |
| `submit_deliverable(...)` | worker | Text, URL, or both. |
| `accept_deliverable(job_id)` | client | Pays the worker in full. No LLM. |
| `request_revision(job_id, note)` | client | Once per job. Clears the previous deliverable and opens a new submit window. |
| `dispute(job_id, note)` | client | During the review window. |
| `judge(job_id)` | anyone | After a dispute, or after the review window closes. |
| `appeal(job_id, statement)` | client or worker, payable | Bond must equal 10% of the escrow. |
| `resolve_appeal(job_id)` | anyone | Second judgment, then settlement. |
| `waive_appeal(job_id)` | client or worker | Both waivers unlock early `settle`. |
| `settle(job_id)` | anyone | After the appeal window or both waivers. |

## Limitations

- Judgment quality depends on the validator models and on how clearly the criteria are written. Vague specs produce noisy scores and more appeals.
- URL content is read at judgment time. If the worker edits the page after submitting, validators see the later page. Inline text is the stable option.
- The contract fetches URLs with HTTP GET. Heavy client-side pages may arrive as thin HTML. Put the actual work in the submitted text when that matters.
- `jobs_for` and `get_stats` scan the job list. That is fine for a Studio demo and a modest registry; it is not an indexer.
- Direct-mode tests mock the model and the web. They prove state transitions, payout math, access control, and the validator comparison rule. They do not prove that live Studio validators will agree on a particular real-world brief.
- Payouts are native GEN transfers to the client and worker addresses. There is no fee switch and no protocol treasury.
- One revision and one appeal are allowed. There is no multi-milestone schedule in this version.
- Studio balances are simulated. A successful Studio call shows the lifecycle; it is not a mainnet settlement.

## License

MIT. See [LICENSE](LICENSE).
