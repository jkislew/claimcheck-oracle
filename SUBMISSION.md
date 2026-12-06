# Portal submission — ready to paste

Category: **Builders → Intelligent Contracts**

Below are the exact field texts for the GenLayer Portal contribution form.
Replace `https://github.com/jkislew/claimcheck-oracle` with the public GitHub repository URL once the code is
pushed, and `0xEE41E6136c9655fC222cBC24937A8DE223c674CE` with the deployed Studio contract
address once deployed.

---

## Title

ClaimCheck — a consensus fact-verdict oracle primitive for GenLayer

## Short description (≤1000 characters)

A reusable GenLayer Intelligent Contract that turns any factual claim plus
1–3 public source URLs into an on-chain consensus verdict. Validators
independently fetch the sources and classify each source's stance
(supports / refutes / silent, with evidence quotes); a deterministic gate
derives SUPPORTED, REFUTED, or UNRESOLVED from the agreed stance sets, and
other contracts read the result with one get_verdict call. Built for
prediction-market resolution, parametric insurance triggers, bounty gates,
and news tagging — any flow that needs "is this claim true?" answered by a
network instead of one server. Includes a one-time challenge flow that
re-judges a claim with new sources.

## Long description

**The problem.** On-chain applications constantly need real-world facts:
did the proposal pass, did the product ship, was the event reported? Today
those answers come from one server, one admin key, or one maintainer's
availability — a single point of trust (and failure) inside otherwise
trust-minimized systems.

**The primitive.** ClaimCheck turns "is this claim true?" into a
standalone, reusable Intelligent Contract:

- Anyone submits a factual claim (10–500 characters) with 1–3 public
  source URLs. Input is validated deterministically: length bounds, URL
  shape, no duplicates. The claim gets a sequential id and starts `OPEN`.
- On `judge_claim`, validators **independently fetch every source** and
  classify each source's stance toward the claim with an LLM —
  `supports`, `refutes`, or `silent` — with a short evidence quote.
  Consensus uses a custom equivalence rule (`gl.vm.run_nondet_unsafe`):
  the leader's result stands only if each validator's own re-judgment
  produces the **identical verdict AND the identical set of supporting
  sources AND the identical set of refuting sources**. Quotes are never
  compared — verdicts and per-source stance facts are what consumers act
  on, so those are what consensus pins down.
- The verdict is never taken from the LLM's declared verdict field. A
  deterministic **post-gate**, applied identically on both sides, derives
  it from the stance sets: `SUPPORTED` requires ≥1 supporting source and
  0 refuting ones, `REFUTED` the mirror image, anything else
  (conflicts, all-silent, unreachable pages) is `UNRESOLVED`. An LLM that
  declares "SUPPORTED" while classifying no source as supporting yields a
  stored `UNRESOLVED`. The LLM proposes stances; arithmetic disposes.
- A `JUDGED` claim can be **challenged exactly once** with at least one
  genuinely new source URL: the claim is re-judged over the combined
  source set (originals are re-read, so corrections and retractions count)
  and the verdict may flip. After the challenge the claim is `FINAL` —
  final enough for downstream contracts to settle on.
- Consumers integrate with one view call, `get_verdict(id)`;
  `get_claim(id)` exposes the full audit trail (per-source stances and
  evidence quotes), and `list_claim_ids_by_status` enumerates the
  `OPEN → JUDGED → FINAL` state machine.

**Why it is reusable.** One deployment hosts any number of claims; the
contract is domain-agnostic and moves no funds — it produces one portable
fact that prediction markets, parametric insurance, bounty gates, and
news taggers can each consume in their own way. It is deliberately
distinct from escrow-style contracts: no deliverables, no payouts, just a
verdict over public evidence.

**Quality signals.** Readable, commented source following the official
IntelligentOracle conventions (pinned GenVM runner header, defensive LLM
JSON parsing, string-stored enums); a 13-test Direct Mode suite with the
official genlayer-test framework — all passing — covering submission and
validation, `SUPPORTED` / `REFUTED` / `UNRESOLVED` storage, the
deterministic gate downgrade, validator disagreement on stance facts
(`run_validator()` returning `False`), the challenge flip to `FINAL`,
rejection of second/source-less challenges, and judge guards. The README
documents the state machine, the equivalence rule, Studio deployment
steps, and the primitive's limitations honestly (public-URL sources,
judgment quality bounded by claim phrasing, one challenge by design).

## Evidence / links

- Repository: `https://github.com/jkislew/claimcheck-oracle`
- Contract (GenLayer Studio): `0xEE41E6136c9655fC222cBC24937A8DE223c674CE`
