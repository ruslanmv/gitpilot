"""Run the pinned SelfRepair regression with its preview stub replaced by this app."""

import os
import runpy
from dataclasses import replace
from pathlib import Path

import pytest

if "LM_SELFREPAIR" not in os.environ:
    pytest.skip("optional paired SelfRepair checkout", allow_module_level=True)

from selfrepair.agent_repair import pipeline, workspace
from selfrepair.agent_repair.maintenance import Grant
from selfrepair.agent_repair.settings import AgentRepairSettings
from selfrepair.coders.gitpilot_client import RepairResponse

from gitpilot.repair.scoped import Result, binding, digest
from .test_lm_repair_scope import PATCH, _post, local  # noqa: F401

suite = runpy.run_path(str(Path(os.environ["LM_SELFREPAIR"]) / "tests/unit/test_lm_repair_gate.py"))
rig = suite["rig"]


def test_paired_application_and_replay(rig, local, tmp_path):
    """Use a separate operator approval, consumer parser, patch applier and real replay."""
    rig.case = replace(rig.case, base_commit=local.permit.base_commit)
    receipts = []

    def authorize(case):
        # The operator reconstructs the approved task independently of the HTTP body.
        expected = pipeline._repair_body({
            "evidence": {"case": {"id": case.case_id}, "failure": case.failure},
            "org_id": "maintenance-fixture", "case_id": case.case_id,
            "attempt_id": case.incident[7:], "retries": 0, "plan": {"summary": ""},
            "repo_url": "https://github.com/" + case.repository, "ref": "ultimate",
            "scope": case.scope, "base_commit": case.base_commit,
        }, AgentRepairSettings(token="", secret="", org_id=None, repos=frozenset(), max_retries=0))
        expected["sandbox"] = {"provider": "matrixlab", "profile": "isolated-hello", "required": True}
        local.permit = replace(local.permit, case_revision=case.fixture_revision,
                               body_ref=binding(expected))
        return Grant(case.binding, 1)

    def validate(permit, patch):
        scratch = tmp_path / "independent-test"
        scratch.mkdir()
        source = scratch / "hello.py"
        source.write_text(local.propose.call_args.args[1])
        assert source.read_text() == 'greeting = "wrong"\n'
        workspace.apply_patch(scratch, patch)
        ok = source.read_text() == 'greeting = "Hello, stdio World!"\n'
        return Result(permit, digest(patch), digest("disposable test"), ok, 1)

    def preview(body):
        local.body = body
        payload = _post(local)
        receipts.append(payload)
        return RepairResponse.from_payload(payload)

    local.receipt.side_effect = validate
    rig.ports.grant.side_effect = authorize
    rig.ports.preview.side_effect = preview
    suite["test_seeded_patch_with_independent_replay"](rig, tmp_path)
    assert len(receipts) == 1
    assert receipts[0]["case_revision"] == local.permit.case_revision
    assert receipts[0]["patch_ref"] == digest(PATCH) == rig.ports.replay.call_args.args[1]
    assert receipts[0]["base_commit"] == rig.case.base_commit
    assert _post(local)["status"] == "blocked"
    local.propose.assert_called_once()
