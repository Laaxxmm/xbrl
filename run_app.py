"""Dev entry point for the wizard: python run_app.py  (serves on :5001).

Local by default. To let a colleague on the same network use it, set in .env:
    XBRL_BIND_HOST=0.0.0.0
    XBRL_ACCESS_PASSWORD=<a shared password>
and restart. This machine's current LAN address and hostname are trusted
automatically (app.trusted_hosts), so a DHCP change does not break the link.
XBRL_TRUSTED_HOSTS can still add other names. It refuses to listen beyond this
machine without a password. Share the printed http://<lan-ip>:5001 link —
https:// on this port fails because the dev server speaks plain HTTP.
"""
import os

from app import create_app

_LOCAL = {"127.0.0.1", "localhost", "::1"}


def bind_host(env=None) -> str:
    """The address to listen on. Anything but this machine itself needs the
    shared-password gate: client filings must never be open to a network."""
    env = os.environ if env is None else env
    host = (env.get("XBRL_BIND_HOST") or "127.0.0.1").strip()
    if host not in _LOCAL and not (env.get("XBRL_ACCESS_PASSWORD") or "").strip():
        raise SystemExit("XBRL_BIND_HOST opens the tool to other machines: set "
                         "XBRL_ACCESS_PASSWORD in .env first.")
    return host


if __name__ == "__main__":
    app = create_app()                      # loads .env
    app.run(host=bind_host(), port=5001, debug=False)
