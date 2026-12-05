"""Small test helpers for authenticated server-rendered flows."""

import re

from helpdesk.auth.service import AccountService, Role
from helpdesk.security import CSRF_COOKIE_NAME


def csrf_header(client, path: str = "/") -> str:
    response = client.get(path)
    match = re.search(r'name="csrf_token" value="([^"]+)"', response.text)
    assert match is not None
    token = match.group(1)
    client.cookies.set(CSRF_COOKIE_NAME, token)
    client.headers["X-CSRF-Token"] = token
    return token


def login_as_admin(client, factory) -> None:
    AccountService(factory).create_account(
        "admin@example.com",
        "correct horse battery staple",
        role=Role.ADMIN,
        display_name="Administrator",
    )
    token = csrf_header(client, "/login")
    response = client.post(
        "/login",
        data={
            "email": "admin@example.com",
            "password": "correct horse battery staple",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    csrf_header(client, "/")
