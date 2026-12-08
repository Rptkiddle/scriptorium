"""A stand-in login provider for the tests: it signs tokens with a key of
its own and serves its public keys, so no test reaches a real provider."""

import json
import time

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from scriptorium_server import members, notice, settings

ISSUER = "https://auth.test/realms/lab"
CLIENT = "scriptorium-mcp"


class Provider:
    """Signs tokens and serves its public keys, counting how often they are read."""

    def __init__(self, kid="k1"):
        self.kid, self.fetches = kid, 0
        self.private = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def jwks(self) -> dict:
        key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.private.public_key()))
        return {"keys": [{**key, "kid": self.kid, "use": "sig", "alg": "RS256"}]}

    def fetch(self, address: str) -> dict:
        self.fetches += 1
        if address.endswith("/.well-known/openid-configuration"):
            return {"jwks_uri": ISSUER + "/certs"}
        return self.jwks()

    def token(self, sub="person-1", **changed) -> str:
        """A token as the provider issues it; a claim given as None is left out."""
        claims = {"iss": ISSUER, "sub": sub, "aud": ["scriptorium-api", "account"],
                  "azp": CLIENT, "exp": int(time.time()) + 300,
                  "name": "Ada Lovelace", "email": "ada@example.org", **changed}
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(claims, self.private, algorithm="RS256", headers={"kid": self.kid})

    def headers(self, sub="person-1", **more) -> dict:
        """The request headers of a member who is logged in."""
        return {"Authorization": f"Bearer {self.token(sub)}", **more}


def switch_on(path) -> None:
    """Name the stand-in provider in a settings file."""
    settings.set_value("login.issuer", ISSUER, path)


def member(conn, sub: str, agreed: bool = True) -> int:
    """The id of the member with this identifier, made and committed if
    need be (as a first login makes it), and, unless `agreed` is False,
    with the notice accepted."""
    found = members.for_login(conn, ISSUER, sub)["id"]
    if agreed:
        notice.accept(conn, found, "dialog")
    conn.commit()
    return found
