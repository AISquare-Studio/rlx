"""Signing in and out: the steps around the device flow that are not UI.

The interactive part (printing the code, opening the browser, the live
countdown, the poll loop) lives in ``cli/auth.py``. This module completes a
sign-in once the token endpoint has answered, signs out, and answers "who am I"
questions from the stored session. It talks to the identity provider only
through ``services/iam.py``.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from aisquare.core import program as prog
from aisquare.services import iam


def complete_sign_in(
    api_url: str, endpoints: iam.Endpoints, token_response: dict[str, Any], *, client_id: str
) -> iam.Session:
    """Identify the user, store the session, and retire the previous token of this issuer.

    ``client_id`` is the client that started the grant (``DeviceAuthorization.client_id``):
    the token is that client's, so the session is stored as that client's. Who it is comes
    from the token answer itself (``iam.who_signed_in``). ``api_url`` stays the name of the
    environment the session belongs to; ``endpoints.issuer`` is where it was made.
    """
    access_token = str(token_response["access_token"])
    expires_in = token_response.get("expires_in")
    scope = str(token_response.get("scope") or iam.SCOPE)
    claims = iam.who_signed_in(endpoints, token_response, client_id=client_id)
    previous = iam.stored_session()
    session = iam.store_session(
        api_url=api_url,
        token=access_token,
        expires_in=int(expires_in) if expires_in else None,
        scope=scope,
        claims=claims,
        client_id=client_id,
        issuer=endpoints.issuer,
        refresh_token=str(token_response.get("refresh_token") or ""),
        sign_in_ends_at=iam.sign_in_end(token_response),
    )
    _retire(previous, endpoints, access_token)
    return session


def _retire(previous: iam.Session | None, endpoints: iam.Endpoints, new_token: str) -> None:
    """Revoke the session this sign-in replaced, but only at the sign-in service that issued it.

    A stored token belongs to ``previous.issued_by``. Sending it to any other
    server's revocation endpoint would hand that server a live bearer for the
    first one, so a sign-in at another sign-in service leaves the old token alone
    (it expires on its own). So does the first sign-in after the move: the token
    before it was made at the API's own ``/o``. Best effort: a failed revoke is
    not a failed sign-in. It is revoked as its own client, which need not be the
    new session's: an rlx sign-in retires a session ``aisquare-cli`` started.
    """
    if previous is None or previous.token == new_token:
        return
    if previous.issued_by.rstrip("/") != endpoints.issuer.rstrip("/"):
        return
    iam.revoke(endpoints, previous)


def sign_in_with_token(api_url: str, token: str) -> iam.Session:
    """``login --with-token``: a token obtained elsewhere, checked against userinfo, then stored.

    Retires the session it replaces exactly like the browser flow does, so the
    two ways of signing in agree about what "replaces" means. A token names nobody, so a
    sign-in service with no userinfo endpoint cannot say whose it is, and it is not stored.
    """
    if not token:
        raise iam.IamError("invalid_token", "No token was read from stdin.")
    endpoints = iam.discover(iam.sign_in_for(api_url).issuer)
    if not endpoints.userinfo:
        raise iam.IamError(
            "invalid_token",
            f"{endpoints.issuer} cannot say whose token this is, so it was not stored."
            + prog.shell_advice(
                f" Sign in with {prog.word()} login, or give a program its token in "
                f"{iam.TOKEN_ENV_VAR}."
            ),
        )
    try:
        claims = iam.fetch_userinfo(endpoints, token)
    except iam.IamError as exc:
        if exc.code == "session_expired":
            raise iam.IamError(
                "invalid_token", "That token was not accepted. It may be expired or revoked."
            ) from exc
        raise
    previous = iam.stored_session()
    # Which client the token was issued to is not known here, and userinfo does not
    # say; it is stored as aisquare-cli's, as every pasted token was before 0.10.1.
    session = iam.store_session(
        api_url=api_url,
        token=token,
        expires_in=None,
        scope="",
        claims=claims,
        client_id=iam.FALLBACK_CLIENT_ID,
        issuer=endpoints.issuer,
    )
    _retire(previous, endpoints, token)
    return session


class SignedOut(NamedTuple):
    """What :func:`sign_out` did.

    ``revoked``: the server revoked the session. ``restricted``: the
    credentials file left behind is still this account's alone. The service
    says so on stderr when it is not, which the fleet UI never shows, so the
    answer comes back with the result, as ``Session.unrestricted`` does for a
    sign-in.
    """

    revoked: bool
    restricted: bool
    from_before_the_move: bool = False
    """The sign-in was made before the move: it was given back to the old address (when
    ``revoked``) or not, and forgotten either way."""
    old_address: str = ""
    """For a sign-in from before the move, what its old address did:
    ``iam.give_back_from_before_the_move``'s answer."""


def sign_out(session: iam.Session) -> SignedOut:
    """Revoke at the sign-in service that issued it (as the session's own client) when it can
    be reached, then forget, under the renewal's lock (``iam.renewal_lock``): a renewal whose
    answer is on its way finishes first, its new refresh token is the one given back, and it
    cannot write a pair after the sign-in is forgotten. A sign-in from before the move
    (``iam.from_before_the_move``) is given back to the address that issued it, in the one
    call that goes there, and forgotten whether that address answers or not."""
    if iam.from_before_the_move(session):
        did = iam.give_back_from_before_the_move(session)
        return SignedOut(
            revoked=did == "given back",
            restricted=iam.clear_session(),
            from_before_the_move=True,
            old_address=did,
        )
    try:
        with iam.renewal_lock():
            # Under the renewal's lock, the file again: a renewal that turned the pair
            # meanwhile has written its new refresh token, and that is the one to give back.
            current = iam.stored_session()
            if current is not None and current.issued_by == session.issued_by:
                session = current
            return SignedOut(revoked=_revoked(session), restricted=iam.clear_session())
    except iam.IamError:  # the lock was held past its wait: give back what was read
        return SignedOut(revoked=_revoked(session), restricted=iam.clear_session())


def _revoked(session: iam.Session) -> bool:
    """Whether the sign-in service that issued ``session`` took it back (RFC 7009)."""
    try:
        return iam.revoke(iam.discover(session.issued_by), session)
    except iam.IamError:
        return False


def live_check(session: iam.Session) -> dict[str, Any]:
    """Ask the server whether the session still works. Never raises.

    The sign-in service that issued it answers, at its userinfo endpoint; ``AISQUARE_TOKEN``'s
    is asked about at the environment's. One with no userinfo endpoint cannot be asked here.
    """
    try:
        issuer = (
            iam.sign_in_for(session.api_url).issuer
            if session.source == "env"
            else session.issued_by
        )
        endpoints = iam.discover(issuer)
        if not endpoints.userinfo:
            return {
                "ok": False,
                "error": "no_live_check",
                "message": f"{endpoints.issuer} offers no way to check a session from here.",
            }
        claims = iam.fetch_userinfo(endpoints, session.token)
    except iam.IamError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}
    return {"ok": True, "email": str(claims.get("email", "")), "sub": str(claims.get("sub", ""))}
