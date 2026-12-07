"""Isolated decisions for approval tickets and guarded execution.

These tests stay off the network and off the default governance directory.
They cover the branches that accept, deny, or refuse to trust a ticket.
"""

from __future__ import annotations

import inspect
import json
import os

import pytest

from src.control_plane.approvals import ApprovalError, ApprovalStore, resolve_approval_backend
from src.control_plane.audit import AuditLog
from src.control_plane.default_policies import DEFAULT_POLICIES
from src.control_plane.runtime import ReferenceRuntime, RuntimeBlocked


def _audit(tmp_path, name: str = "audit.jsonl") -> AuditLog:
    return AuditLog(tmp_path / name)


def _policy(effect: str, *, field: str = "marker", value: object = True, parameters: dict | None = None) -> dict:
    return {
        "policy_id": f"POL-TEST-{effect}",
        "version": "1",
        "enabled": True,
        "priority": 1,
        "mandatory": effect in {"DENY", "STOP", "QUARANTINE"},
        "effect": effect,
        "enforcement_point": "pre_execution",
        "obligation_type": "internal_security_restriction",
        "rationale": "isolated decision test",
        "conditions": {"all": [{"field": field, "op": "eq", "value": value}]},
        "parameters": parameters or {},
    }


def _allow() -> dict:
    return {
        "policy_id": "POL-TEST-ALLOW",
        "version": "1",
        "enabled": True,
        "priority": 1,
        "mandatory": False,
        "effect": "ALLOW",
        "conditions": {},
        "parameters": {},
    }


def test_unknown_backend_is_rejected_and_blank_selects_json(monkeypatch):
    with pytest.raises(ApprovalError, match="Unknown APPROVAL_BACKEND"):
        resolve_approval_backend("mysql")
    assert resolve_approval_backend("") == "json"
    monkeypatch.delenv("APPROVAL_BACKEND", raising=False)
    assert resolve_approval_backend(None) == "json"
    with pytest.raises(ApprovalError, match="not implemented"):
        ApprovalStore(backend="postgres")
    memory = ApprovalStore(path="ignored.json", backend="memory")
    assert memory.backend == "memory"
    assert memory.path is None


def test_corrupt_ticket_file_does_not_invent_approvals(tmp_path):
    path = tmp_path / "approvals.json"
    path.write_text("{", encoding="utf-8")
    store = ApprovalStore(path=path)
    assert store.get("missing") is None
    assert store.list_pending() == []

    path.write_text(
        json.dumps({"APR1": {"ticket_id": "APR1", "status": "pending"}, "skip": ["not-a-ticket"]}),
        encoding="utf-8",
    )
    loaded = ApprovalStore(path=path)
    assert loaded.get("APR1")["status"] == "pending"
    assert loaded.get("skip") is None
    assert [row["ticket_id"] for row in loaded.list_pending()] == ["APR1"]


def test_decide_rejects_unknown_and_closed_tickets(tmp_path):
    store = ApprovalStore(backend="memory", audit=_audit(tmp_path))
    with pytest.raises(ApprovalError, match="unknown ticket"):
        store.decide("missing", reviewer="reviewer", approve=True, rationale="no")
    ticket = store.request(action="score", requester="requester", reason="need a decision")
    store.decide(ticket["ticket_id"], reviewer="reviewer", approve=False, rationale="no")
    with pytest.raises(ApprovalError, match="not pending"):
        store.decide(ticket["ticket_id"], reviewer="reviewer", approve=True, rationale="again")


def test_audit_comparison_detects_forged_approval_evidence(tmp_path):
    bare = ApprovalStore(backend="memory")
    ok, reason = bare.verify_against_audit()
    assert ok is True
    assert reason == "no_audit_sink"

    class Unreadable:
        def append(self, event):
            return None

        def read_all(self):
            raise OSError("audit file locked")

    broken = ApprovalStore(backend="memory", audit=Unreadable())
    ok, reason = broken.verify_against_audit()
    assert ok is False
    assert reason.startswith("audit_unreadable:")

    audit = _audit(tmp_path, "decisions.jsonl")
    store = ApprovalStore(backend="memory", audit=audit)
    rejected = store.request(action="score", requester="requester", reason="r", payload={"k": 1})
    store.decide(rejected["ticket_id"], reviewer="reviewer", approve=False, rationale="no")
    store._tickets[rejected["ticket_id"]]["status"] = "approved"
    ok, reason = store.verify_against_audit(rejected["ticket_id"])
    assert ok is False
    assert reason.startswith("audit_decision_mismatch:")

    approved = store.request(action="score", requester="requester", reason="r", payload={"k": 1})
    store.decide(approved["ticket_id"], reviewer="reviewer", approve=True, rationale="yes")
    store._tickets[approved["ticket_id"]]["action_binding"] = "forged-binding"
    ok, reason = store.verify_against_audit(approved["ticket_id"])
    assert ok is False
    assert reason.startswith("binding_desync:")

    other = store.request(action="score", requester="requester", reason="r", payload={"k": 2})
    store.decide(other["ticket_id"], reviewer="reviewer", approve=True, rationale="yes")
    store._tickets[other["ticket_id"]]["action"] = "export_external"
    ok, reason = store.verify_against_audit(other["ticket_id"])
    assert ok is False
    assert reason.startswith("action_desync:")


def test_is_approved_denies_missing_expired_and_rebound_tickets(tmp_path):
    store = ApprovalStore(backend="memory", audit=_audit(tmp_path))
    assert store.is_approved(None, action="score") is False
    assert store.is_approved("missing", action="score") is False

    expired = store.request(action="score", requester="requester", reason="r", ttl_seconds=0, payload={"k": 1})
    assert store.is_approved(expired["ticket_id"], action="score", payload={"k": 1}) is False
    assert store.get(expired["ticket_id"])["status"] == "expired"

    live = store.request(action="score", requester="requester", reason="r", payload={"k": 1})
    store.decide(live["ticket_id"], reviewer="reviewer", approve=True, rationale="yes")
    assert store.is_approved(live["ticket_id"], action="score", payload={"other": 1}) is False
    assert store.get(live["ticket_id"])["status"] == "approved"


def test_ticket_persist_failure_does_not_leave_a_partial_file(tmp_path, monkeypatch):
    path = tmp_path / "approvals.json"
    store = ApprovalStore(path=path, audit=_audit(tmp_path, "persist.jsonl"))

    def fail_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="disk full"):
        store.request(action="score", requester="requester", reason="r")
    assert not path.exists()
    leftovers = list(tmp_path.glob(".apr_*"))
    assert leftovers == []


def test_runtime_attaches_its_audit_when_the_store_has_none(tmp_path):
    audit = _audit(tmp_path)
    store = ApprovalStore(backend="memory")
    runtime = ReferenceRuntime(policies=[_allow()], approvals=store, audit=audit)
    assert store.audit is audit

    owned = ReferenceRuntime(policies=[_allow()], audit=audit)
    assert owned.approvals.audit is audit


def test_activate_policies_keeps_the_previous_set_when_validation_fails(tmp_path):
    runtime = ReferenceRuntime(policies=[_allow()], approvals=ApprovalStore(backend="memory"), audit=_audit(tmp_path))
    runtime.activate_policies([_allow()], version="9", source="reviewed")
    assert runtime.policy_version == "9"
    assert runtime.policies_source == "reviewed"
    with pytest.raises(ValueError):
        runtime.activate_policies([{"effect": "NOPE", "conditions": {}, "parameters": {}}], version="10", source="bad")
    assert runtime.policy_version == "9"
    assert runtime.policies[0]["policy_id"] == "POL-TEST-ALLOW"


def test_clear_stop_records_an_allow(tmp_path):
    audit = _audit(tmp_path)
    runtime = ReferenceRuntime(policies=[_allow()], approvals=ApprovalStore(backend="memory"), audit=audit)
    runtime.request_stop("drill", "ops")
    runtime.clear_stop("ops")
    assert runtime.stop_requested is False
    decisions = [row.get("decision") for row in audit.read_all()]
    assert decisions == ["STOP", "ALLOW"]


def test_server_derived_security_ignores_client_legal_effect(tmp_path):
    runtime = ReferenceRuntime(
        policies=DEFAULT_POLICIES,
        approvals=ApprovalStore(backend="memory"),
        audit=_audit(tmp_path),
        derive_security_from_server=True,
        flow_legal_effect=False,
    )

    def seen(ctx):
        return ctx["legal_effect_decision"]

    out = runtime.execute_guarded(
        "predict_ebm",
        seen,
        {"legal_effect_decision": True, "tool": "predict_ebm", "record_count": 1},
    )
    assert out["status"] == "ok"
    assert out["result"] is False


def test_quarantine_and_external_redact_block_before_the_call(tmp_path):
    audit = _audit(tmp_path)
    runtime = ReferenceRuntime(
        policies=[_policy("QUARANTINE")],
        approvals=ApprovalStore(backend="memory"),
        audit=audit,
    )
    called = {"n": 0}

    def work(ctx):
        called["n"] += 1
        return ctx

    with pytest.raises(RuntimeBlocked) as quarantine:
        runtime.execute_guarded("predict_ebm", work, {"marker": True, "tool": "predict_ebm"})
    assert called["n"] == 0
    assert quarantine.value.decision["effect"] == "QUARANTINE"
    assert any(row.get("action_taken") == "quarantined_before_execution" for row in audit.read_all())

    redact = ReferenceRuntime(
        policies=[_policy("REDACT", field="action", value="export_external", parameters={"redact_fields": ["email"]})],
        approvals=ApprovalStore(backend="memory"),
        audit=_audit(tmp_path, "redact.jsonl"),
    )
    with pytest.raises(RuntimeBlocked) as blocked:
        redact.execute_guarded("export_external", work, {})
    assert called["n"] == 0
    assert blocked.value.decision["effect"] == "DENY"
    assert "post-hoc REDACT" in blocked.value.decision["explanation"]


def test_alert_still_executes_and_records_the_alert(tmp_path):
    audit = _audit(tmp_path)
    runtime = ReferenceRuntime(
        policies=[_policy("ALERT")],
        approvals=ApprovalStore(backend="memory"),
        audit=audit,
    )
    out = runtime.execute_guarded("predict_ebm", lambda: 7, {"marker": True})
    assert out["status"] == "ok"
    assert out["result"] == 7
    taken = [row.get("action_taken") for row in audit.read_all()]
    assert "alert_recorded" in taken
    assert "executed" in taken


def test_approval_desync_becomes_a_deny(tmp_path):
    audit = _audit(tmp_path)
    store = ApprovalStore(backend="memory", audit=audit, audit_strict=True)
    ticket = store.request(action="score", requester="requester", reason="r", payload={"k": 1})
    store._tickets[ticket["ticket_id"]]["status"] = "approved"
    runtime = ReferenceRuntime(policies=DEFAULT_POLICIES, approvals=store, audit=audit)
    with pytest.raises(RuntimeBlocked) as blocked:
        runtime.execute_guarded(
            "score",
            lambda: 1,
            {
                "legal_effect_decision": True,
                "approval_ticket_id": ticket["ticket_id"],
                "approval_payload": {"k": 1},
            },
        )
    assert blocked.value.decision["effect"] == "DENY"
    assert "desync" in blocked.value.decision["explanation"].lower()
    assert any(row.get("action_taken") == "approval_audit_desync" for row in audit.read_all())


def test_inner_block_is_not_counted_as_a_tool_failure(tmp_path):
    runtime = ReferenceRuntime(policies=[_allow()], approvals=ApprovalStore(backend="memory"), audit=_audit(tmp_path))

    def boom(ctx):
        raise RuntimeBlocked({"effect": "DENY", "explanation": "inner"})

    with pytest.raises(RuntimeBlocked, match="inner"):
        runtime.execute_guarded("predict_ebm", boom, {})
    assert runtime.consecutive_failures == 0


def test_invoke_zero_arg_and_uninspectable_callables(tmp_path, monkeypatch):
    runtime = ReferenceRuntime(policies=[_allow()], approvals=ApprovalStore(backend="memory"), audit=_audit(tmp_path))
    assert runtime.execute_guarded("predict_ebm", lambda: 5, {})["result"] == 5

    def broken(_fn):
        raise TypeError("no signature")

    monkeypatch.setattr(inspect, "signature", broken)

    def raw(ctx):
        return ctx["action"]

    assert runtime.execute_guarded("predict_ebm", raw, {})["result"] == "predict_ebm"


def test_get_runtime_logs_extra_workers_when_strict_is_off(tmp_path, monkeypatch, caplog):
    """More than one worker is an error in the log. Startup still returns a runtime."""
    import logging

    import src.control_plane.runtime as runtime

    runtime._default_runtime = None
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CONTROL_PLANE_STRICT", raising=False)
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    for key in (
        "UVICORN_WORKERS",
        "WORKERS",
        "CONTROL_PLANE_LEASE_DIR",
        "STOP_FILE",
        "REQUIRE_POLICIES_FILE",
        "FLOW_LEGAL_EFFECT",
        "REDACT_OUTPUT",
        "INSTANCE_ID",
    ):
        monkeypatch.delenv(key, raising=False)
    try:
        with caplog.at_level(logging.ERROR):
            started = runtime.get_runtime()
        assert started is runtime.get_runtime()
        assert "CONTROL_PLANE_STRICT not set" in caplog.text
        assert "workers=2" in caplog.text
    finally:
        runtime._default_runtime = None


def test_get_runtime_refuses_multiple_workers_and_corrupt_policies(tmp_path, monkeypatch):
    import src.control_plane.runtime as runtime

    runtime._default_runtime = None
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CONTROL_PLANE_STRICT", "true")
    monkeypatch.setenv("WEB_CONCURRENCY", "3")
    for key in ("UVICORN_WORKERS", "WORKERS"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(RuntimeError, match="workers=3"):
        runtime.get_runtime()

    monkeypatch.delenv("CONTROL_PLANE_STRICT", raising=False)
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    for key in (
        "CONTROL_PLANE_LEASE_DIR",
        "STOP_FILE",
        "REQUIRE_POLICIES_FILE",
        "FLOW_LEGAL_EFFECT",
        "REDACT_OUTPUT",
        "APPROVAL_BACKEND",
        "APPROVAL_AUDIT_STRICT",
        "INSTANCE_ID",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("UVICORN_WORKERS", "not-a-number")
    monkeypatch.setenv("WORKERS", "1")
    governance = tmp_path / "docs" / "governance"
    governance.mkdir(parents=True)
    (governance / "policies.json").write_text("{", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        runtime.get_runtime()

    (governance / "policies.json").unlink()
    runtime._default_runtime = None
    try:
        out = runtime.execute_guarded("predict_ebm", lambda: 3, {"tool": "predict_ebm", "record_count": 1})
        assert out["result"] == 3
    finally:
        runtime._default_runtime = None
