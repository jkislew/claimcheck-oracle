# v0.2.17
# { "Depends": "py-genlayer:1jb45aa8ynh2a9c9xn3b7qqh8sm5q93hwfp7jqmwsfhh8jpz09h6" }
r"""
ClaimCheck — a reusable fact-verdict oracle primitive for GenLayer.

Anyone submits a factual claim together with 1-3 public source URLs.
GenLayer validators then *independently* fetch the sources and judge, with
an LLM, what stance each source takes toward the claim (supports / refutes
/ silent, with a short evidence quote). Consensus is reached with a custom
equivalence rule (see `_evaluate_claim`):

  * the categorical verdict (SUPPORTED / REFUTED / UNRESOLVED) must match,
    AND
  * the set of sources classified as supporting must match exactly, AND
  * the set of sources classified as refuting must match exactly.

The verdict itself is never taken from the LLM's say-so: a deterministic
post-gate, applied identically by the leader and every validator, derives
it from the agreed stance sets — SUPPORTED requires at least one supporting
source and zero refuting ones, REFUTED the mirror image, and anything else
(conflicts, all-silent, unreachable sources) is UNRESOLVED.

The consensus verdict is stored on-chain, so other builders can consume it
with a plain view call (`get_verdict`): prediction markets resolving
outcomes, parametric insurance triggers, bounty gates that pay only when a
public fact checks out, news tagging, and any flow that needs "is this
claim true?" answered by a network instead of one server.

State machine
-------------
Claim:  OPEN -> JUDGED -> FINAL
        (judge_claim moves OPEN -> JUDGED; one optional challenge, which
        re-judges the claim over its original sources plus at least one
        new source, moves JUDGED -> FINAL; FINAL is terminal)

Only deterministic code writes verdicts or state. The LLM proposes
per-source stances; validators verify them against independently fetched
sources; the gate and the state machine apply the outcome.
"""

import json
from dataclasses import dataclass
from datetime import datetime

from genlayer import *
import genlayer.gl as gl


# ---------------------------------------------------------------------------
# Storage records. Enum-like values are stored as plain strings because Enum
# payloads are not natively encoded in GenVM storage.
# ---------------------------------------------------------------------------

@allow_storage
@dataclass
class Claim:
    submitter: str      # hex address of the submitting party
    text: str           # the factual claim being checked
    sources_json: str   # JSON list of source URLs (grows on challenge)
    status: str         # OPEN | JUDGED | FINAL
    verdict: str        # "" until judged, then SUPPORTED | REFUTED | UNRESOLVED
    stances_json: str   # JSON list of {"url", "stance", "quote"} (audit trail)
    challenged: u256    # 0 until the single allowed challenge has been used
    created_at: str     # ISO date the claim was submitted


# Claim statuses
_CS_OPEN = "OPEN"
_CS_JUDGED = "JUDGED"
_CS_FINAL = "FINAL"

# Verdicts produced by the deterministic gate over consensus stances
_V_SUPPORTED = "SUPPORTED"
_V_REFUTED = "REFUTED"
_V_UNRESOLVED = "UNRESOLVED"

# Per-source stances produced by the non-deterministic evaluation
_S_SUPPORTS = "supports"
_S_REFUTES = "refutes"
_S_SILENT = "silent"

_MIN_CLAIM_CHARS = 10
_MAX_CLAIM_CHARS = 500
_MAX_SOURCES = 3            # sources allowed at submission time
_MAX_COMBINED_SOURCES = 5   # sources allowed after the challenge adds more
_MAX_SOURCE_CHARS = 6000    # per page, keeps prompts bounded
_MAX_QUOTE_CHARS = 300


def _addr_str(addr) -> str:
    """
    Normalize any address representation (Address object, raw 20 bytes, or
    hex string) to the canonical checksummed hex form, so an address stored
    at submission time always matches the same party's sender address later.
    """
    if isinstance(addr, Address):
        return addr.as_hex
    return Address(addr).as_hex


def _parse_json_dict(raw) -> dict:
    """Defensively extract a JSON object from an LLM response (oracle-style)."""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return {}
    first = raw.find("{")
    last = raw.rfind("}")
    if first == -1 or last == -1 or last < first:
        return {}
    try:
        parsed = json.loads(raw[first:last + 1])
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _parse_url_list(raw_json: str) -> list:
    """Parse a JSON list argument the way the escrow parses its JSON inputs."""
    parsed = _parse_json_dict('{"u": ' + raw_json + "}").get("u")
    return parsed if isinstance(parsed, list) else []


def _validate_url(url) -> str:
    """Basic deterministic URL shape check, shared by submit and challenge."""
    if not isinstance(url, str):
        raise gl.vm.UserError("Sources must be http(s) URLs.")
    cleaned = url.strip()
    if not (
        cleaned.startswith("https://") or cleaned.startswith("http://")
    ):
        raise gl.vm.UserError("Sources must be http(s) URLs.")
    if len(cleaned) <= len("https://") or " " in cleaned:
        raise gl.vm.UserError("Sources must be http(s) URLs.")
    return cleaned


def _derive_verdict(stances: list) -> str:
    """
    The deterministic post-gate. It runs identically inside the leader's
    and every validator's evaluation, over that node's own stance
    extraction, so the verdict that enters consensus is a pure function of
    the stances — never of the LLM's own verdict field:

      SUPPORTED  — at least one supporting source and zero refuting ones
      REFUTED    — at least one refuting source and zero supporting ones
      UNRESOLVED — anything else (conflict, all silent, nothing fetched)
    """
    supporting = [s for s in stances if s.get("stance") == _S_SUPPORTS]
    refuting = [s for s in stances if s.get("stance") == _S_REFUTES]
    if supporting and not refuting:
        return _V_SUPPORTED
    if refuting and not supporting:
        return _V_REFUTED
    return _V_UNRESOLVED


def _stance_sets(stances: list) -> tuple:
    """(supporting URL set, refuting URL set) — the facts consensus pins."""
    supporting = {
        str(s.get("url")) for s in stances if s.get("stance") == _S_SUPPORTS
    }
    refuting = {
        str(s.get("url")) for s in stances if s.get("stance") == _S_REFUTES
    }
    return supporting, refuting


def _today_iso() -> str:
    return datetime.now().astimezone().date().isoformat()


class ClaimCheck(gl.Contract):
    # Persistent storage fields
    claims: TreeMap[str, Claim]
    next_id: u256  # id the next submitted claim will receive (ids start at 1)

    def __init__(self) -> None:
        # No constructor arguments: one deployment hosts any number of
        # claims, submitted afterwards via submit_claim(). The explicit
        # __init__ is required by the current SDK schema loader.
        self.next_id = u256(1)

    # ------------------------------------------------------------------
    # Submission
    # ------------------------------------------------------------------

    @gl.public.write
    def submit_claim(self, claim_text: str, sources_json: str) -> u256:
        """
        Submit a factual claim with 1-3 public source URLs (JSON list).
        Returns the sequential claim id. The claim starts OPEN; anyone may
        then call judge_claim to run the consensus judgment.
        """
        text = claim_text.strip() if isinstance(claim_text, str) else ""
        if len(text) < _MIN_CLAIM_CHARS or len(text) > _MAX_CLAIM_CHARS:
            raise gl.vm.UserError(
                "Claim text must be between 10 and 500 characters."
            )

        raw_sources = _parse_url_list(sources_json)
        if len(raw_sources) < 1 or len(raw_sources) > _MAX_SOURCES:
            raise gl.vm.UserError("Provide 1 to 3 source URLs as a JSON list.")
        sources = []
        for url in raw_sources:
            cleaned = _validate_url(url)
            if cleaned in sources:
                raise gl.vm.UserError("Duplicate source URL.")
            sources.append(cleaned)

        claim_id = int(self.next_id)
        self.claims[str(claim_id)] = Claim(
            submitter=_addr_str(gl.message.sender_address),
            text=text,
            sources_json=json.dumps(sources),
            status=_CS_OPEN,
            verdict="",
            stances_json="[]",
            challenged=u256(0),
            created_at=_today_iso(),
        )
        self.next_id = u256(claim_id + 1)
        return u256(claim_id)

    # ------------------------------------------------------------------
    # Judgment and challenge
    # ------------------------------------------------------------------

    @gl.public.write
    def judge_claim(self, claim_id: u256) -> None:
        """
        Run the validator-consensus judgment of an OPEN claim and store the
        agreed verdict. Anyone may call this; the outcome depends only on
        the claim text and its sources.
        """
        claim = self._get_claim(int(claim_id))
        if claim.status != _CS_OPEN:
            raise gl.vm.UserError("Claim is not open for judging.")
        sources = json.loads(claim.sources_json)
        self._apply_judgment(claim, sources)
        claim.status = _CS_JUDGED
        self.claims[str(int(claim_id))] = claim

    @gl.public.write
    def challenge_claim(self, claim_id: u256, extra_sources_json: str) -> None:
        """
        Challenge a JUDGED claim exactly once, with at least one NEW source
        URL not already attached to the claim. The claim is re-judged over
        the combined source set; the verdict may flip. After the challenge
        judgment the claim is FINAL — no second challenge is possible.
        """
        claim = self._get_claim(int(claim_id))
        if claim.status != _CS_JUDGED:
            raise gl.vm.UserError("Only judged claims can be challenged.")

        raw_extra = _parse_url_list(extra_sources_json)
        if len(raw_extra) < 1:
            raise gl.vm.UserError(
                "Provide at least 1 extra source URL as a JSON list."
            )
        existing = json.loads(claim.sources_json)
        extra = []
        for url in raw_extra:
            cleaned = _validate_url(url)
            if cleaned in existing or cleaned in extra:
                raise gl.vm.UserError(
                    "Challenge sources must be new URLs "
                    "not already attached to the claim."
                )
            extra.append(cleaned)
        combined = existing + extra
        if len(combined) > _MAX_COMBINED_SOURCES:
            raise gl.vm.UserError(
                "A claim can carry at most 5 sources after a challenge."
            )

        self._apply_judgment(claim, combined)
        claim.sources_json = json.dumps(combined)
        claim.challenged = u256(1)
        claim.status = _CS_FINAL
        self.claims[str(int(claim_id))] = claim

    # ------------------------------------------------------------------
    # Views
    # ------------------------------------------------------------------

    @gl.public.view
    def get_claim(self, claim_id: u256) -> dict:
        c = self._get_claim(int(claim_id))
        return {
            "id": int(claim_id),
            "submitter": c.submitter,
            "text": c.text,
            "sources": json.loads(c.sources_json),
            "status": c.status,
            "verdict": c.verdict,
            "stances": json.loads(c.stances_json),
            "challenged": int(c.challenged) == 1,
            "created_at": c.created_at,
        }

    @gl.public.view
    def get_verdict(self, claim_id: u256) -> str:
        """
        The one-call integration point for other builders: returns
        SUPPORTED / REFUTED / UNRESOLVED for a judged claim, or "" while
        the claim is still OPEN (not yet judged).
        """
        return self._get_claim(int(claim_id)).verdict

    @gl.public.view
    def get_claim_count(self) -> u256:
        return u256(int(self.next_id) - 1)

    @gl.public.view
    def list_claim_ids_by_status(self, status: str) -> list[str]:
        """All claim ids (as strings, in submission order) with `status`."""
        if status not in (_CS_OPEN, _CS_JUDGED, _CS_FINAL):
            raise gl.vm.UserError("Unknown claim status.")
        ids = []
        for claim_id in range(1, int(self.next_id)):
            if self.claims[str(claim_id)].status == status:
                ids.append(str(claim_id))
        return ids

    # ------------------------------------------------------------------
    # Internal helpers (deterministic)
    # ------------------------------------------------------------------

    def _get_claim(self, claim_id: int) -> Claim:
        if str(claim_id) not in self.claims:
            raise gl.vm.UserError("Unknown claim id.")
        return self.claims[str(claim_id)]

    def _apply_judgment(self, claim: Claim, sources: list) -> None:
        """Run consensus over `sources` and store verdict + stance trail."""
        result = _parse_json_dict(
            self._evaluate_claim(claim.text, sources)
        )
        stances = result.get("stances")
        if not isinstance(stances, list) or not stances:
            # Defensive fallback: a malformed evaluation counts every
            # source as silent, which the gate maps to UNRESOLVED.
            stances = [
                {"url": url, "stance": _S_SILENT, "quote": ""}
                for url in sources
            ]
        claim.stances_json = json.dumps(stances, sort_keys=True)
        claim.verdict = _derive_verdict(stances)

    # ------------------------------------------------------------------
    # Non-deterministic core: claim evaluation under consensus
    # ------------------------------------------------------------------

    def _evaluate_claim(self, claim_text: str, sources: list) -> str:
        """
        Judge one claim against its sources.

        Equivalence rule (the heart of this primitive): the leader fetches
        every source and asks an LLM to classify each source's stance
        toward the claim (supports / refutes / silent) with a short
        evidence quote. Each validator *independently re-fetches and
        re-judges*, and the leader's result is accepted only if:

          1. the gate-derived verdicts are identical, and
          2. the sets of sources classified as supporting are identical,
             and
          3. the sets of sources classified as refuting are identical.

        Evidence quotes are deliberately NOT compared — wording differs
        between models; verdicts and per-source stance facts are what
        downstream contracts consume, so those are what consensus pins
        down. The verdict itself comes from the deterministic gate
        (`_derive_verdict`) applied to the stances on both sides, so an
        LLM that declares "SUPPORTED" while classifying no source as
        supporting produces UNRESOLVED, not a stored false verdict.
        """

        def judge() -> str:
            pages = []
            for url in sources:
                try:
                    content = gl.nondet.web.render(url, mode="text") or ""
                except Exception:
                    content = ""
                pages.append(
                    "<source url=\"" + url + "\">\n"
                    + content[:_MAX_SOURCE_CHARS]
                    + "\n</source>"
                )

            task = f"""
You are an impartial fact-checking analyst for a claim-verdict oracle.
Classify what stance each source takes toward the claim below.

### Claim
{claim_text}

### Sources fetched from the submitted URLs
{chr(10).join(pages)}

### Your task
For EACH source, decide from its content alone:
- "supports": the source states or clearly implies the claim is true.
- "refutes": the source states or clearly implies the claim is false.
- "silent": the source does not address the claim, or could not be read.
For supports/refutes, copy a short quote (one sentence at most) from the
source that shows the stance. For silent, use an empty quote.

### Output format (valid JSON only, no other text)
{{
    "stances": [
        {{"url": "<source url>", "stance": "supports", "quote": "..."}},
        {{"url": "<source url>", "stance": "silent", "quote": ""}}
    ]
}}
"""
            parsed = _parse_json_dict(gl.nondet.exec_prompt(task))
            raw_stances = parsed.get("stances", [])
            by_url = {}
            if isinstance(raw_stances, list):
                for entry in raw_stances:
                    if isinstance(entry, dict) and "url" in entry:
                        by_url[str(entry.get("url"))] = entry

            stances = []
            for url in sources:
                entry = by_url.get(url, {})
                stance = str(entry.get("stance", "")).lower()
                if stance not in (_S_SUPPORTS, _S_REFUTES, _S_SILENT):
                    stance = _S_SILENT
                quote = ""
                if stance != _S_SILENT:
                    quote = str(entry.get("quote", ""))[:_MAX_QUOTE_CHARS]
                stances.append(
                    {"url": url, "stance": stance, "quote": quote}
                )
            return json.dumps(
                {"verdict": _derive_verdict(stances), "stances": stances},
                sort_keys=True,
            )

        def validator(leader_result: gl.vm.Result) -> bool:
            if not isinstance(leader_result, gl.vm.Return):
                return False
            leader = _parse_json_dict(leader_result.calldata)
            if not leader or "stances" not in leader:
                return False
            try:
                mine = _parse_json_dict(judge())
            except Exception:
                return False
            if leader.get("verdict") != mine.get("verdict"):
                return False
            leader_supporting, leader_refuting = _stance_sets(
                leader.get("stances", [])
            )
            my_supporting, my_refuting = _stance_sets(mine.get("stances", []))
            return (
                leader_supporting == my_supporting
                and leader_refuting == my_refuting
            )

        return str(gl.vm.run_nondet_unsafe(judge, validator))
