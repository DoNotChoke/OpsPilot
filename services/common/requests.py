"""What counts as a request. Spark and Flink both use this, so that they count the same."""

# flagd's clients keep such a call open for ten minutes to hear of changes, and it ends with an
# error. Its duration and its error say nothing about how requests are answered.
OPEN_CALL = "/EventStream"


def is_request(name: str) -> bool:
    """Whether a span with this name is a request, and not a connection that stays open."""
    return not name.endswith(OPEN_CALL)
