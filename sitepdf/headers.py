"""The shapes HTTP headers take: as stored in the archive, and as given to the browser.

Stored headers are [name, value] pairs in the order received, so repeated
names and their order survive. Headers that carry credentials are never
stored: an archive can be exported and handed to someone else.
"""

PRIVATE_REQUEST = frozenset({"cookie", "authorization", "proxy-authorization"})
PRIVATE_RESPONSE = frozenset({"set-cookie"})


def pairs(headers) -> list[list[str]]:
    """Headers as [name, value] pairs, from a dict, pairs, or Playwright's headers_array."""
    if isinstance(headers, dict):
        return [[name, value] for name, value in headers.items()]
    out = []
    for item in headers:
        if isinstance(item, dict):
            out.append([item["name"], item["value"]])
        else:
            name, value = item
            out.append([name, value])
    return out


def _without(headers, private: frozenset) -> list[list[str]]:
    return [[n, v] for n, v in pairs(headers) if n.lower() not in private]


def response_pairs(response) -> list[list[str]]:
    """A response's headers to store: as sent when the response can say, without cookies."""
    array = getattr(response, "headers_array", None)
    return _without(array if array is not None else response.headers, PRIVATE_RESPONSE)


def stored_response_pairs(headers) -> list[list[str]]:
    """Response headers from another tool's file, as this archive stores them."""
    return _without(headers, PRIVATE_RESPONSE)


def request_pairs(headers, *, keep_user_agent: bool = True) -> list[list[str]]:
    """Request headers to store, without credentials.

    keep_user_agent is False when the user gave their own User-Agent, which
    may hold a contact address and is promised not to be stored.
    """
    private = PRIVATE_REQUEST if keep_user_agent else PRIVATE_REQUEST | {"user-agent"}
    return _without(headers, private)


def as_dict(headers) -> dict[str, str]:
    """Lower-case names; the values of a repeated name joined in order.

    A value sent twice for one name is kept once, as Playwright's own dict
    does: two "access-control-allow-origin: *" must not become "*, *".
    """
    seen: dict[str, list[str]] = {}
    for name, value in pairs(headers):
        values = seen.setdefault(name.lower(), [])
        if value not in values:
            values.append(value)
    return {name: ", ".join(values) for name, values in seen.items()}
