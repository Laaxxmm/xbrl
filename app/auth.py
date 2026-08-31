"""Flask-Login user model wrapping the users table."""

from flask_login import UserMixin


class User(UserMixin):
    """Proxy for a row in the users table.

    Attributes are set from the dict returned by db.get_user_by_id /
    db.get_user_by_username so we stay decoupled from any ORM.
    """

    def __init__(self, user_dict: dict):
        self.id = user_dict["id"]
        self.username = user_dict["username"]
        self.email = user_dict["email"]
        self.firm_name = user_dict["firm_name"]
        self.firm_id = user_dict["firm_id"]
        self._is_active = bool(user_dict["is_active"])

    @property
    def is_active(self):
        return self._is_active
