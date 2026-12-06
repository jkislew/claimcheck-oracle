# ClaimCheck

A reusable **fact-verdict oracle primitive** for GenLayer Intelligent Contracts.

Anyone submits a factual claim with 1–3 public source URLs. GenLayer
validators then **independently fetch the sources and classify each
source's stance toward the claim** — supports, refutes, or silent, with a
short evidence quote — and a deterministic gate derives the verdict
(`SUPPORTED` / `REFUTED` / `UNRESOLVED`) from the agreed stances. The
verdict lives on-chain, where any other contract or frontend can read it
with one view call.

This is the missing "is this claim true?" layer for flows where the answer
is a judgment over public evidence, not a hash: today those flows trust one
server, one admin key, or one maintainer's availability to say what
happened.

## Who reuses this

- **Prediction markets** — resolve markets on real-world statements
  ("the proposal passed", "the product shipped") by reading `get_verdict`
  instead of appointing a single resolver.
- **Parametric insurance** — trigger payouts on publicly reported events
  (flight bans, weather records, service outages) once a claim about the
  event reaches `SUPPORTED`.
- **Bounty and grant gates** — release a prize only when a claim about the
  delivered milestone ("the audit report is published") checks out against
  public sources.
- **News and content tagging** — tag articles, posts, or dataset entries
  with a network-produced verdict instead of a platform's private label.

Deploy one contract and host any number of claims inside it, or deploy a
fresh instance per application — the contract holds no global state beyond
the claims themselves and an id counter.

## How it works

### Flow

1. **Submit** — anyone calls `submit_claim(claim_text, sources_json)` with
   a claim of 10–500 characters and a JSON list of 1–3 public source URLs
   (duplicates and non-URLs are rejected deterministically). The claim
   receives the next sequential id and starts `OPEN`.
2. **Judge** — anyone calls `judge_claim(id)`. Validators fetch the
   sources and classify their stances (see *Consensus* below); the
   consensus result is applied by deterministic code: the verdict and the
   per-source stance/quote trail are stored, and the claim moves to
   `JUDGED`.
3. **Challenge** — a `JUDGED` claim may be challenged **exactly once** via
   `challenge_claim(id, extra_sources_json)`, which requires at least one
   **new** source URL not already attached to the claim (combined set
   capped at 5 sources). The claim is re-judged over the combined set —
   original sources are re-read too, so a corrected or retracted story is
   re-classified — and the verdict may flip. After the challenge judgment
   the claim is `FINAL` and can never be judged or challenged again.
4. **Consume** — other builders read `get_verdict(id)` (one call:
   `SUPPORTED` / `REFUTED` / `UNRESOLVED`, or `""` while still `OPEN`),
   `get_claim(id)` for the full record including the stance/quote audit
   trail, `get_claim_count()`, and `list_claim_ids_by_status(status)` to
   enumerate claims in each state.

### State machine

```
Claim:  OPEN ──judge_claim──▶ JUDGED ──challenge_claim──▶ FINAL
                              (one challenge, ≥1 new source,
                               re-judged over the combined set)
```

### Consensus: the equivalence rule

Judging "does this source support the claim?" is non-deterministic — two
honest reviewers phrase their reasoning differently. This contract
therefore never compares free text. It pins consensus to **decision
fields**:

- The leader fetches every source (`gl.nondet.web.render`) and asks an LLM
  to classify **each source's stance** (supports / refutes / silent) with a
  short evidence quote copied from the source.
- Each validator **independently re-fetches the same sources and re-runs
  the same classification** (custom validator via
  `gl.vm.run_nondet_unsafe`, following the docs' "independent verification
  is required" rule — a validator that only checks the leader's JSON shape
  is not consensus).
- The leader's result is accepted only if **the verdicts are identical AND
  the sets of sources classified as supporting are identical AND the sets
  classified as refuting are identical**. Evidence quotes are deliberately
  NOT compared — wording differs between models; verdicts and per-source
  stance facts are what downstream contracts consume, so those are what
  consensus pins down.
- The verdict itself is never taken from the LLM's declared verdict field.
  A deterministic **post-gate**, applied identically by the leader and
  every validator to their own stance extraction, derives it:
  `SUPPORTED` requires ≥1 supporting source and 0 refuting ones,
  `REFUTED` the mirror image, and anything else — conflicting sources,
  all-silent sources, unreachable pages — is `UNRESOLVED`. An LLM that
  declares "SUPPORTED" while classifying no source as supporting produces
  a stored `UNRESOLVED`, not a stored false verdict. The LLM proposes
  stances; arithmetic disposes.

Because sources are identified by URL, "source B refutes" denotes the same
fact for the leader, every validator, and every consumer — which is what
makes stance-level agreement a meaningful, checkable fact instead of a
vibe.

## Contract API

| Method | Type | Caller | Purpose |
| --- | --- | --- | --- |
| `submit_claim(claim_text, sources_json)` | write | anyone | Submit a claim (10–500 chars) with 1–3 source URLs (JSON list); returns the sequential claim id |
| `judge_claim(claim_id)` | write | anyone | Run consensus judgment of an `OPEN` claim; stores verdict + stance trail, moves it to `JUDGED` |
| `challenge_claim(claim_id, extra_sources_json)` | write | anyone | One-time challenge of a `JUDGED` claim with ≥1 new source URL; re-judges over the combined set, moves it to `FINAL` |
| `get_claim(claim_id)` | view | — | Full record: submitter, text, sources, status, verdict, per-source stances + quotes, challenged flag, creation date |
| `get_verdict(claim_id)` | view | — | `SUPPORTED` / `REFUTED` / `UNRESOLVED`, or `""` while `OPEN` — the one-call integration point |
| `get_claim_count()` | view | — | Number of claims submitted so far |
| `list_claim_ids_by_status(status)` | view | — | Claim ids (strings, submission order) in `OPEN`, `JUDGED`, or `FINAL` |

## Deploy on GenLayer Studio (Studio Next / Bradbury)

1. Open GenLayer Studio and create a new contract file with the contents
   of `contracts/claimcheck_oracle.py`. Keep the first line intact — it
   pins the GenVM runner (`py-genlayer:1jb45aa8…`); unversioned `test` /
   `latest` aliases are rejected by the network.
2. Deploy the contract (constructor takes no arguments — note the explicit
   `__init__` in the source: the current SDK schema loader requires one,
   and it is also where the claim id counter is initialized). Fund your
   Studio account from the testnet faucet first if needed.
3. Submit a claim, e.g.
   `submit_claim("The city council approved the new bridge budget on Tuesday.", "[\"https://news-a.example.com/bridge-story\"]")`.
4. Call `judge_claim(1)` from any account and wait for validator
   consensus; read the outcome with `get_verdict(1)` / `get_claim(1)`.
5. Optionally challenge once with a new source:
   `challenge_claim(1, "[\"https://news-b.example.com/bridge-report\"]")`.

## Tests

The suite uses the official **genlayer-test** framework in **Direct Mode**
(in-process execution, mocked web/LLM, captured-validator replay):

```bash
python3 -m venv .venv
.venv/bin/pip install genlayer-test
.venv/bin/python -m pytest tests/ -v
```

Current status: **13 tests, all passing** (verified locally 2026-12-06,
genlayer-test 0.29.2, genvm v0.2.12 runner). Coverage:

- submission with sequential ids, per-claim submitter recording, and all
  view functions (`get_claim`, `get_verdict`, `get_claim_count`,
  `list_claim_ids_by_status`) returning the stored data;
- input validation: claim length bounds, source count bounds, non-URL
  sources, duplicate sources — all rejected deterministically;
- the consensus happy paths: a supporting source stores `SUPPORTED`
  (with the stance and evidence quote in the audit trail), a refuting
  source stores `REFUTED`, plus `run_validator()` confirming the
  validator **agrees** with the leader under identical evidence;
- conflicting sources and all-silent sources both storing `UNRESOLVED`;
- the deterministic gate downgrading an LLM-declared "SUPPORTED" with no
  supporting source to a stored `UNRESOLVED`;
- a validator whose judge extracts different stance facts **disagrees**
  (`run_validator()` returns `False`) — the equivalence rule itself is
  under test, not just the happy outcome;
- the challenge flow: a new refuting source flips `SUPPORTED` →
  `REFUTED` and finalizes the claim; a second challenge is rejected;
  challenges without a genuinely new source (repeat URL, empty list,
  malformed URL) are rejected without touching the claim;
- judge guards: re-judging a judged claim and judging unknown ids are
  rejected.

Note: Direct Mode downloads the GenVM runner/SDK matching the contract's
pinned header on first run (cached under `~/.cache/gltest-direct`). If the
newest genvm release has renamed its release assets, seed the cache with
the `genvm-universal.tar.xz` from the v0.2.12 release, which contains this
runner. Studio Mode (`gltest` CLI against a local Studio) can run the same
scenarios end-to-end with real multi-validator consensus.

## Design notes and prior art

Patterns deliberately borrowed from the official material:

- **IntelligentOracle** (genlayerlabs/intelligent-oracle): pinned runner
  header, defensive JSON extraction from LLM output, `gl.vm.UserError` for
  contract-level reverts, string-stored status enums.
- **GenLayer docs — The Equivalence Principle**: custom validator with
  `run_nondet_unsafe`, partial-field matching on decision fields,
  independent re-execution instead of leader-output-only checks, explicit
  handling of `gl.vm.Return` vs error results.

ClaimCheck is a standalone primitive, distinct from a delivery-escrow
design: it moves no funds and judges no deliverables — it produces one
portable fact (a verdict over public sources) that other contracts
consume.

## Limitations (stated plainly)

- **Sources are public URLs.** Validators must be able to fetch them, so
  paywalled or access-controlled evidence needs a public snapshot page.
  Pages are truncated to 6,000 characters per source in the judging
  prompt, and evidence quotes to 300 characters.
- **Judgment quality is model quality.** The equivalence rule guarantees
  validators *agree* on the verdict and the stance sets; it cannot
  guarantee the shared judgment is wise. Claims phrased as single,
  checkable factual statements ("the council approved the budget") judge
  far more reliably than compound or opinionated ones. The contract
  enforces structure, not wisdom.
- **One challenge, by design.** The single-challenge rule keeps verdicts
  final enough for downstream contracts to settle on. Applications that
  need rolling re-evaluation should submit a fresh claim (cheap, and the
  id sequence gives a natural version history) rather than expect a
  mutable verdict.
- **An unreachable source counts as silent.** If every source fails to
  fetch on both sides, the agreed result is `UNRESOLVED` with all-silent
  stances; the challenge flow (with a reachable new source) is the
  recovery path. Date granularity for `created_at` is one calendar day.
