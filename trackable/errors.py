class ServiceError(Exception):
    """A sanitised service failure safe to display in the CLI."""


class InvalidPageToken(ServiceError):
    """A saved listing can no longer be continued."""


class ExpiredHistory(ServiceError):
    """Gmail no longer has changes back to the saved cursor."""
