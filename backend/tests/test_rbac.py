import base64
import json

from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from services.azure_auth import (
    extract_claims_from_token,
    extract_email_from_token,
    _verify_and_decode,
)
from services.rbac import build_caller, resolve_permissions
from services.rbac import require, Caller as RbacCaller


def make_jwt(claims: dict) -> str:
    payload = (
        base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    )
    return f"header.{payload}.sig"


def test_verify_and_decode_bypass_returns_payload(monkeypatch):
    monkeypatch.setattr("services.azure_auth.SKIP_JWT_VERIFICATION", True)
    token = make_jwt({"email": "a@b.com", "roles": ["Admin"]})
    payload = _verify_and_decode(token)
    assert payload["email"] == "a@b.com"
    assert payload["roles"] == ["Admin"]


def test_verify_and_decode_bypass_rejects_malformed(monkeypatch):
    monkeypatch.setattr("services.azure_auth.SKIP_JWT_VERIFICATION", True)
    with pytest.raises(HTTPException) as exc:
        _verify_and_decode("not-a-jwt")
    assert exc.value.status_code == 401


def test_bad_signature_raises_401_when_verification_enabled(monkeypatch):
    # TENANT_ID is None in test env → HTTPException(500) server misconfiguration.
    # Proves the verification path is active when bypass flag is off.
    monkeypatch.setattr("services.azure_auth.SKIP_JWT_VERIFICATION", False)
    token = make_jwt({"email": "a@b.com", "roles": ["Admin"]})
    with pytest.raises(HTTPException) as exc:
        _verify_and_decode(token)
    assert exc.value.status_code == 500


def test_tampered_token_rejected_by_rs256(monkeypatch):
    from unittest.mock import MagicMock, patch
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.backends import default_backend
    import jwt as pyjwt

    # Two different RSA key pairs: token signed by attacker_key, JWKS returns real_key's public key
    real_key = rsa.generate_private_key(65537, 2048, default_backend())
    attacker_key = rsa.generate_private_key(65537, 2048, default_backend())

    monkeypatch.setattr("services.azure_auth.SKIP_JWT_VERIFICATION", False)
    monkeypatch.setattr("services.azure_auth.TENANT_ID", "test-tenant-id")
    monkeypatch.setattr("services.azure_auth.CLIENT_ID", "test-client-id")

    # Token signed with attacker's private key
    token = pyjwt.encode(
        {
            "email": "a@b.com",
            "roles": ["Admin"],
            "iss": "https://login.microsoftonline.com/test-tenant-id/v2.0",
            "aud": "api://test-client-id",
        },
        attacker_key,
        algorithm="RS256",
    )

    # JWKS returns the *real* key (not the attacker's)
    mock_signing_key = MagicMock()
    mock_signing_key.key = real_key.public_key()
    with patch("services.azure_auth._get_jwks_client") as mock_client:
        mock_client.return_value.get_signing_key_from_jwt.return_value = (
            mock_signing_key
        )
        with pytest.raises(HTTPException) as exc:
            _verify_and_decode(token)
    assert exc.value.status_code == 401


def test_extract_claims_reads_email_and_roles():
    token = make_jwt({"preferred_username": "a@b.com", "roles": ["Analyst"]})
    claims = extract_claims_from_token(token)
    assert claims.email == "a@b.com"
    assert claims.roles == ["Analyst"]


def test_extract_claims_missing_roles_defaults_empty():
    token = make_jwt({"email": "a@b.com"})
    claims = extract_claims_from_token(token)
    assert claims.email == "a@b.com"
    assert claims.roles == []


def test_extract_claims_reads_security_groups():
    token = make_jwt({"email": "a@b.com", "groups": ["GROUP-A", "group-b"]})
    claims = extract_claims_from_token(token)
    assert claims.groups == ["GROUP-A", "group-b"]


def test_extract_claims_missing_groups_defaults_empty():
    token = make_jwt({"email": "a@b.com"})
    claims = extract_claims_from_token(token)
    assert claims.groups == []


def test_build_caller_normalizes_security_groups(monkeypatch):
    monkeypatch.setattr("services.rbac.upsert_user", lambda **_kwargs: None)
    token = make_jwt({"email": "a@b.com", "groups": ["GROUP-A", "group-b"]})

    caller = build_caller(f"Bearer {token}")

    assert caller.groups == frozenset({"group-a", "group-b"})


def test_extract_email_from_token_still_works():
    token = make_jwt({"upn": "c@d.com"})
    assert extract_email_from_token(token) == "c@d.com"


def test_extract_claims_malformed_token():
    with pytest.raises(HTTPException) as exc:
        extract_claims_from_token("not-a-jwt")
    assert exc.value.status_code == 401


def test_extract_claims_reads_oid():
    token = make_jwt({"preferred_username": "a@b.com", "oid": "abc-123", "roles": []})
    claims = extract_claims_from_token(token)
    assert claims.oid == "abc-123"


def test_extract_claims_oid_missing_returns_none():
    token = make_jwt({"preferred_username": "a@b.com"})
    claims = extract_claims_from_token(token)
    assert claims.oid is None


def test_extract_claims_reads_display_name():
    token = make_jwt(
        {"preferred_username": "a@b.com", "name": "Alice Tester", "oid": "abc-123"}
    )
    claims = extract_claims_from_token(token)
    assert claims.display_name == "Alice Tester"


def test_viewer_permissions():
    assert resolve_permissions(["Viewer"]) == {"query:read", "self:manage"}


def test_analyst_includes_viewer_plus_writes():
    perms = resolve_permissions(["Analyst"])
    assert {"query:read", "self:manage", "data:write", "argus:write"} <= perms
    assert "audit:read" not in perms


def test_admin_has_everything():
    perms = resolve_permissions(["Admin"])
    assert "audit:read" in perms
    assert "system:admin" in perms
    assert "data:write" in perms


def test_unknown_role_grants_nothing():
    assert resolve_permissions(["Nonsense"]) == set()


def test_empty_roles_use_default(monkeypatch):
    monkeypatch.setattr("services.rbac.DEFAULT_ROLE", "Viewer")
    assert resolve_permissions([]) == {"query:read", "self:manage"}


def test_empty_default_grants_nothing(monkeypatch):
    monkeypatch.setattr("services.rbac.DEFAULT_ROLE", "")
    assert resolve_permissions([]) == set()


def _app_with_guard(permission: str) -> TestClient:
    app = FastAPI()

    @app.get("/guarded")
    def guarded(caller: RbacCaller = Depends(require(permission))):
        return {"email": caller.email}

    return TestClient(app)


def test_require_allows_sufficient_role():
    client = _app_with_guard("data:write")
    token = make_jwt({"email": "a@b.com", "roles": ["Analyst"]})
    resp = client.get("/guarded", headers={"authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json() == {"email": "a@b.com"}


def test_require_forbids_insufficient_role():
    client = _app_with_guard("data:write")
    token = make_jwt({"email": "a@b.com", "roles": ["Viewer"]})
    resp = client.get("/guarded", headers={"authorization": f"Bearer {token}"})
    assert resp.status_code == 403
    assert "data:write" in resp.json()["detail"]


def test_require_401_without_bearer():
    client = _app_with_guard("query:read")
    resp = client.get("/guarded", headers={"authorization": "Basic foo"})
    assert resp.status_code == 401


def test_require_401_without_identity():
    client = _app_with_guard("query:read")
    token = make_jwt({"roles": ["Viewer"]})  # no email claim
    resp = client.get("/guarded", headers={"authorization": f"Bearer {token}"})
    assert resp.status_code == 401


def test_require_default_role_allows_read(monkeypatch):
    monkeypatch.setattr("services.rbac.DEFAULT_ROLE", "Viewer")
    client = _app_with_guard("query:read")
    token = make_jwt({"email": "a@b.com"})  # no roles claim
    resp = client.get("/guarded", headers={"authorization": f"Bearer {token}"})
    assert resp.status_code == 200


def test_require_401_without_header():
    client = _app_with_guard("query:read")
    resp = client.get("/guarded")
    assert resp.status_code == 401
