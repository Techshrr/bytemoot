class InvitationError(Exception):
    """Internal rejection code; HTTP callers must use neutral public messages."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)
