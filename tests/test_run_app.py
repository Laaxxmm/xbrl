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


def test_trusted_hosts_follow_the_lan_address(monkeypatch):
    """A static .env list goes stale when DHCP moves the machine: bound to the
    LAN, the current address must be trusted automatically (7 Dec: requests
    naming 172.16.2.170 got 400 because .env still said 172.16.1.97)."""
    import app as appmod
    monkeypatch.setattr(appmod, "local_addresses", lambda: {"10.1.2.3"})
    hosts = appmod.trusted_hosts({"XBRL_BIND_HOST": "0.0.0.0"})
    assert "10.1.2.3" in hosts and "localhost" in hosts and "127.0.0.1" in hosts
    assert "10.1.2.3" not in appmod.trusted_hosts({})       # local-only stays local
    assert appmod.trusted_hosts({"XBRL_TRUSTED_HOSTS": "a.test, b.test"})[:2] == [
        "a.test", "b.test"]


def test_a_listed_lan_host_with_a_port_is_accepted(tmp_path):
    import os
    from app import create_app
    app = create_app({"APP_DB": os.path.join(str(tmp_path), "app.db"),
                      "CLIENTS_ROOT": os.path.join(str(tmp_path), "clients"),
                      "TESTING": True, "ACCESS_PASSWORD": "pw",
                      "TRUSTED_HOSTS": ["localhost", "10.1.2.3"]})
    c = app.test_client()
    assert c.get("/login", headers={"Host": "10.1.2.3:5001"}).status_code == 200
    assert c.get("/login", headers={"Host": "evil.example"}).status_code == 400


def test_an_untrusted_host_is_refused_not_a_server_error(tmp_path):
    """Seen 11 Nov with the password on: a request naming another host got a
    500 from the password gate instead of Flask's own refusal."""
    import os
    from app import create_app
    app = create_app({"APP_DB": os.path.join(str(tmp_path), "app.db"),
                      "CLIENTS_ROOT": os.path.join(str(tmp_path), "clients"),
                      "TESTING": True, "ACCESS_PASSWORD": "pw",
                      "TRUSTED_HOSTS": ["localhost"]})
    c = app.test_client()
    assert c.get("/login", headers={"Host": "evil.example"}).status_code == 400
    assert c.get("/", headers={"Host": "localhost"}).status_code == 302   # to the login
