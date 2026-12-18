from urllib.parse import urlsplit


def is_allowed_websocket_origin(origin, request_host=None):
    if origin is None or origin in {"null", "file://"}:
        return True
    if not isinstance(origin, str):
        return False
    try:
        parsed = urlsplit(origin)
        parsed.port
        return (
            parsed.scheme in {"http", "https"}
            and (
                parsed.hostname in {"localhost", "127.0.0.1", "::1"}
                or (
                    request_host is not None
                    and parsed.hostname == urlsplit(f"//{request_host}").hostname
                )
            )
            and parsed.username is None
            and parsed.password is None
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        return False
