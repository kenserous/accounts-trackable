class ServiceError(Exception):
    """A sanitised service failure safe to display in the CLI."""


class SignInCancelled(ServiceError):
    """The user declined sign-in or the browser did not respond in time."""


class InvalidPageToken(ServiceError):
    """A saved listing can no longer be continued."""


class ExpiredHistory(ServiceError):
    """Gmail no longer has changes back to the saved cursor."""
