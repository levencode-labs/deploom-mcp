"""Stable, non-sensitive diagnostics for failed process ownership guarantees."""


class ProcessRunnerError(RuntimeError):
    """A failed ownership guarantee, never a successful or retryable run.

    Only fixed host diagnostics cross the API boundary. Exception causes, child
    output, command arguments and environment values are deliberately excluded.
    """

    _DETAILS = {
        "PROCESS_TREE_OWNERSHIP_UNAVAILABLE": (
            "PROCESS_ADMISSION",
            "The host cannot guarantee ownership of the requested process tree.",
            "PROCESS_TREE_OWNERSHIP",
            "USE_SUPPORTED_PROCESS_HOST",
            "Run on a host with the required process ownership facilities enabled.",
        ),
        "PROCESS_TREE_STOP_UNCONFIRMED": (
            "PROCESS_CLEANUP",
            "Termination of the owned process tree could not be confirmed.",
            "PROCESS_TREE_STOP_CONFIRMATION",
            "CONFIRM_PROCESS_CLEANUP",
            "Confirm that the owned processes have stopped before starting another operation.",
        ),
    }

    def __init__(self, code):
        if code not in self._DETAILS:
            raise ValueError("Unknown process ownership error code")
        self.code = code
        super().__init__(code)

    def details(self):
        phase, message, missing, action, instruction = self._DETAILS[self.code]
        return {
            "code": self.code,
            "phase": phase,
            "message": message,
            "retryable": False,
            "missingEvidence": [missing],
            "nextActions": [{"code": action, "action": instruction}],
        }
