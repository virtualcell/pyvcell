"""Identify pyvcell on every VCell API call.

The VCell server logs the ``VCell-Client`` and ``VCell-Client-Version`` headers with each request
(vcell ``docs/api-style-guide.md`` §6.3 and §7.1), which is how it learns which pyvcell versions still
use which endpoints before any of them is changed or retired.

This lives outside the generated client (``_internal/api/vcell_client``) so regenerating it does not
remove the headers.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pyvcell._internal.api.vcell_client.api_client import ApiClient

CLIENT_HEADER = "VCell-Client"
VERSION_HEADER = "VCell-Client-Version"
CLIENT_NAME = "pyvcell"
UNKNOWN_VERSION = "unknown"


def client_version() -> str:
    """The installed pyvcell version, or ``"unknown"`` when it is not installed as a package."""
    try:
        return version("pyvcell")
    except PackageNotFoundError:
        return UNKNOWN_VERSION


def identification_headers() -> dict[str, str]:
    """The identification headers, for requests made without the generated client."""
    return {CLIENT_HEADER: CLIENT_NAME, VERSION_HEADER: client_version()}


def identify(api_client: ApiClient) -> ApiClient:
    """Add the identification headers and a ``pyvcell/<version>`` User-Agent to ``api_client``."""
    for name, value in identification_headers().items():
        api_client.set_default_header(name, value)  # type: ignore[no-untyped-call]
    api_client.user_agent = f"{CLIENT_NAME}/{client_version()}"
    return api_client
