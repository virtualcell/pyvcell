from pyvcell._internal.api.vcell_client.api_client import ApiClient
from pyvcell._internal.api.vcell_client.configuration import Configuration
from pyvcell._internal.client_identification import (
    CLIENT_HEADER,
    CLIENT_NAME,
    VERSION_HEADER,
    client_version,
    identification_headers,
    identify,
)
from pyvcell.vcml.vcml_remote import connect


def test_identify_sets_headers_and_user_agent() -> None:
    client = identify(ApiClient(configuration=Configuration(host="https://vcell.example")))
    assert client.default_headers[CLIENT_HEADER] == CLIENT_NAME
    assert client.default_headers[VERSION_HEADER] == client_version()
    assert client.user_agent == f"pyvcell/{client_version()}"


def test_version_is_the_installed_package_version() -> None:
    assert client_version() != "unknown"
    assert identification_headers() == {CLIENT_HEADER: CLIENT_NAME, VERSION_HEADER: client_version()}


def test_anonymous_connect_identifies_the_client() -> None:
    session = connect(api_base_url="https://vcell.example")
    assert session._api_client.default_headers[CLIENT_HEADER] == CLIENT_NAME
