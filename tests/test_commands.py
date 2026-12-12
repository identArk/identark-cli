"""Public CLI surface and command behavior regression tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from identark_cli.commands import agent, approvals, audit, credential, mcp, promote
from identark_cli.commands.approvals import _redact_sensitive
from identark_cli.core.audit_evidence import (
    EVIDENCE_CANONICALIZATION,
    EVIDENCE_FORMAT,
    EVIDENCE_V2_FORMAT,
    compute_hash,
)
from identark_cli.core.config import CredentialRef, ProjectConfig, load_config, save_config
from identark_cli.main import app

runner = CliRunner()


class FakeResponse:
    def __init__(self, payload: Any, status_code: int = 200):
        self.payload = payload
        self.status_code = status_code
        self.text = str(payload)

    def json(self) -> Any:
        return self.payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeClient:
    def __init__(self, responses: list[FakeResponse]):
        self.responses = iter(responses)
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def __enter__(self) -> FakeClient:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def _call(self, method: str, path: str, **kwargs: Any) -> FakeResponse:
        self.calls.append((method, path, kwargs))
        return next(self.responses)

    def get(self, path: str, **kwargs: Any) -> FakeResponse:
        return self._call("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> FakeResponse:
        return self._call("POST", path, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> FakeResponse:
        return self._call("DELETE", path, **kwargs)


@pytest.mark.parametrize(
    "arguments,missing",
    [
        (["agent", "--help"], ("logs", "inspect")),
        (["mcp", "server", "--help"], ("discover",)),
        (["mcp", "server", "add", "--help"], ("--auth-type", "--token", "--api-key")),
        (["credential", "scan", "--help"], ("--fix",)),
        (["credential", "inject", "--help"], ("--env-file",)),
        (["credential", "connect", "--help"], ("--key", "--credential")),
        (["approvals", "list", "--help"], ("--status",)),
        (["approvals", "watch", "--help"], ("--auto-approve",)),
    ],
)
def test_unimplemented_or_unsafe_options_are_not_advertised(
    arguments: list[str], missing: tuple[str, ...]
) -> None:
    result = runner.invoke(app, arguments)
    assert result.exit_code == 0, result.output
    for value in missing:
        assert value not in result.output


def test_agent_init_output_runs_from_generated_src_entrypoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = runner.invoke(app, ["agent", "init", "--name", "demo", "--path", str(tmp_path)])
    assert created.exit_code == 0, created.output
    project = tmp_path / "demo"
    assert (project / "src" / "main.py").exists()

    monkeypatch.chdir(project)
    executed = runner.invoke(app, ["agent", "run"])

    assert executed.exit_code == 0, executed.output
    assert "credential injection" in executed.output


def test_agent_init_rejects_path_like_name_before_writing(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        ["agent", "init", "--name", "../outside", "--path", str(tmp_path)],
    )

    assert result.exit_code == 2
    assert not (tmp_path.parent / "outside").exists()


def test_agent_run_rejects_missing_explicit_entrypoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    initialized = runner.invoke(app, ["init", "--path", str(tmp_path)])
    assert initialized.exit_code == 0, initialized.output
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["agent", "run", "missing.py"])

    assert result.exit_code == 1
    assert "Entry point not found" in result.output


def test_init_with_provider_prints_a_complete_first_run_path(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        ["init", "--path", str(tmp_path), "--provider", "openai"],
    )

    assert result.exit_code == 0, result.output
    assert "pip install" in result.output
    assert "identark agent run identark_sample.py" in result.output
    assert "identark trail" in result.output
    assert "not a governed audit trail" in result.output


def test_trail_verifies_and_displays_local_activity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from identark_cli.core.activity import record_local_activity
    from identark_cli.core.init import initialize_project

    initialize_project(str(tmp_path))
    record_local_activity(tmp_path, provider="openai", model="gpt-4o-mini", success=True)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["trail"])

    assert result.exit_code == 0, result.output
    assert "Local development activity" in result.output
    assert "Verified local record" in result.output


def test_audit_list_uses_control_plane_audit_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeClient(
        [
            FakeResponse(
                {
                    "entries": [
                        {
                            "created_at": "2026-08-25T00:00:00+00:00",
                            "operation": "llm_invoke",
                            "success": True,
                            "session_id": "session-1",
                        }
                    ]
                }
            )
        ]
    )
    monkeypatch.setattr(audit, "get_api_client", lambda: client)

    result = runner.invoke(app, ["audit", "list", "--limit", "1"])

    assert result.exit_code == 0, result.output
    assert client.calls[0][:2] == ("GET", "/v1/audit")
    assert client.calls[0][2]["params"] == {"limit": 1}
    assert "Governed activity history" in result.output


def _evidence_bundle() -> dict[str, Any]:
    payload = {
        "approval_id": "approval-1",
        "request_id": "request-1",
        "decision": "approved",
        "approver_id": "approver-1",
        "mfa_verified": True,
        "risk_score": 94,
        "tool_name": "postgres.delete",
        "requested_at": "2026-08-25T10:00:00+00:00",
        "decided_at": "2026-08-25T10:01:00+00:00",
        "previous_hash": None,
    }
    record_hash = compute_hash(payload)
    return {
        "format": EVIDENCE_FORMAT,
        "algorithm": "sha256",
        "canonicalization": EVIDENCE_CANONICALIZATION,
        "exported_at": "2026-08-25T10:02:00+00:00",
        "organization_id": "org-1",
        "records": [
            {
                "approval_id": "approval-1",
                "hashed_payload": payload,
                "record_hash": record_hash,
                "previous_hash": None,
            }
        ],
        "chain_head": record_hash,
        "verification_scope": "Checks the integrity of supplied records.",
    }


def _v2_evidence_bundle() -> dict[str, Any]:
    payload = {
        "approval_id": "approval-1",
        "approval_record_hash": "v1-approval-hash",
        "risk_factors": {"operation_type": 0.9},
        "risk_indicators": ["DESTRUCTIVE_OPERATION"],
        "risk_explanation": "Operation Type: high risk (90%)",
        "policy": {
            "outcome": "approval_required",
            "enforcement_source": "hitl_policy",
            "auto_approve": False,
            "matched_policies": [],
        },
        "previous_hash": None,
    }
    record_hash = compute_hash(payload)
    return {
        "format": EVIDENCE_V2_FORMAT,
        "algorithm": "sha256",
        "canonicalization": EVIDENCE_CANONICALIZATION,
        "exported_at": "2026-08-25T10:02:00+00:00",
        "organization_id": "org-1",
        "records": [
            {
                "approval_id": "approval-1",
                "approval_record_hash": "v1-approval-hash",
                "hashed_payload": payload,
                "record_hash": record_hash,
                "previous_hash": None,
            }
        ],
        "chain_head": record_hash,
        "verification_scope": "Checks the integrity of supplied v2 decision records.",
    }


def test_audit_export_writes_verified_non_secret_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _evidence_bundle()
    client = FakeClient([FakeResponse(bundle)])
    output = tmp_path / "approval-evidence.json"
    monkeypatch.setattr(audit, "get_api_client", lambda: client)

    result = runner.invoke(app, ["audit", "export", "--output", str(output)])

    assert result.exit_code == 0, result.output
    assert client.calls[0][:2] == ("GET", "/v1/mcp/audit/chain/evidence")
    assert output.exists()
    assert output.read_text(encoding="utf-8") == json.dumps(bundle, indent=2, sort_keys=True) + "\n"
    assert "tool_arguments" not in output.read_text(encoding="utf-8")
    assert "Verify offline" in result.output


def test_audit_verify_detects_tampered_evidence_offline(tmp_path: Path) -> None:
    bundle = _evidence_bundle()
    bundle["records"][0]["hashed_payload"]["risk_score"] = 1
    evidence_path = tmp_path / "tampered-evidence.json"
    evidence_path.write_text(json.dumps(bundle), encoding="utf-8")

    result = runner.invoke(app, ["audit", "verify", str(evidence_path)])

    assert result.exit_code == 1
    assert "integrity check failed" in result.output


def test_audit_v2_export_and_offline_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _v2_evidence_bundle()
    client = FakeClient([FakeResponse(bundle)])
    output = tmp_path / "decision-evidence.json"
    monkeypatch.setattr(audit, "get_api_client", lambda: client)

    exported = runner.invoke(app, ["audit", "export", "--format", "v2", "--output", str(output)])
    verified = runner.invoke(app, ["audit", "verify", str(output)])

    assert exported.exit_code == 0, exported.output
    assert client.calls[0][:2] == ("GET", "/v1/mcp/audit/chain/evidence/v2")
    assert "risk and policy-decision evidence" in exported.output
    assert verified.exit_code == 0, verified.output
    assert "integrity verified" in verified.output


def test_audit_v2_verify_rejects_unsafe_policy_payload(tmp_path: Path) -> None:
    bundle = _v2_evidence_bundle()
    bundle["records"][0]["hashed_payload"]["policy"]["cel_expression"] = "args.secret"
    evidence_path = tmp_path / "unsafe-v2-evidence.json"
    evidence_path.write_text(json.dumps(bundle), encoding="utf-8")

    result = runner.invoke(app, ["audit", "verify", str(evidence_path)])

    assert result.exit_code == 1
    assert "could not be verified" in result.output


def test_promote_mints_agent_bound_capability_and_writes_separate_sample(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from identark_cli.core.config import load_config
    from identark_cli.core.init import initialize_project

    initialize_project(str(tmp_path))
    client = FakeClient(
        [
            FakeResponse({"id": "agent-123"}),
            FakeResponse({"session_id": "session-456"}),
            FakeResponse({"api_key": "csk_short_lived", "expires_at": "2026-08-25T12:00:00+00:00"}),
        ]
    )
    stored: list[str] = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(promote, "get_api_client", lambda: client)
    monkeypatch.setattr(
        "identark_cli.core.promotion.store_project_capability",
        lambda _root, capability: stored.append(capability),
    )

    result = runner.invoke(
        app,
        ["promote", "--credential-ref", "vault://prod/openai", "--provider", "openai"],
    )

    assert result.exit_code == 0, result.output
    assert stored == ["csk_short_lived"]
    assert [(method, path) for method, path, _ in client.calls] == [
        ("POST", "/v1/agents"),
        ("POST", "/v1/sessions"),
        ("POST", "/v1/keys"),
    ]
    key_payload = client.calls[2][2]["json"]
    assert key_payload["scopes"] == ["llm:invoke"]
    assert key_payload["agent_id"] == "agent-123"
    assert key_payload["expires_in_minutes"] == 15
    config = load_config(tmp_path / ".identark" / "config.toml")
    assert config.gateway_mode is not None
    assert config.gateway_mode.session_id == "session-456"
    sample = (tmp_path / "identark_gateway_sample.py").read_text(encoding="utf-8")
    assert "ControlPlaneGateway" in sample
    assert "OPENAI_API_KEY" not in sample
    assert "csk_short_lived" not in sample
    compile(sample, str(tmp_path / "identark_gateway_sample.py"), "exec")


@pytest.mark.parametrize(
    ("api_url", "expected"),
    [
        ("https://api.identark.io", "https://api.identark.io/v1"),
        ("https://api.identark.io/", "https://api.identark.io/v1"),
        ("http://localhost:8000", "http://localhost:8000/v1"),
        ("https://api.identark.io/v1", "https://api.identark.io/v1"),
    ],
)
def test_gateway_base_url_targets_versioned_api(api_url: str, expected: str) -> None:
    from identark_cli.core.promotion import gateway_base_url

    assert gateway_base_url(api_url) == expected


def test_load_gateway_runtime_returns_versioned_gateway_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: the SDK appends /llm/invoke, so the bare origin 404'd in production."""
    from identark_cli.core import promotion
    from identark_cli.core.config import GatewayModeConfig, GlobalConfig
    from identark_cli.core.init import initialize_project

    initialize_project(str(tmp_path))
    config_path = tmp_path / ".identark" / "config.toml"
    config = load_config(config_path)
    config.gateway_mode = GatewayModeConfig(
        agent_id="agent-123",
        session_id="session-456",
        provider="anthropic",
        model="claude-haiku-4-5-20251001",
        credential_ref="secret/orgs/org-1/providers/anthropic",
    )
    save_config(config, config_path)
    monkeypatch.setattr(promotion.secret_store, "get_secret", lambda _slot: "csk_short_lived")
    monkeypatch.setattr(
        promotion, "load_global_config", lambda: GlobalConfig(api_url="https://api.identark.io")
    )

    capability, gateway_config, gateway_url = promotion.load_gateway_runtime(tmp_path)

    assert capability == "csk_short_lived"
    assert gateway_config.session_id == "session-456"
    assert gateway_url == "https://api.identark.io/v1"


def test_promote_rejects_local_environment_references_before_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from identark_cli.core.init import initialize_project

    initialize_project(str(tmp_path))
    monkeypatch.chdir(tmp_path)
    client = FakeClient([])
    monkeypatch.setattr(promote, "get_api_client", lambda: client)

    result = runner.invoke(app, ["promote", "--credential-ref", "env://OPENAI_API_KEY"])

    assert result.exit_code == 1
    assert "vault reference" in result.output
    assert client.calls == []


def test_credential_add_rejects_ref_and_env_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    initialized = runner.invoke(app, ["init", "--path", str(tmp_path)])
    assert initialized.exit_code == 0, initialized.output
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        app,
        ["credential", "add", "API_KEY", "--ref", "vault://prod/key", "--env"],
    )

    assert result.exit_code == 2
    assert "exactly one" in result.output


def test_config_get_does_not_expose_token_fields() -> None:
    result = runner.invoke(app, ["config", "get", "--global", "access_token"])

    assert result.exit_code == 2
    assert "protected" in result.output


def test_mcp_add_rejects_non_https_endpoint_before_network() -> None:
    result = runner.invoke(
        app,
        [
            "mcp",
            "server",
            "add",
            "--name",
            "unsafe",
            "--endpoint",
            "http://example.com/mcp",
            "--transport",
            "streamable_http",
        ],
    )

    assert result.exit_code == 2
    assert "must use an absolute HTTPS URL" in result.output


def test_approval_argument_redaction_is_recursive() -> None:
    arguments: dict[str, Any] = {
        "query": "select 1",
        "nested": {"password": "do-not-print", "safe": [1, {"api_key": "hidden"}]},
    }

    redacted = _redact_sensitive(arguments)

    assert redacted["query"] == "select 1"
    assert redacted["nested"]["password"] == "*** REDACTED ***"
    assert redacted["nested"]["safe"][1]["api_key"] == "*** REDACTED ***"


def test_agent_register_uses_live_api_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeClient(
        [FakeResponse({"id": "agent-id", "name": "demo", "agent_key": "agent_12345678"})]
    )
    monkeypatch.setattr(agent, "get_api_client", lambda: client)

    result = runner.invoke(
        app,
        [
            "agent",
            "register",
            "--name",
            "demo",
            "--credential-ref",
            "vault://prod/anthropic",
            "--provider",
            "anthropic",
            "--model",
            "claude-sonnet-4-5",
        ],
    )

    assert result.exit_code == 0, result.output
    method, path, kwargs = client.calls[0]
    assert (method, path) == ("POST", "/v1/agents")
    assert kwargs["json"]["credential_ref"] == "vault://prod/anthropic"
    assert kwargs["json"]["provider"] == "anthropic"


def test_mcp_add_never_sends_auth_values(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeClient([FakeResponse({"id": "server-id"})])
    monkeypatch.setattr(mcp, "get_api_client", lambda: client)

    result = runner.invoke(
        app,
        [
            "mcp",
            "server",
            "add",
            "--name",
            "public-mcp",
            "--endpoint",
            "https://mcp.example.com/rpc",
            "--transport",
            "streamable_http",
        ],
    )

    assert result.exit_code == 0, result.output
    assert client.calls[0][2]["json"]["auth_config"] == {}


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://user:password@mcp.example.com/rpc",
        "https://mcp.example.com/rpc?token=secret",
        "https://mcp.example.com/rpc#credential",
    ],
)
def test_mcp_add_rejects_secret_bearing_url_components(
    endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = FakeClient([])
    monkeypatch.setattr(mcp, "get_api_client", lambda: client)

    result = runner.invoke(
        app,
        [
            "mcp",
            "server",
            "add",
            "--name",
            "public-mcp",
            "--endpoint",
            endpoint,
            "--transport",
            "streamable_http",
        ],
    )

    assert result.exit_code == 2
    assert client.calls == []


def test_approval_inspect_redacts_secrets_from_output(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeClient(
        [
            FakeResponse(
                {
                    "id": "approval-id",
                    "tool_name": "query",
                    "status": "pending",
                    "risk_score": 80,
                    "risk_level": "high",
                    "tool_arguments": {"password": "never-print-this", "query": "select 1"},
                }
            )
        ]
    )
    monkeypatch.setattr(approvals, "get_api_client", lambda: client)

    result = runner.invoke(app, ["approvals", "inspect", "approval-id"])

    assert result.exit_code == 0, result.output
    assert "never-print-this" not in result.output
    assert "REDACTED" in result.output
    assert "select 1" in result.output


def test_approval_inspect_redacts_secret_shaped_risk_explanation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "csk_abcdefghijklmnopqrstuvwxyz123456"
    client = FakeClient(
        [
            FakeResponse(
                {
                    "id": "approval-id",
                    "tool_name": "query",
                    "status": "pending",
                    "risk_score": 80,
                    "risk_level": "high",
                    "risk_explanation": f"Injected explanation: Bearer {secret}",
                    "tool_arguments": {},
                }
            )
        ]
    )
    monkeypatch.setattr(approvals, "get_api_client", lambda: client)

    result = runner.invoke(app, ["approvals", "inspect", "approval-id"])

    assert result.exit_code == 0, result.output
    assert secret not in result.output
    assert "REDACTED" in result.output


def test_mcp_tool_output_is_redacted_before_display(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "csk_abcdefghijklmnopqrstuvwxyz123456"
    client = FakeClient(
        [
            FakeResponse(
                {
                    "status": "ok",
                    "password": "never-display",
                    "message": f"Authorization: Bearer {secret}",
                }
            )
        ]
    )
    monkeypatch.setattr(mcp, "get_api_client", lambda: client)

    result = runner.invoke(
        app,
        ["mcp", "tool", "execute", "--server", "server-1", "--tool", "query"],
    )

    assert result.exit_code == 0, result.output
    assert secret not in result.output
    assert "never-display" not in result.output
    assert "REDACTED" in result.output


def test_structured_credential_cannot_be_injected_as_environment_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeClient([FakeResponse({"fields": {"host": "db", "password": "hidden"}})])
    monkeypatch.setattr(credential, "get_api_client", lambda: client)

    with pytest.raises(ValueError, match="managed connector"):
        credential._fetch_credential_value("vault://prod/neon")

    assert client.calls[0][2]["params"] == {"path": "prod/neon"}


def test_credential_connect_posts_hidden_key_and_returns_only_vault_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "sk-connect-only-in-request"
    credential_ref = "secret/orgs/org-123/providers/openai"
    client = FakeClient([FakeResponse({"credential_ref": credential_ref})])
    monkeypatch.setattr(credential, "get_api_client", lambda: client)

    result = runner.invoke(app, ["credential", "connect", "openai"], input=f"{secret}\n{secret}\n")

    assert result.exit_code == 0, result.output
    assert secret not in result.output
    assert client.calls[0][:2] == ("POST", "/v1/credentials")
    assert client.calls[0][2]["json"] == {
        "provider": "openai",
        "credential": secret,
        "kind": "api_key",
        "category": "llm",
        "label": "default",
    }
    assert credential_ref in result.output
    output_without_terminal_wrapping = " ".join(result.output.split())
    assert (
        f"identark promote --credential-ref {credential_ref} --provider openai --run"
        in output_without_terminal_wrapping
    )


def test_credential_connect_never_echoes_key_when_server_error_is_leaky(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "sk-never-echo-this"

    class LeakyResponse(FakeResponse):
        def raise_for_status(self) -> None:
            raise RuntimeError(f"upstream error mentioning {secret}")

    client = FakeClient([LeakyResponse({})])
    monkeypatch.setattr(credential, "get_api_client", lambda: client)

    result = runner.invoke(app, ["credential", "connect", "openai"], input=f"{secret}\n{secret}\n")

    assert result.exit_code == 1
    assert secret not in result.output
    assert "Credential could not be connected" in result.output


def test_credential_connect_rejects_unsafe_returned_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "csk_server_value_must_not_render"
    client = FakeClient([FakeResponse({"credential_ref": f"secret/org/provider; echo {secret}"})])
    monkeypatch.setattr(credential, "get_api_client", lambda: client)

    result = runner.invoke(app, ["credential", "connect", "openai"], input="key\nkey\n")

    assert result.exit_code == 1
    assert secret not in result.output
    assert "safe credential reference" in result.output


def test_credential_connect_rejects_unsupported_provider_before_prompt_or_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeClient([])
    monkeypatch.setattr(credential, "get_api_client", lambda: client)

    result = runner.invoke(app, ["credential", "connect", "bedrock"])

    assert result.exit_code == 2
    assert "supported providers" in result.output
    assert client.calls == []


def test_agent_list_and_delete_use_registered_agent_endpoints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeClient(
        [
            FakeResponse(
                [
                    {
                        "id": "agent-id",
                        "name": "demo",
                        "agent_key": "agent_12345678",
                        "provider": "anthropic",
                        "model": "claude-sonnet-4-5",
                        "is_active": True,
                    }
                ]
            ),
            FakeResponse({}, status_code=204),
        ]
    )
    monkeypatch.setattr(agent, "get_api_client", lambda: client)

    listed = runner.invoke(app, ["agent", "list"])
    deleted = runner.invoke(app, ["agent", "delete", "agent-id", "--force"])

    assert listed.exit_code == 0, listed.output
    assert "demo" in listed.output
    assert deleted.exit_code == 0, deleted.output
    assert client.calls[0][:2] == ("GET", "/v1/agents")
    assert client.calls[1][:2] == ("DELETE", "/v1/agents/agent-id")


def test_approvals_list_limits_locally_and_approve_posts_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pending = [
        {
            "id": "first-approval-id",
            "tool_name": "read",
            "risk_score": 20,
            "requested_by": "agent-a",
            "created_at": "2026-08-20T12:00:00Z",
        },
        {
            "id": "second-approval-id",
            "tool_name": "write",
            "risk_score": 40,
            "requested_by": "agent-b",
            "created_at": "2026-08-20T12:00:00Z",
        },
    ]
    client = FakeClient(
        [
            FakeResponse(pending),
            FakeResponse({"id": "first-approval-id", "risk_score": 20, "tool_name": "read"}),
            FakeResponse({"decision": "approved"}),
        ]
    )
    monkeypatch.setattr(approvals, "get_api_client", lambda: client)

    listed = runner.invoke(app, ["approvals", "list", "--limit", "1"])
    approved = runner.invoke(app, ["approvals", "approve", "first-approval-id"])

    assert listed.exit_code == 0, listed.output
    assert "first-ap" in listed.output
    assert "second-a" not in listed.output
    assert approved.exit_code == 0, approved.output
    assert client.calls[-1][2]["json"]["decision"] == "approved"


def test_credential_list_and_remove_round_trip_project_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / ".identark" / "config.toml"
    save_config(
        ProjectConfig(
            project_name="demo",
            credentials=[CredentialRef(name="API_KEY", ref="vault://prod/key")],
        ),
        config_path,
    )
    monkeypatch.chdir(tmp_path)

    listed = runner.invoke(app, ["credential", "list"])
    removed = runner.invoke(app, ["credential", "remove", "API_KEY", "--force"])

    assert listed.exit_code == 0, listed.output
    assert "vault://prod/key" in listed.output
    assert removed.exit_code == 0, removed.output
    assert load_config(config_path).credentials == []


def test_mcp_server_list_uses_server_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeClient(
        [
            FakeResponse(
                {
                    "servers": [
                        {
                            "id": "server-12345678",
                            "name": "database",
                            "transport_type": "streamable_http",
                            "status": "active",
                            "tools": [{"name": "query"}],
                        }
                    ]
                }
            )
        ]
    )
    monkeypatch.setattr(mcp, "get_api_client", lambda: client)

    result = runner.invoke(app, ["mcp", "server", "list"])

    assert result.exit_code == 0, result.output
    assert "database" in result.output
    assert "streamable_http" in result.output
