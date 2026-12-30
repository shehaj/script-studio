class StudioError(Exception):
    """A problem to show to the user as it is."""


class Denied(StudioError):
    """The user is not allowed to do this."""
