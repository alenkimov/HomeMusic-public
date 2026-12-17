"""Signing in and the account: logging in, registering, the user's own settings and search history."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, StringConstraints, model_validator

from app.models.accounts import RecentKind, UserRole
from app.schema import Schema


class SearchRecentIn(Schema):
    """A line of «Недавнее»: a query asked for (`kind` "query", `title` is the query), or a result that was opened."""

    kind: RecentKind = "query"
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]
    subtitle: Annotated[str, StringConstraints(strip_whitespace=True, max_length=512)] | None = None
    ref: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)] | None = None
    cover_url: Annotated[str, StringConstraints(max_length=1024)] | None = None
    link: Annotated[str, StringConstraints(max_length=512, pattern=r"^/")] | None = None

    @model_validator(mode="after")
    def _whole(self) -> SearchRecentIn:
        if self.kind == "query":
            if len(self.title) < 2:
                raise ValueError("a query is two characters at least")
            self.subtitle = self.ref = self.cover_url = self.link = None
        elif not self.ref:
            raise ValueError("what was opened is known by its ref")
        return self


class SearchRecentOut(Schema):
    key: str
    kind: RecentKind
    title: str
    subtitle: str | None = None
    ref: str | None = None
    cover_url: str | None = None
    link: str | None = None


class SearchHistoryOut(Schema):
    items: list[SearchRecentOut]


class LoginIn(Schema):
    username: str
    password: str


class MeOut(Schema):
    id: int
    username: str
    is_admin: bool
    role: UserRole = "user"
    permissions: list[str] = []
    avatar_url: str | None = None
    banner_url: str | None = None
    public_music_url: str = ""
    public_hub_url: str = ""  # for links that leave the Hub (an invite: where to open it)
    email: str | None = None  # the email the account registered with (sign-in by it, too)
    # the server has a Last.fm key: «Карта» of artists is there (it is Last.fm's word of who is near whom)
    artist_map: bool = False


class AuthOptionsOut(Schema):
    """What the sign-in screen offers: registration by invite code, by email (a code in a letter, no invite)."""

    invites: bool = True
    email_signup: bool = False
    # the public address of the Navidrome these accounts are for
    music_url: str = ""


class RegisterIn(Schema):
    code: str
    username: str
    password: str


class EmailCodeIn(Schema):
    email: str = Field(max_length=320)


class EmailCodeOut(Schema):
    resend_in: int  # seconds before another letter may be asked for


class EmailRegisterIn(Schema):
    email: str = Field(max_length=320)
    code: str = Field(max_length=16)
    username: str
    password: str
