"""The package's own constants against the contract, and the stub against bad requests."""

from datetime import timedelta
from decimal import Decimal

from server import AGENT_RUNS_CONTRACT, CONTRACT, check

from jay_sdk import _access, _track
from jay_sdk._client import Answer

PATHS = CONTRACT["paths"]
START = PATHS["/sdk/v1/programs/{program}/runs"]["post"]
END = PATHS["/sdk/v1/programs/{program}/runs/{run_id}/end"]["post"]


def _schema(operation: dict) -> dict:  # type: ignore[type-arg]
    return operation["requestBody"]["content"]["application/json"]["schema"]  # type: ignore[no-any-return]


def test_the_limits_are_the_contracts() -> None:
    told = _schema(END)["properties"]["told"]["anyOf"][0]["properties"]
    number = told["cost_usd"]["anyOf"][0]
    assert Decimal(str(number["maximum"])) == _track.MAX_COST
    assert _track.RUN_ID.pattern == _schema(START)["properties"]["run_id"]["pattern"].strip("^$")
    assert timedelta(days=CONTRACT["x-limits"]["report_age_days"]) == _track.MAX_AGE
    assert f"Cut at {_track.NOTE_LENGTH} characters" in told["note"]["description"]


def test_the_outcomes_the_package_says_fit_the_contract() -> None:
    for outcome in ("succeeded", "failed", "stopped"):
        assert check(_schema(END)["properties"]["outcome"], outcome, "outcome") == []


def test_every_refusal_of_a_task_is_said_with_what_stands_beside_it() -> None:
    assert sorted(set(AGENT_RUNS_CONTRACT["codes"]) - set(_access.SAY)) == []
    values = {"ability_off": "cash", "closed_kinds": "salary", "not_a_choice": "yes"}
    assert set(AGENT_RUNS_CONTRACT["beside"]) == {*values, "project_budget"}
    for code, value in {**values, "project_budget": "2027-01-01T00:00:00Z"}.items():
        [(name, shape)] = AGENT_RUNS_CONTRACT["beside"][code].items()
        body = {"code": code, name: [value] if shape["type"] == "array" else value}
        said = _access.refused(Answer(409, body))
        assert value in f"{said} {getattr(said, name, '')}", code


def test_the_stub_refuses_what_the_contract_does_not_allow() -> None:
    schema = _schema(START)
    assert check(schema, {}, "start")
    assert check(schema, {"run_id": "a/b"}, "start")
    assert check(schema, {"run_id": "a", "started_at": "2026-01-01T00:00:00"}, "start")
    assert check(schema, {"run_id": "a", "startd_at": None}, "start")
    assert check(schema, {"run_id": "a"}, "start") == []
