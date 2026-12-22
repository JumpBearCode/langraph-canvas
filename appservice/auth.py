"""Who is calling, and a credential that acts as them.

azure mode: EasyAuth has already authenticated the user. We read their object
id from x-ms-client-principal and exchange the access token EasyAuth holds
(audience = this app) for a downstream token via On-Behalf-Of. The app proves
its own identity with a managed-identity assertion (FIC), so there is no secret.

No group is read or checked anywhere in this file, on purpose: Entra decides
who may sign in, Storage decides who may read and write.
"""

import base64
import json
import threading
import time

from shared import obs, settings

OID_CLAIM = "http://schemas.microsoft.com/identity/claims/objectidentifier"
# Entra codes meaning "the token EasyAuth handed us is stale": a silent
# /.auth/refresh is worth trying before sending the user through sign-in.
STALE_ASSERTION_CODES = {50013, 500133, 700024}


class AuthError(Exception):
    """status 401 with a reason the frontend acts on: 'refresh' | 'reauth' | 'no-session'."""

    def __init__(self, reason, codes=(), detail=""):
        self.reason, self.codes, self.detail = reason, list(codes), detail
        super().__init__(f"{reason} {codes} {detail}")


def principal(request):
    """{"oid", "name", "upn"} of the signed-in user."""
    if settings.IS_LOCAL:
        return dict(settings.LOCAL_USER)
    encoded = request.headers.get("x-ms-client-principal")
    if not encoded:
        # Never fall back to a default identity outside local mode.
        raise AuthError("no-session")
    claims = {}
    for claim in json.loads(base64.b64decode(encoded)).get("claims", []):
        claims.setdefault(claim.get("typ"), claim.get("val"))
    oid = claims.get(OID_CLAIM) or claims.get("oid")
    if not oid:
        raise AuthError("no-session", detail="no object id claim")
    upn = claims.get("preferred_username") or claims.get("upn") or ""
    return {"oid": oid, "name": claims.get("name") or upn or oid, "upn": upn}


_msal_lock = threading.Lock()
_msal_app = None


def _confidential_client():
    global _msal_app
    with _msal_lock:
        if _msal_app is None:
            import msal
            from azure.identity import ManagedIdentityCredential

            fic = ManagedIdentityCredential(client_id=settings.FIC_CLIENT_ID)
            _msal_app = msal.ConfidentialClientApplication(
                settings.APP_CLIENT_ID,
                authority=f"https://login.microsoftonline.com/{settings.TENANT_ID}",
                # Called by MSAL whenever it needs to prove the app's identity.
                client_credential={
                    "client_assertion": lambda: fic.get_token("api://AzureADTokenExchange/.default").token
                },
            )
        return _msal_app


class OboCredential:
    """azure-core TokenCredential that returns tokens for the signed-in user."""

    def __init__(self, user_assertion, oid):
        self._assertion, self._oid = user_assertion, oid

    def get_token(self, *scopes, **_):
        from azure.core.credentials import AccessToken

        started = time.monotonic()
        result = _confidential_client().acquire_token_on_behalf_of(self._assertion, list(scopes))
        ms = int((time.monotonic() - started) * 1000)
        if "access_token" in result:
            obs.event("OBO", outcome="ok", user=self._oid, scope=scopes[0], ms=ms)
            return AccessToken(result["access_token"], int(time.time()) + int(result.get("expires_in", 300)))
        codes = result.get("error_codes") or []
        # Log what Entra said, not a guess about why (expiry / Conditional Access / ...).
        obs.event(
            "OBO", outcome="fail", user=self._oid, scope=scopes[0], ms=ms,
            error=result.get("error"), suberror=result.get("suberror"), codes=codes,
            correlation=result.get("correlation_id"),
        )
        reason = "refresh" if STALE_ASSERTION_CODES & set(codes) else "reauth"
        raise AuthError(reason, codes, result.get("error", ""))


def access_token(request, user):
    """The user's access token for this app, as EasyAuth stored it at sign-in.
    It is the input to On-Behalf-Of, and what the runtime API accepts as a bearer token."""
    token = request.headers.get("x-ms-token-aad-access-token")
    if not token:
        obs.event("OBO", outcome="no-token-header", user=user["oid"])
        raise AuthError("refresh", detail="EasyAuth did not supply an access token")
    return token


def user_credential(request, user):
    return OboCredential(access_token(request, user), user["oid"])
