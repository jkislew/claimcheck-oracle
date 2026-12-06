"""
Direct-mode tests for the ClaimCheck oracle contract.

Run from the project root:
    .venv/bin/python -m pytest tests/ -v

Direct mode executes the contract in-process (genlayer-test). Web fetches and
LLM calls are mocked; `direct_vm.run_validator()` replays the captured
validator function so the equivalence rule itself is tested, not just the
leader's outcome.
"""

import json

import pytest

CONTRACT = "contracts/claimcheck_oracle.py"

CLAIM = "The city council approved the new bridge budget on Tuesday."

URL_A = "https://news-a.example.com/bridge-story"
URL_B = "https://news-b.example.com/bridge-report"
URL_C = "https://blog-c.example.com/bridge-post"

BODY_A = (
    "City hall confirmed on Tuesday that the council approved the new "
    "bridge budget in a 7-2 vote, clearing the project for construction."
)
BODY_B = (
    "In a surprise outcome on Tuesday, the council voted down the bridge "
    "budget proposal 5-4, sending the project back to committee."
)
BODY_C = (
    "A quiet week for gardeners: tomato seedlings want warm soil, steady "
    "water, and more patience than most of us have."
)

SUPPORTS_JSON = json.dumps(
    {
        "stances": [
            {
                "url": URL_A,
                "stance": "supports",
                "quote": "the council approved the new bridge budget",
            }
        ]
    }
)
REFUTES_JSON = json.dumps(
    {
        "stances": [
            {
                "url": URL_B,
                "stance": "refutes",
                "quote": "the council voted down the bridge budget proposal",
            }
        ]
    }
)
REFUTES_A_JSON = json.dumps(
    {
        "stances": [
            {
                "url": URL_A,
                "stance": "refutes",
                "quote": "the council voted down the bridge budget proposal",
            }
        ]
    }
)
CONFLICT_JSON = json.dumps(
    {
        "stances": [
            {
                "url": URL_A,
                "stance": "supports",
                "quote": "the council approved the new bridge budget",
            },
            {
                "url": URL_B,
                "stance": "refutes",
                "quote": "the council voted down the bridge budget proposal",
            },
        ]
    }
)
SILENT_JSON = json.dumps(
    {"stances": [{"url": URL_C, "stance": "silent", "quote": ""}]}
)
# The LLM *declares* SUPPORTED but classifies no source as supporting:
# the deterministic gate must store UNRESOLVED, not the declared verdict.
GATE_JSON = json.dumps(
    {
        "verdict": "SUPPORTED",
        "stances": [{"url": URL_A, "stance": "silent", "quote": ""}],
    }
)
# Challenge re-judgment: the original source no longer supports the claim
# (its story was corrected) and the new source refutes it.
CHALLENGE_JSON = json.dumps(
    {
        "stances": [
            {"url": URL_A, "stance": "silent", "quote": ""},
            {
                "url": URL_B,
                "stance": "refutes",
                "quote": "the council voted down the bridge budget proposal",
            },
        ]
    }
)


def deploy(direct_deploy):
    return direct_deploy(CONTRACT)


def add_claim(direct_vm, contract, sender, sources, claim=CLAIM):
    with direct_vm.prank(sender):
        return contract.submit_claim(claim, json.dumps(sources))


def mock_all_sources(direct_vm, llm_response):
    direct_vm.mock_web(
        r"news-a\.example\.com",
        {"method": "GET", "status": 200, "body": BODY_A},
    )
    direct_vm.mock_web(
        r"news-b\.example\.com",
        {"method": "GET", "status": 200, "body": BODY_B},
    )
    direct_vm.mock_web(
        r"blog-c\.example\.com",
        {"method": "GET", "status": 200, "body": BODY_C},
    )
    direct_vm.mock_llm(r"impartial fact-checking analyst", llm_response)


def judged_supported(direct_vm, direct_deploy, direct_alice):
    """A claim with source A, judged SUPPORTED. Returns the contract."""
    contract = deploy(direct_deploy)
    add_claim(direct_vm, contract, direct_alice, [URL_A])
    mock_all_sources(direct_vm, SUPPORTS_JSON)
    contract.judge_claim(1)
    return contract


# ---------------------------------------------------------------------------
# Submission and views
# ---------------------------------------------------------------------------

def test_submit_and_views(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = deploy(direct_deploy)

    first = add_claim(direct_vm, contract, direct_alice, [URL_A])
    second = add_claim(direct_vm, contract, direct_bob, [URL_A, URL_B])
    assert first == 1
    assert second == 2  # sequential ids
    assert contract.get_claim_count() == 2

    claim = contract.get_claim(1)
    assert claim["submitter"]
    assert claim["text"] == CLAIM
    assert claim["sources"] == [URL_A]
    assert claim["status"] == "OPEN"
    assert claim["verdict"] == ""
    assert claim["stances"] == []
    assert claim["challenged"] is False

    # Different submitters are recorded per claim.
    assert contract.get_claim(2)["submitter"] != claim["submitter"]

    assert contract.get_verdict(1) == ""  # not judged yet
    assert contract.list_claim_ids_by_status("OPEN") == ["1", "2"]
    assert contract.list_claim_ids_by_status("JUDGED") == []
    assert contract.list_claim_ids_by_status("FINAL") == []


def test_submit_validation(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)

    with direct_vm.prank(direct_alice):
        with direct_vm.expect_revert("between 10 and 500"):
            contract.submit_claim("short", json.dumps([URL_A]))
        with direct_vm.expect_revert("between 10 and 500"):
            contract.submit_claim("x" * 501, json.dumps([URL_A]))
        with direct_vm.expect_revert("1 to 3 source URLs"):
            contract.submit_claim(CLAIM, json.dumps([]))
        with direct_vm.expect_revert("1 to 3 source URLs"):
            contract.submit_claim(
                CLAIM,
                json.dumps(
                    [URL_A, URL_B, URL_C, "https://news-d.example.com/x"]
                ),
            )
        with direct_vm.expect_revert("http(s) URLs"):
            contract.submit_claim(CLAIM, json.dumps(["not-a-url"]))
        with direct_vm.expect_revert("Duplicate source"):
            contract.submit_claim(CLAIM, json.dumps([URL_A, URL_A]))

    assert contract.get_claim_count() == 0


# ---------------------------------------------------------------------------
# Consensus judgments
# ---------------------------------------------------------------------------

def test_supported_verdict_stored(
    direct_vm, direct_deploy, direct_alice, direct_charlie
):
    contract = deploy(direct_deploy)
    add_claim(direct_vm, contract, direct_alice, [URL_A])

    mock_all_sources(direct_vm, SUPPORTS_JSON)
    with direct_vm.prank(direct_charlie):  # anyone may trigger the judgment
        contract.judge_claim(1)

    claim = contract.get_claim(1)
    assert claim["status"] == "JUDGED"
    assert claim["verdict"] == "SUPPORTED"
    assert contract.get_verdict(1) == "SUPPORTED"
    assert len(claim["stances"]) == 1
    assert claim["stances"][0]["url"] == URL_A
    assert claim["stances"][0]["stance"] == "supports"
    assert "approved the new bridge budget" in claim["stances"][0]["quote"]

    assert contract.list_claim_ids_by_status("OPEN") == []
    assert contract.list_claim_ids_by_status("JUDGED") == ["1"]

    # The captured validator, independently re-fetching and re-judging,
    # agrees with the leader's verdict and stance sets.
    assert direct_vm.run_validator() is True


def test_refuted_verdict_stored(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)
    add_claim(direct_vm, contract, direct_alice, [URL_B])

    mock_all_sources(direct_vm, REFUTES_JSON)
    contract.judge_claim(1)

    claim = contract.get_claim(1)
    assert claim["status"] == "JUDGED"
    assert claim["verdict"] == "REFUTED"
    assert contract.get_verdict(1) == "REFUTED"
    assert claim["stances"][0]["stance"] == "refutes"


def test_conflicting_sources_unresolved(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)
    add_claim(direct_vm, contract, direct_alice, [URL_A, URL_B])

    mock_all_sources(direct_vm, CONFLICT_JSON)
    contract.judge_claim(1)

    claim = contract.get_claim(1)
    assert claim["status"] == "JUDGED"
    assert claim["verdict"] == "UNRESOLVED"
    stances = {s["url"]: s["stance"] for s in claim["stances"]}
    assert stances == {URL_A: "supports", URL_B: "refutes"}


def test_all_silent_unresolved(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)
    add_claim(direct_vm, contract, direct_alice, [URL_C])

    mock_all_sources(direct_vm, SILENT_JSON)
    contract.judge_claim(1)

    claim = contract.get_claim(1)
    assert claim["verdict"] == "UNRESOLVED"
    assert claim["stances"][0]["stance"] == "silent"
    assert claim["stances"][0]["quote"] == ""


def test_gate_downgrades_verdict_without_supporting_source(
    direct_vm, direct_deploy, direct_alice
):
    contract = deploy(direct_deploy)
    add_claim(direct_vm, contract, direct_alice, [URL_A])

    # The LLM declares SUPPORTED but classifies the only source as silent:
    # the deterministic gate derives UNRESOLVED from the stance sets.
    mock_all_sources(direct_vm, GATE_JSON)
    contract.judge_claim(1)

    assert contract.get_verdict(1) == "UNRESOLVED"
    assert contract.get_claim(1)["status"] == "JUDGED"


def test_validator_disagrees_when_its_stances_differ(
    direct_vm, direct_deploy, direct_alice
):
    contract = deploy(direct_deploy)
    add_claim(direct_vm, contract, direct_alice, [URL_A])

    mock_all_sources(direct_vm, SUPPORTS_JSON)
    contract.judge_claim(1)
    assert contract.get_verdict(1) == "SUPPORTED"

    # The validator node fetches the same source but its judge classifies
    # it as refuting: verdict and stance sets differ -> not equivalent.
    direct_vm.clear_mocks()
    mock_all_sources(direct_vm, REFUTES_A_JSON)
    assert direct_vm.run_validator() is False


# ---------------------------------------------------------------------------
# Challenge flow
# ---------------------------------------------------------------------------

def test_challenge_flips_verdict_and_finalizes(
    direct_vm, direct_deploy, direct_alice, direct_bob
):
    contract = judged_supported(direct_vm, direct_deploy, direct_alice)
    assert contract.get_verdict(1) == "SUPPORTED"

    direct_vm.clear_mocks()
    mock_all_sources(direct_vm, CHALLENGE_JSON)
    with direct_vm.prank(direct_bob):  # anyone may challenge
        contract.challenge_claim(1, json.dumps([URL_B]))

    claim = contract.get_claim(1)
    assert claim["status"] == "FINAL"
    assert claim["verdict"] == "REFUTED"  # flipped by the new source
    assert claim["sources"] == [URL_A, URL_B]
    assert claim["challenged"] is True
    assert contract.get_verdict(1) == "REFUTED"
    assert contract.list_claim_ids_by_status("FINAL") == ["1"]
    assert contract.list_claim_ids_by_status("JUDGED") == []


def test_second_challenge_rejected(direct_vm, direct_deploy, direct_alice):
    contract = judged_supported(direct_vm, direct_deploy, direct_alice)
    direct_vm.clear_mocks()
    mock_all_sources(direct_vm, CHALLENGE_JSON)
    contract.challenge_claim(1, json.dumps([URL_B]))
    assert contract.get_claim(1)["status"] == "FINAL"

    with direct_vm.expect_revert("Only judged claims"):
        contract.challenge_claim(1, json.dumps([URL_C]))


def test_challenge_requires_a_new_source(
    direct_vm, direct_deploy, direct_alice
):
    contract = judged_supported(direct_vm, direct_deploy, direct_alice)

    # A source already attached to the claim does not count as new.
    with direct_vm.expect_revert("must be new URLs"):
        contract.challenge_claim(1, json.dumps([URL_A]))
    # No sources at all is not a challenge.
    with direct_vm.expect_revert("at least 1 extra source"):
        contract.challenge_claim(1, json.dumps([]))
    # Malformed entries are rejected before any judgment runs.
    with direct_vm.expect_revert("http(s) URLs"):
        contract.challenge_claim(1, json.dumps(["not-a-url"]))

    claim = contract.get_claim(1)
    assert claim["status"] == "JUDGED"  # untouched by the failed challenges
    assert claim["challenged"] is False


def test_challenge_open_claim_rejected(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)
    add_claim(direct_vm, contract, direct_alice, [URL_A])

    with direct_vm.expect_revert("Only judged claims"):
        contract.challenge_claim(1, json.dumps([URL_B]))


# ---------------------------------------------------------------------------
# Judge guards
# ---------------------------------------------------------------------------

def test_judge_guards(direct_vm, direct_deploy, direct_alice):
    contract = judged_supported(direct_vm, direct_deploy, direct_alice)

    # A judged claim cannot be judged again.
    with direct_vm.expect_revert("not open for judging"):
        contract.judge_claim(1)

    # Unknown ids are rejected everywhere.
    with direct_vm.expect_revert("Unknown claim id"):
        contract.judge_claim(999)
    with direct_vm.expect_revert("Unknown claim id"):
        contract.get_claim(999)
    with direct_vm.expect_revert("Unknown claim id"):
        contract.get_verdict(999)
