from __future__ import annotations


class ValidationObservation:
    """Observe structured diagnostics emitted after a public lifecycle checkpoint."""

    def __init__(self, context):
        self._reporter = context.diagnostics
        self._start = len(self._reporter.diagnostics)

    @property
    def diagnostics(self):
        return self._reporter.diagnostics[self._start :]

    @property
    def can_continue(self):
        return not any(item.severity in ("error", "fatal") for item in self.diagnostics)
