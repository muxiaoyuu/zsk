# Defines safe failure codes for API, graph, and worker boundaries.


class DependencyError(RuntimeError):
    """A local service is unavailable or returned an invalid response."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class AccessChanged(RuntimeError):
    """The caller's account, session, or evidence scope stopped being valid."""
