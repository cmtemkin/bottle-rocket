"""Errors shared by every layer. Each message is short enough to show or speak as-is."""

from __future__ import annotations


class NanitError(Exception):
    """Base class for everything this package raises on purpose."""


class AuthError(NanitError):
    """The session is missing or was rejected and refresh did not help: run `nanit login`."""


class MfaRequired(NanitError):
    """Login needs the code Nanit just sent. Carries the mfa_token to send back with it."""

    def __init__(self, mfa_token: str) -> None:
        super().__init__("MFA code required")
        self.mfa_token = mfa_token


class ApiError(NanitError):
    """Nanit could not be reached or answered with something unexpected. Not an auth problem."""


class SessionStoreError(NanitError):
    """The place the session is kept (the Vercel Blob store) could not be read or written."""


class BabyNotFound(NanitError):
    """No baby matches, or the account has several and none was chosen."""


class WriteNotSupported(NanitError):
    """A write was asked for that has no Nanit endpoint behind it at all."""


class WriteRejected(NanitError):
    """Nanit refused a write (for example HTTP 422 with a validation message).

    ``status`` is the HTTP status and ``detail`` is Nanit's own answer, kept verbatim
    (trimmed), because for the unofficial write endpoints that answer is what says how the
    request has to change.
    """

    def __init__(self, message: str, status: int, detail: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.detail = detail


class UnknownMedication(WriteRejected):
    """Nanit has no medication with that id (HTTP 422 "unknown medication_id")."""


class WriteUnconfirmed(ApiError):
    """A write was sent but no clear answer came back (timeout, dropped connection, HTTP 5xx).

    Nanit may or may not have stored it, so nothing may claim "nothing was logged": the
    person has to look in the Nanit app before trying again, or a retry can make a duplicate.
    """


class ParseError(NanitError):
    """Text could not be turned into exactly one log entry. The message says why, briefly."""
