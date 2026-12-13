"""Offline issuer integration. All signing keys are ephemeral and local."""

import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
jwt = pytest.importorskip("jwt")
rsa = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.rsa")

from fastapi.testclient import TestClient  # noqa: E402

from aetheragents.server import create_app  # noqa: E402
from aetheragents.studio_sso import OIDCResolver  # noqa: E402
from aetheragents.workspace import Identity, StudioSettings  # noqa: E402

ISSUER = "https://company.example/identity/"
AUDIENCE = "studio-service"
SUBJECT = "staff-123"
MEMBER = Identity(workspace="checkout", user="jules", role="operator")


@pytest.fixture(scope="module")
def key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def key_set(key, kid="company-A", **overrides):
    public = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    return {"keys": [{**public, "alg": "RS256", "kid": kid, "use": "sig", **overrides}]}


def resolver(**kwargs):
    return OIDCResolver(issuer=ISSUER, audience=AUDIENCE, subjects={SUBJECT: MEMBER}, **kwargs)


def token(key, *, kid="company-A", typ="at+jwt", extra_headers=None, **overrides):
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": SUBJECT,
        "iat": now,
        "exp": now + 180,
        "workspace": "other",
        "role": "admin",
        "user": "spoofed",
        **overrides,
    }
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(
        claims, key, algorithm="RS256", headers={"kid": kid, "typ": typ, **(extra_headers or {})}
    )


def app_client(tmp_path, resolve):
    settings = StudioSettings(database=tmp_path / "studio.sqlite", identity_resolver=resolve)
    return TestClient(create_app({}, studio_settings=settings))


def test_verified_subject_uses_server_grant_and_rejects_spoofed_role(tmp_path, key):
    client = app_client(tmp_path, resolver(jwks=key_set(key)))
    for access in (token(key), token(key, typ="JWT", token_use="access")):
        headers = {"Authorization": f"Bearer {access}"}
        assert (
            client.get("/studio/api/workflows", headers=headers).json()["identity"]
            == MEMBER.model_dump()
        )
        assert (
            client.post(
                "/studio/api/controls", json={"control": "runs", "paused": True}, headers=headers
            ).status_code
            == 403
        )
    assert client.get("/studio/api/workflows").status_code == 401


def test_malformed_expired_untrusted_or_identity_tokens_are_denied(tmp_path, key):
    client = app_client(tmp_path, resolver(jwks=key_set(key)))
    wrong_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    invalid = [
        "not-a-jwt",
        jwt.encode({"sub": SUBJECT}, "x" * 32, algorithm="HS256", headers={"kid": "company-A"}),
        token(wrong_key),
        token(key, typ="JWT"),
        token(key, token_use="id"),
        token(key, exp=5),
        token(key, exp=None),
        token(key, iat=None),
        token(key, nbf=2**35),
        token(key, kid="unknown"),
        token(key, sub="other"),
        token(key, iss=ISSUER[:-1]),
        token(key, aud="another-service"),
        token(key, iat=2**35),
    ]
    for access in invalid:
        response = client.get(
            "/studio/api/workflows", headers={"Authorization": f"Bearer {access}"}
        )
        assert response.status_code == 401 and access not in response.text


@pytest.mark.parametrize(
    "uri", ["http://keys.example/test", "https://bad@keys.example/jwks", "file:///tmp/test", ""]
)
def test_disallow_invalid_key_sources(uri):
    with pytest.raises(ValueError):
        resolver(jwks_url=uri)


def test_pinned_remote_key_cache_ignores_untrusted_jku_and_rotates(tmp_path, key, monkeypatch):
    endpoint = "https://company.example/signing-keys"
    rotated = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    calls = []

    def fetch(client):
        calls.append(client.uri)
        return key_set(key) if len(calls) == 1 else key_set(rotated, "company-B")

    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", fetch)
    verify = resolver(jwks_url=endpoint)
    client = app_client(tmp_path, verify)

    def status(access):
        return client.get(
            "/studio/api/workflows", headers={"Authorization": f"Bearer {access}"}
        ).status_code

    original = token(key, extra_headers={"jku": "https://attacker.invalid/keys"})
    assert status(original) == 200
    assert status(token(key, kid="bogus")) == 401
    assert calls == [endpoint]
    verify._client.get_jwk_set(refresh=True)
    assert status(token(rotated, kid="company-B")) == 200
    assert status(original) == 401
    assert calls == [endpoint, endpoint]


def test_signing_key_outage_never_exposes_provider_error(tmp_path, key, monkeypatch):
    def offline(client):
        raise jwt.PyJWKClientError("internal provider failure")

    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", offline)
    client = app_client(tmp_path, resolver(jwks_url="https://company.example/keys"))
    response = client.get(
        "/studio/api/workflows", headers={"Authorization": f"Bearer {token(key)}"}
    )
    assert response.status_code == 503
    assert "internal provider failure" not in response.text
