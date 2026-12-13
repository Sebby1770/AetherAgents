"""Optional Studio identity resolver for an enterprise issuer's JWT access tokens.

The issuer URL, audience, key source and subject grants are deployment settings.
Only the subject from a verified access token selects a server-managed grant.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from starlette.exceptions import HTTPException
from starlette.requests import Request

from .workspace import Identity


def _https(value: str) -> None:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.fragment
        or parsed.query
        or value.strip() != value
    ):
        raise ValueError("Use an HTTPS endpoint without credentials, query or fragment.")


class OIDCResolver:
    """Accept RS256 access tokens from one pinned issuer for one Studio audience.

    Supply either an HTTPS JWKS URL or an offline set of public signing keys.
    Publish overlapping keys for at least cache_seconds during a key rotation.
    """

    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        subjects: Mapping[str, Identity],
        jwks_url: str | None = None,
        jwks: dict[str, Any] | None = None,
        cache_seconds: int = 300,
    ):
        try:
            import jwt
            from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
        except ImportError as exc:
            raise ImportError(
                "Install 'aetheragents[server,sso]' for signed Studio tokens."
            ) from exc

        _https(issuer)
        if not audience.strip() or not subjects or any(not sub.strip() for sub in subjects):
            raise ValueError("A Studio audience and named subject grants are required.")
        if (jwks_url is None) == (jwks is None):
            raise ValueError("Configure exactly one remote or pinned JWKS.")
        if type(cache_seconds) is not int or cache_seconds < 1:
            raise ValueError("The signing key cache lifetime must be a positive integer.")
        self._issuer = issuer
        self._audience = audience
        self._subjects = {sub: Identity.model_validate(grant) for sub, grant in subjects.items()}
        self._jwt = jwt
        self._public_key = RSAPublicKey
        self._lock = threading.Lock()
        self._client = None
        self._keys = None
        if jwks_url is not None:
            _https(jwks_url)
            self._client = jwt.PyJWKClient(jwks_url, timeout=5, lifespan=cache_seconds)
        elif jwks is not None:
            self._keys = jwt.PyJWKSet.from_dict(jwks)

    def _verify(self, token: str) -> Identity | None:
        jwt = self._jwt
        try:
            headers = jwt.get_unverified_header(token)
            kid = headers.get("kid")
            if headers.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
                return None
            keys = self._keys
            if self._client is not None:
                # Fetch only our configured URL. An arbitrary kid never forces
                # a refresh of a cached set or forwards the caller's token.
                try:
                    with self._lock:
                        keys = self._client.get_jwk_set()
                except (jwt.PyJWTError, ValueError, OSError, TypeError) as exc:
                    raise HTTPException(503, "Studio signing keys unavailable.") from exc
            if keys is None:
                return None
            matches = [jwk for jwk in keys.keys if jwk.key_id == kid]
            if len(matches) != 1:
                return None
            jwk = matches[0]
            if (
                jwk.algorithm_name != "RS256"
                or jwk.public_key_use not in (None, "sig")
                or not isinstance(jwk.key, self._public_key)
                or jwk.key.key_size < 2048
            ):
                return None
            claims = jwt.decode(
                token,
                jwk.key,
                algorithms=["RS256"],
                audience=self._audience,
                issuer=self._issuer,
                options={"require": ["iss", "aud", "sub", "exp", "iat"]},
            )
            # The same issuer can sign ID tokens. Require an access-token
            # marker and reject a contradictory token_use even on at+jwt.
            usage = claims.get("token_use")
            if usage is not None and usage != "access":
                return None
            if usage != "access" and headers.get("typ", "").lower() not in {
                "at+jwt",
                "application/at+jwt",
            }:
                return None
            return self._subjects.get(claims["sub"])
        except (
            jwt.PyJWTError,
            ValueError,
            TypeError,
            OverflowError,
            AttributeError,
            RecursionError,
        ):
            return None

    async def __call__(self, request: Request) -> Identity | None:
        values = request.headers.getlist("authorization")
        if len(values) != 1:
            return None
        scheme, _, token = values[0].partition(" ")
        if scheme.lower() != "bearer" or not token or len(token) > 16384 or not token.isascii():
            return None
        return await asyncio.to_thread(self._verify, token)
