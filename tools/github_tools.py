"""Optional read-only GitHub helpers; intentionally no write operations."""
def repository_available() -> bool:
    try:
        import requests  # noqa: F401
        return True
    except ImportError:
        return False
