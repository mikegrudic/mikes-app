class JobError(Exception):
    """A failure whose message is meant for the user; reported as is, without the exception's type."""
