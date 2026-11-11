"""The dev server listens beyond this machine only behind the password gate."""
import pytest

from run_app import bind_host


def test_local_by_default_and_never_open_without_a_password():
    assert bind_host({}) == "127.0.0.1"
    assert bind_host({"XBRL_BIND_HOST": "localhost"}) == "localhost"
    with pytest.raises(SystemExit):
        bind_host({"XBRL_BIND_HOST": "0.0.0.0"})
    with pytest.raises(SystemExit):
        bind_host({"XBRL_BIND_HOST": "0.0.0.0", "XBRL_ACCESS_PASSWORD": "  "})
    assert bind_host({"XBRL_BIND_HOST": "0.0.0.0", "XBRL_ACCESS_PASSWORD": "x"}) == "0.0.0.0"
