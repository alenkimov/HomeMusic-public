"""Signing in and the account: logging in, registering, the user's own settings and search history."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from app.models.accounts import ApiTokenScope, RecentKind, UserRole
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
    """What the sign-in screen offers: registration by invite code, by email, and 1-tap Telegram login."""

    invites: bool = True
    email_signup: bool = False
    # the public address of the Navidrome these accounts are for
    music_url: str = ""
    telegram_login: bool = False
    telegram_bot_username: str | None = None


class SecurityStatusOut(Schema):
    email: str | None = None
    email_configured: bool = False
    telegram_configured: bool = False
    telegram_linked: bool = False
    telegram_name: str | None = None
    telegram_bot_username: str | None = None
    passkeys_count: int = 0
    sessions_count: int = 0


class EmailBindCodeIn(Schema):
    email: str = Field(max_length=320)
    current_password: str | None = Field(default=None, max_length=256)


class EmailBindVerifyIn(Schema):
    email: str = Field(max_length=320)
    code: str = Field(max_length=16)


class PasswordConfirmIn(Schema):
    current_password: str = Field(max_length=256)


class PasswordChangeIn(Schema):
    current_password: str = Field(max_length=256)
    new_password: str = Field(max_length=256)
    revoke_others: bool = True


class PasswordForgotIn(Schema):
    identifier: str = Field(max_length=320)
    channel: Literal["auto", "email", "telegram"] = "auto"


class PasswordForgotOut(Schema):
    sent_to: Literal["email", "telegram", "none"]
    masked_target: str | None = None
    available_channels: list[Literal["email", "telegram"]] = []
    resend_in: int = 60


class PasswordResetIn(Schema):
    identifier: str = Field(max_length=320)
    channel: Literal["email", "telegram"]
    code: str = Field(max_length=16)
    new_password: str = Field(max_length=256)


class TelegramLoginStartOut(Schema):
    poll_token: str
    start_url: str
    bot_username: str
    expires_in: int


class TelegramLoginPollIn(Schema):
    poll_token: Annotated[str, StringConstraints(strip_whitespace=True, min_length=16, max_length=128)]


class TelegramLoginPollOut(Schema):
    status: Literal["pending", "approved", "rejected", "expired"]
    user: MeOut | None = None


class RevokeSessionsOut(Schema):
    revoked: int
    sessions_count: int


def _default_ext_scopes() -> list[ApiTokenScope]:
    return ["ext:audio"]


class ApiTokenCreateIn(Schema):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)
    scopes: list[ApiTokenScope] = Field(default_factory=_default_ext_scopes, min_length=1, max_length=4)


class ApiTokenOut(Schema):
    id: int
    name: str
    token_prefix: str
    scopes: list[str]
    created_at: datetime
    last_used_at: datetime | None = None
    expires_at: datetime | None = None


class ApiTokenCreatedOut(ApiTokenOut):
    token: str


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


class WebAuthnRpOut(Schema):
    name: str
    id: str


class WebAuthnUserOut(Schema):
    id: str
    name: str
    displayName: str


class WebAuthnPubKeyParamOut(Schema):
    type: Literal["public-key"] = "public-key"
    alg: int


class WebAuthnDescriptorOut(Schema):
    id: str
    type: Literal["public-key"] = "public-key"
    transports: list[str] | None = None


class WebAuthnSelectionOut(Schema):
    authenticatorAttachment: str | None = None
    residentKey: str | None = None
    requireResidentKey: bool | None = None
    userVerification: str | None = None


class PasskeyCreationOptionsOut(Schema):
    rp: WebAuthnRpOut
    user: WebAuthnUserOut
    challenge: str
    pubKeyCredParams: list[WebAuthnPubKeyParamOut]
    timeout: int = 60000
    excludeCredentials: list[WebAuthnDescriptorOut] = []
    authenticatorSelection: WebAuthnSelectionOut | None = None
    attestation: str = "none"


class PasskeyRequestOptionsOut(Schema):
    challenge: str
    timeout: int = 60000
    rpId: str
    allowCredentials: list[WebAuthnDescriptorOut] = []
    userVerification: str = "preferred"


class PasskeyAttestationResponseIn(Schema):
    clientDataJSON: str
    attestationObject: str
    transports: list[str] = []
    publicKeyAlgorithm: int | None = None
    publicKey: str | None = None
    authenticatorData: str | None = None


class PasskeyRegisterVerifyIn(Schema):
    id: str
    rawId: str
    type: Literal["public-key"] = "public-key"
    authenticatorAttachment: str | None = None
    clientExtensionResults: dict[str, object] = {}
    response: PasskeyAttestationResponseIn
    name: str | None = Field(default=None, max_length=128)


class PasskeyAssertionResponseIn(Schema):
    clientDataJSON: str
    authenticatorData: str
    signature: str
    userHandle: str | None = None


class PasskeyLoginVerifyIn(Schema):
    id: str
    rawId: str
    type: Literal["public-key"] = "public-key"
    authenticatorAttachment: str | None = None
    clientExtensionResults: dict[str, object] = {}
    response: PasskeyAssertionResponseIn


class PasskeyOut(Schema):
    id: str
    name: str
    device_type: str = "multiDevice"
    backed_up: bool = False
    created_at: datetime
    last_used_at: datetime | None = None


class PasskeyListOut(Schema):
    rp_id: str
    user_id_b64: str
    credentials: list[PasskeyOut]


class PasskeyRenameIn(Schema):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


class IosHandoffOut(Schema):
    code: str
    redirect_url: str


class IosExchangeIn(Schema):
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=8, max_length=128)]


class CustomAppIconOut(Schema):
    id: str
    label: str
    tint: bool = False
    data_url: str


class AppearanceOut(Schema):
    accent: str = "green"
    custom_accents: list[str] = []
    icon: str = "plectrum"
    custom_icons: list[CustomAppIconOut] = []
    translate_lyrics: bool = True
    translate_lang: str = "ru"
    translate_mode: Literal["below", "replace"] = "below"
    translate_skip: list[str] = []
    beat_icon: bool = True
    player_card_style: Literal["solid", "liquid", "smoked"] = "solid"
    player_card_unified: bool = False
    for_you_style: Literal["cards", "sleeves"] = "cards"
    seek_preview_style: Literal["tape", "drum"] = "tape"
    dock_lyric: bool = False
    pill_wave: bool = False
    filter_bar_style: Literal["ribbon", "icon"] = "ribbon"
    queue_swipe_style: Literal["fly", "stack", "undo"] = "fly"
    list_rail_style: Literal["off", "labels", "tracks"] = "tracks"
    ui_prefs_synced: bool = False


class AppearanceUpdateIn(Schema):
    accent: str | None = None
    custom_accents: list[str] | None = None
    icon: str | None = None
    translate_lyrics: bool | None = None
    translate_lang: str | None = None
    translate_mode: Literal["below", "replace"] | None = None
    translate_skip: list[str] | None = None
    beat_icon: bool | None = None
    player_card_style: Literal["solid", "liquid", "smoked"] | None = None
    player_card_unified: bool | None = None
    for_you_style: Literal["cards", "sleeves"] | None = None
    seek_preview_style: Literal["tape", "drum"] | None = None
    dock_lyric: bool | None = None
    pill_wave: bool | None = None
    filter_bar_style: Literal["ribbon", "icon"] | None = None
    queue_swipe_style: Literal["fly", "stack", "undo"] | None = None
    list_rail_style: Literal["off", "labels", "tracks"] | None = None
