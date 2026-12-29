"""«Отправить в Telegram»: pairing accounts and sending tracks through the shared bot. The bot is a fake in
place of aiogram's (`telegram.make_bot`): it answers as Telegram would and keeps what was sent."""

from __future__ import annotations

import uuid
from itertools import count
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramUnauthorizedError
from aiogram.methods import GetUserProfilePhotos
from aiogram.types import Update

from tests.support import app_client, filed_track

TOKEN = "123456789:made-up-key-of-no-bot"  # made up: the shape of a key, no bot behind it
BOT_ID = 123456789
UPDATES = count(1)


class FakeBot:
    """What the Hub uses of `aiogram.Bot`. `state` is shared by the bots of a test: updates, sent, error."""

    def __init__(self, token: str, state: dict):
        self.token, self.state = token, state
        self.session = SimpleNamespace(close=self._close)

    async def _close(self) -> None:
        self.state["closed"] = self.state.get("closed", 0) + 1

    def _check(self) -> None:
        if self.token != TOKEN:
            raise TelegramUnauthorizedError(method=None, message="Unauthorized")  # type: ignore[arg-type]

    async def get_me(self):
        self._check()
        return SimpleNamespace(id=BOT_ID, username="my_music_bot", first_name="Music")

    async def get_updates(self, **kw):
        self._check()
        self.state["allowed_updates"] = kw["allowed_updates"]
        return [item for item in self.state.get("updates", []) if item.update_id >= (kw.get("offset") or 0)]

    async def send_audio(self, **kw):
        self._check()
        if self.state.get("blocked"):
            raise TelegramForbiddenError(method=None, message="Forbidden: bot was blocked by the user")  # type: ignore[arg-type]
        self.state.setdefault("sent", []).append(kw)
        return SimpleNamespace(message_id=7)

    async def send_message(self, **kw):
        self.state.setdefault("messages", []).append(kw)

    async def send_photo(self, **kw):
        self.state.setdefault("photos", []).append(kw)

    async def send_media_group(self, **kw):
        self.state.setdefault("media_groups", []).append(kw)

    async def answer_callback_query(self, **kw):
        self.state.setdefault("callback_answers", []).append(kw)

    async def get_user_profile_photos(self, user_id, **kw):
        self._check()
        self.state.setdefault("profile_photo_calls", []).append(user_id)
        if err := self.state.get("profile_photo_error"):
            raise err
        return SimpleNamespace(photos=self.state.get("profile_photos", {}).get(user_id, []))

    async def get_chat(self, chat_id, **kw):
        if chat_id > 0:
            self.state.setdefault("profile_checks", []).append(chat_id)
            return SimpleNamespace(
                username=self.state.get("usernames", {}).get(chat_id),
                photo=self.state.get("profile_chat_photos", {}).get(chat_id),
            )
        return self.state.get("chats", {}).get(chat_id, SimpleNamespace(title=None, photo=None))

    async def get_chat_member(self, chat_id, user_id):
        who = self.state.get("members", {}).get((chat_id, user_id))
        if who is None:
            raise TelegramBadRequest(method=None, message="Member not found")  # type: ignore[arg-type]
        return who

    async def download(self, file_id, destination):
        destination.write(f"jpeg of {file_id}".encode())


def message(chat_id: int, kind: str = "private", *, text: str = "", sender: int | None = None, **chat):
    return SimpleNamespace(update_id=next(UPDATES), my_chat_member=None, callback_query=None, message=SimpleNamespace(
        chat=SimpleNamespace(id=chat_id, type=kind, **{"first_name": None, "last_name": None, "username": None, **chat}),
        from_user=SimpleNamespace(id=sender if sender is not None else chat_id, is_bot=False),
        text=text, migrate_to_chat_id=None))


def membership(status: str, **rights):
    return SimpleNamespace(status=status, **rights)


def member(chat_id: int, kind: str, status: str, *, title: str = "Друзья", **rights):
    chat = SimpleNamespace(id=chat_id, type=kind, title=title, first_name=None, last_name=None, username=None)
    return SimpleNamespace(update_id=next(UPDATES), message=None, callback_query=None, my_chat_member=SimpleNamespace(
        chat=chat, new_chat_member=membership(status, **rights)))


@pytest.fixture
async def env(hub_env, monkeypatch):
    from app import telegram, telegram_chats
    from app.config import get_settings
    from app.main import create_app

    state: dict = {}
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.delenv("PUBLIC_DOMAIN", raising=False)
    monkeypatch.delenv("PUBLIC_HUB_URL", raising=False)
    get_settings.cache_clear()
    monkeypatch.setattr(telegram, "_shared", None)
    monkeypatch.setattr(telegram_chats, "_offsets", {})
    monkeypatch.setattr(telegram_chats, "_group_access", {})
    monkeypatch.setattr(telegram, "make_bot", lambda token, wait_s=30: FakeBot(token, state))
    app = create_app()
    async with app.router.lifespan_context(app):
        with respx.mock(assert_all_called=False) as mock:
            mock.route(host="navidrome.test").mock(return_value=httpx.Response(200, json={"subsonic-response": {
                "status": "ok", "version": "1.16.1", "user": {"adminRole": True}}}))
            async with app_client(app) as client:
                yield {"client": client, "state": state, "music": hub_env, "app": app}


async def add_track(music, nd_song_id: str, size: int = 2000) -> None:
    from app.db import session_scope
    from app.matching.normalize import fingerprint

    path = music / "library" / "Кино" / "Группа крови.mp3"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0" * size)
    async with session_scope() as s:
        s.add(filed_track(uid=str(uuid.uuid4()), path="Кино/Группа крови.mp3", nd_song_id=nd_song_id, artist="Кино",
                    title="Группа крови", duration_s=245, fingerprint=fingerprint("Кино", "Группа крови")))


async def code_for(c: httpx.AsyncClient) -> str:
    r = await c.post("/api/telegram/link")
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store" and TOKEN not in r.text
    url = urlsplit(r.json()["start_url"])
    assert url.hostname == "t.me" and url.path == "/my_music_bot"
    return parse_qs(url.query)["start"][0]


async def pair(c: httpx.AsyncClient, state: dict, chat_id: int, **name) -> None:
    code = await code_for(c)
    state.setdefault("usernames", {})[chat_id] = name.get("username")
    state.setdefault("updates", []).append(message(chat_id, text=f"/start {code}", **name))
    assert (await c.post("/api/telegram/check")).json()["ready"]


async def test_link_send_and_disconnect(env):
    c, state = env["client"], env["state"]
    await add_track(env["music"], "nd1")
    assert (await c.get("/api/telegram")).json() == {
        "configured": True, "ready": False, "bot_username": "my_music_bot", "chat_name": None, "with_lyrics": False, "max_tracks": 100}
    assert (await c.post("/api/telegram/send", json={"nd_song_id": "nd1"})).status_code == 409

    state["updates"] = [message(7, text="/start")]
    assert not (await c.post("/api/telegram/check")).json()["ready"]
    await pair(c, state, 42, first_name="Алён", username="alen")
    assert (await c.get("/api/telegram")).json()["chat_name"] == "Алён @alen"

    r = await c.post("/api/telegram/send", json={"nd_song_id": "nd1"})
    assert r.status_code == 200, r.text
    assert r.json() == {
        "ok": True, "queued": False, "title": "Группа крови", "version_label": None, "light": False, "lyrics": False,
    }
    [sent] = state["sent"]
    assert (sent["chat_id"], sent["title"], sent["performer"], sent["duration"]) == (42, "Группа крови", "Кино", 245)
    assert sent["audio"].filename == "Кино - Группа крови.mp3" and sent["thumbnail"] is None
    assert sent["caption"] == "От @alen" and state["closed"] >= 4

    # with the text: a short one is the audio's caption, collapsed; «by default» is the user's setting
    from sqlalchemy import select

    from app.db import session_scope
    from app.models.library import Track
    from app.models.lyrics import Lyrics

    async with session_scope() as s:
        track = (await s.execute(select(Track))).scalar_one()
        s.add(Lyrics(track_id=track.id, kind="synced", source="lrclib", lines_json=[{"t": 0, "text": "Тёплое место"}, {"t": 9, "text": "<но>"}]))
    checks = len(state["profile_checks"])
    r = await c.post("/api/telegram/send", json={"nd_song_id": "nd1", "with_lyrics": True, "anonymous": True})
    assert r.json()["lyrics"] is True
    assert state["sent"][-1]["caption"] == "<blockquote expandable>Тёплое место\n&lt;но&gt;</blockquote>"
    assert len(state["profile_checks"]) == checks
    assert state["sent"][-1]["parse_mode"] == "HTML"
    [[enqueue, heart]] = state["sent"][-1]["reply_markup"].inline_keyboard
    assert enqueue.text == "В очередь" and enqueue.callback_data
    assert heart.text == "❤️" and heart.callback_data
    state["usernames"][42] = "alen_new"
    r = await c.post("/api/telegram/send", json={"nd_song_id": "nd1", "with_lyrics": True})
    assert r.status_code == 200, r.text
    assert state["sent"][-1]["caption"] == "От @alen_new\n\n<blockquote expandable>Тёплое место\n&lt;но&gt;</blockquote>"
    # inline buttons stay within Telegram's 64-byte callback_data limit
    assert (await c.post("/api/telegram/send", json={"nd_song_id": "nd1"})).status_code == 200
    [[enqueue, heart]] = state["sent"][-1]["reply_markup"].inline_keyboard
    assert enqueue.text == "В очередь" and 1 <= len(enqueue.callback_data.encode("utf-8")) <= 64
    assert heart.text == "❤️" and 1 <= len(heart.callback_data.encode("utf-8")) <= 64
    assert (await c.put("/api/telegram/prefs", json={"with_lyrics": True})).json()["with_lyrics"] is True
    assert (await c.post("/api/telegram/send", json={"nd_song_id": "nd1"})).json()["lyrics"] is True
    assert (await c.post("/api/telegram/send", json={"nd_song_id": "nd1", "with_lyrics": False})).json()["lyrics"] is False

    assert (await c.post("/api/telegram/send", json={"ref": "dz:404"})).status_code == 404  # not in the library
    # a known catalog track without a local file yet queues a priority download + deferred Telegram delivery
    from app.matching.normalize import fingerprint

    async with session_scope() as s:
        unfiled_local = Track(ref=None, artist="Кино", title="Черновик", fingerprint=fingerprint("Кино", "Черновик"))
        s.add(unfiled_local)
        s.add(Track(ref="dz:405", artist="Кино", title="Звезда", fingerprint=fingerprint("Кино", "Звезда")))
        await s.flush()
        unfiled_id = unfiled_local.id
    r_local = await c.post("/api/telegram/send", json={"ref": f"lib:{unfiled_id}"})
    assert r_local.status_code == 404 and "не скачан" in r_local.json()["detail"]

    r = await c.post("/api/telegram/send", json={"ref": "dz:405"})
    assert r.status_code == 200 and r.json()["queued"] is True and r.json()["title"] == "Звезда"

    state["blocked"] = True
    r = await c.post("/api/telegram/send", json={"nd_song_id": "nd1"})
    assert r.status_code == 502 and "Start" in r.json()["detail"]

    assert (await c.delete("/api/telegram")).json()["ready"] is False
    assert (await c.get("/api/telegram")).json()["configured"] is True
    assert (await c.get("/api/telegram/chats")).json() == []


async def test_a_shared_audio_buttons_update_the_clickers_own_account(env):
    c, state = env["client"], env["state"]
    await add_track(env["music"], "nd1")
    await pair(c, state, 42)
    state["updates"].append(member(-100, "supergroup", "administrator"))
    state["members"] = {(-100, BOT_ID): membership("administrator"), (-100, 42): membership("member"),
                        (-100, 9): membership("member")}
    chats = await c.post("/api/telegram/chats/refresh")
    assert chats.status_code == 200, chats.text
    group = next(row["id"] for row in chats.json() if row["kind"] == "supergroup")
    sent = await c.post("/api/telegram/send", json={"nd_song_id": "nd1", "chat": group, "anonymous": True})
    assert sent.status_code == 200, sent.text
    [[enqueue, heart]] = state["sent"][-1]["reply_markup"].inline_keyboard

    async def press(sender: int, data: str) -> str:
        update_id = next(UPDATES)
        state["updates"].append(Update.model_validate({
            "update_id": update_id,
            "callback_query": {"id": str(update_id), "chat_instance": "group",
                               "from": {"id": sender, "is_bot": False, "first_name": "Listener"},
                               "message": {"message_id": 7, "date": 0, "chat": {"id": -100, "type": "supergroup"}},
                               "data": data},
        }))
        assert (await c.post("/api/telegram/check")).status_code == 200
        answer = state["callback_answers"][-1]
        assert answer["callback_query_id"] == str(update_id)
        return answer["text"]

    async with app_client(env["app"], login=("other", "password")) as other:
        await pair(other, state, 9)
        messages_before = len(state["messages"])
        assert "Подключите Telegram" in await press(999, enqueue.callback_data)
        assert await press(9, enqueue.callback_data) == "Добавлено в очередь"
        assert (await c.get("/api/playback/queue")).json() == []
        [entry] = (await other.get("/api/playback/queue")).json()
        assert entry["track"]["nd_song_id"] == "nd1"
        assert entry["track"]["ref"] == f"lib:{entry['track']['library_track_id']}"
        tampered = heart.callback_data[:-1] + ("0" if heart.callback_data[-1] != "0" else "1")
        assert "Подключите Telegram" in await press(999, heart.callback_data)
        assert await press(9, tampered) == "Этот трек недоступен"
        assert await press(9, heart.callback_data) == "Добавлено в Любимое"
        assert (await c.get("/api/nd/liked")).json()["songs"] == []
        assert [t["nd_song_id"] for t in (await other.get("/api/nd/liked")).json()["songs"]] == ["nd1"]

        assert await press(9, heart.callback_data) == "Уже в Любимом"
        assert await press(42, heart.callback_data) == "Добавлено в Любимое"
        assert [t["nd_song_id"] for t in (await c.get("/api/nd/liked")).json()["songs"]] == ["nd1"]
        assert "callback_query" in state["allowed_updates"]
        assert len(state["messages"]) == messages_before


async def test_shared_bot_can_be_disabled(env, monkeypatch):
    from app.config import get_settings

    c = env["client"]
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    get_settings.cache_clear()
    assert (await c.get("/api/telegram")).json()["configured"] is False
    assert (await c.post("/api/telegram/link")).status_code == 409


async def test_link_is_private_expiring_and_single_use(env):
    from datetime import timedelta

    from sqlalchemy import update

    from app.db import session_scope
    from app.models.base import utcnow
    from app.models.integrations import TelegramAccount

    c, state = env["client"], env["state"]
    code = await code_for(c)
    state["updates"] = [message(-100, "group", sender=42, text=f"/start {code}")]
    assert not (await c.post("/api/telegram/check")).json()["ready"]
    async with session_scope() as s:
        await s.execute(update(TelegramAccount).values(link_expires_at=utcnow() - timedelta(seconds=1)))
    state["updates"].append(message(42, text=f"/start {code}"))
    assert not (await c.post("/api/telegram/check")).json()["ready"]
    code = await code_for(c)
    state["updates"].append(message(42, text=f"/start {code}"))
    assert (await c.post("/api/telegram/check")).json()["ready"]
    assert (await c.post("/api/telegram/link")).json()["start_url"] is None
    await c.delete("/api/telegram")
    state["updates"].append(message(42, text=f"/start {code}"))
    assert not (await c.post("/api/telegram/check")).json()["ready"]


async def test_listing_sending_and_photos_require_current_membership(env):
    c, state = env["client"], env["state"]
    await add_track(env["music"], "nd1")
    assert (await c.get("/api/telegram/chats")).json() == []
    await pair(c, state, 42, first_name="Алён", username="alen")
    state["chats"] = {-100: SimpleNamespace(id=-100, title="Друзья и музыка", first_name=None, last_name=None, username=None,
                                            photo=SimpleNamespace(small_file_id="f1", small_file_unique_id="u1"))}
    state["updates"].extend([member(-100, "supergroup", "administrator"), member(-200, "group", "member"),
                             member(-400, "channel", "administrator", title="Канал", can_post_messages=True)])
    state["members"] = {
        (-100, BOT_ID): membership("administrator"), (-100, 42): membership("member"),
        (-400, BOT_ID): membership("administrator", can_post_messages=True), (-400, 42): membership("member"),
    }
    got = (await c.post("/api/telegram/chats/refresh")).json()
    assert [(x["kind"], x["title"], x["photo"]) for x in got] == [
        ("private", "Алён @alen", None), ("supergroup", "Друзья и музыка", "u1")]
    group, photo = got[1]["id"], f"/api/telegram/chats/{got[1]['id']}/photo"
    data = {"nd_song_id": "nd1", "chat": group}
    r = await c.get(photo)
    assert r.content == b"jpeg of f1" and r.headers["content-type"] == "image/jpeg"
    assert (await c.post("/api/telegram/send", json=data)).status_code == 200
    assert (state["sent"][-1]["chat_id"], state["sent"][-1]["caption"]) == (-100, "От @alen")
    assert (await c.post("/api/telegram/send", json={**data, "anonymous": True})).status_code == 200
    assert (state["sent"][-1]["chat_id"], state["sent"][-1]["caption"]) == (-100, None)
    async with app_client(env["app"], login=("other", "password")) as other:
        await pair(other, state, 9)
        assert [x["kind"] for x in (await other.get("/api/telegram/chats")).json()] == ["private"]
        assert (await other.get(photo)).status_code == 404
        assert (await other.post("/api/telegram/send", json=data)).status_code == 404
        state["members"][-100, 9] = membership("member")
        assert (await other.post("/api/telegram/send", json=data)).status_code == 200
        assert (state["sent"][-1]["chat_id"], state["sent"][-1]["caption"]) == (-100, None)

    # A cached tile and its picture URL stop working as soon as the user leaves.
    state["members"][-100, 42] = membership("left")
    assert (await c.post("/api/telegram/send", json=data)).status_code == 404
    assert (await c.get(photo)).status_code == 404
    state["members"][-100, 42] = membership("member")
    state["members"][-100, BOT_ID] = membership("member")
    assert (await c.post("/api/telegram/send", json=data)).status_code == 404
    state["members"][-400, 42] = membership("administrator", can_post_messages=True)
    assert [x["title"] for x in (await c.get("/api/telegram/chats")).json()] == ["Алён @alen", "Канал"]


async def test_send_audio_formats_sender_service_links_and_single_message_budget(monkeypatch, tmp_path):
    from app import telegram

    state: dict = {"usernames": {42: "alen"}}
    monkeypatch.setattr(telegram, "make_bot", lambda token, wait_s=30: FakeBot(token, state))
    audio = tmp_path / "song.mp3"
    audio.write_bytes(b"\0" * 100)
    links = [
        ("HomeMusic", "https://music.example.test/open?sp=abc"),
        ("Spotify", "https://open.spotify.com/track/abc"),
        ("Яндекс Музыка", "https://music.yandex.ru/track/123"),
    ]

    # Exact-budget lyrics stay in the single audio message right after sender + service links.
    header_plain = "От @alen\nHomeMusic · Spotify · Яндекс Музыка"
    exact_room = telegram.CAPTION_MAX - len(header_plain) - 2
    fitting = "a" * exact_room
    await telegram.send_audio(
        TOKEN, "-100", audio, filename="song.mp3", title="Song", performer="Artist",
        favorite_data="f", queue_data="q", lyrics=fitting, service_links=links, sender_id=42,
    )
    assert state.get("messages", []) == []
    assert state["sent"][-1]["caption"] == (
        'От @alen\n'
        '<a href="https://music.example.test/open?sp=abc">HomeMusic</a> · '
        '<a href="https://open.spotify.com/track/abc">Spotify</a> · '
        '<a href="https://music.yandex.ru/track/123">Яндекс Музыка</a>\n\n'
        f'<blockquote expandable>{fitting}</blockquote>'
    )

    # One char over the 1024 visible budget -> header stays in audio caption, full lyrics go in a reply.
    too_long = "b" * (exact_room + 1)
    await telegram.send_audio(
        TOKEN, "-100", audio, filename="song.mp3", title="Song", performer="Artist",
        favorite_data="f", queue_data="q", lyrics=too_long, service_links=links, sender_id=42,
    )
    assert state["sent"][-1]["caption"] == (
        'От @alen\n'
        '<a href="https://music.example.test/open?sp=abc">HomeMusic</a> · '
        '<a href="https://open.spotify.com/track/abc">Spotify</a> · '
        '<a href="https://music.yandex.ru/track/123">Яндекс Музыка</a>'
    )
    assert len(state["messages"]) == 1
    assert state["messages"][0]["text"] == f"<blockquote expandable>{too_long}</blockquote>"
    assert state["messages"][0]["reply_to_message_id"] == 7

    # When open_url is passed, HomeMusic moves to the second inline button row and is omitted from caption links.
    await telegram.send_audio(
        TOKEN, "-100", audio, filename="song.mp3", title="Song", performer="Artist",
        favorite_data="f", queue_data="q", service_links=links,
        open_url="https://music.example.test/open?sp=abc", sender_id=42,
    )
    last = state["sent"][-1]
    assert last["caption"] == (
        'От @alen\n'
        '<a href="https://open.spotify.com/track/abc">Spotify</a> · '
        '<a href="https://music.yandex.ru/track/123">Яндекс Музыка</a>'
    )
    rows = last["reply_markup"].inline_keyboard
    assert [[btn.text for btn in row] for row in rows] == [["В очередь", "❤️"], ["Открыть в HomeMusic"]]
    assert rows[1][0].url == "https://music.example.test/open?sp=abc"


async def test_deliver_single_track_puts_homemusic_link_in_open_button(monkeypatch, tmp_path):
    from app import links, telegram, telegram_chats, telegram_deferred, telegram_share
    from app.library import tagger
    from app.models.library import Track

    lib_dir = tmp_path / "library"
    rel = "Artist/Track.mp3"
    src = lib_dir / rel
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_bytes(b"\0" * 64)

    state: dict = {}
    monkeypatch.setattr(telegram, "make_bot", lambda token, wait_s=30: FakeBot(token, state))
    monkeypatch.setattr(telegram_deferred, "get_settings", lambda: SimpleNamespace(library_dir=lib_dir))

    async def fake_prepare_audio(path, track_id):
        return path, False

    async def fake_of_track(s, track):
        return {
            "homemusic": "https://music.example.test/open?sp=abc",
            "links": [
                {"service": "spotify", "title": "Spotify", "url": "https://open.spotify.com/track/abc"},
                {"service": "yandex", "title": "Яндекс Музыка", "url": "https://music.yandex.ru/track/123"},
            ],
        }

    async def fake_label_of(s, track_id):
        return None

    from sqlalchemy.ext.asyncio import AsyncSession

    class DummySession(AsyncSession):
        async def commit(self) -> None:
            return None

    monkeypatch.setattr(telegram_share, "prepare_audio", fake_prepare_audio)
    monkeypatch.setattr(tagger, "read_cover", lambda _src: None)
    monkeypatch.setattr(links, "of_track", fake_of_track)
    monkeypatch.setattr(telegram_deferred, "label_of", fake_label_of)
    monkeypatch.setattr(telegram_chats, "track_button_data", lambda _tr, action: f"tr_{action}:1:sig")

    track = Track(id=1, artist="Artist", title="Track", duration_s=180, fingerprint="artist|track")
    await telegram_deferred.deliver_single_track(
        DummySession(),
        bot_token=TOKEN,
        track=track,
        rel_path=rel,
        target_chat_id="-100",
        sender_id="42",
        anonymous=True,
        want_lyrics=False,
    )

    sent = state["sent"][-1]
    assert sent["caption"] == (
        '<a href="https://open.spotify.com/track/abc">Spotify</a> · '
        '<a href="https://music.yandex.ru/track/123">Яндекс Музыка</a>'
    )
    rows = sent["reply_markup"].inline_keyboard
    assert [[btn.text for btn in row] for row in rows] == [["В очередь", "❤️"], ["Открыть в HomeMusic"]]
    assert rows[1][0].url == "https://music.example.test/open?sp=abc"


def test_open_url_uses_public_domain_directly(monkeypatch):
    from app import links
    from app.config import get_settings

    monkeypatch.setenv("PUBLIC_DOMAIN", "music.pleasedonthackme.ru")
    monkeypatch.delenv("PUBLIC_HUB_URL", raising=False)
    get_settings.cache_clear()
    try:
        url = links.open_url(spotify="abc123", artist="Кино", title="Группа крови")
        assert url is not None
        assert url.startswith("https://music.pleasedonthackme.ru/open?")
        assert "sp=abc123" in url
    finally:
        monkeypatch.delenv("PUBLIC_DOMAIN", raising=False)
        get_settings.cache_clear()


def test_public_origin_rejects_local_and_non_http_hub_urls(monkeypatch):
    from app import links
    from app.config import get_settings

    monkeypatch.delenv("PUBLIC_DOMAIN", raising=False)
    try:
        for bad in ("http://127.0.0.1:8080", "http://localhost:5173", "http://[::1]:8080", "ftp://music.example.test", ""):
            monkeypatch.setenv("PUBLIC_HUB_URL", bad)
            get_settings.cache_clear()
            assert links.public_origin() is None, bad

        monkeypatch.setenv("PUBLIC_HUB_URL", "https://music.example.test/")
        get_settings.cache_clear()
        assert links.public_origin() == "https://music.example.test"
    finally:
        monkeypatch.delenv("PUBLIC_HUB_URL", raising=False)
        get_settings.cache_clear()


async def test_prepare_audio_never_sends_opus_or_ogg_to_telegram(monkeypatch, tmp_path):
    from app import light, telegram
    from app.api.telegram import _prepare_audio

    calls: list[str] = []

    async def fake_convert(src, ident, enc):
        calls.append(enc.name)
        out = tmp_path / f"{src.stem}.{enc.name}{enc.suffix}"
        out.write_bytes(b"\0" * 512)
        return out

    async def fake_codec(src, ident):
        return "opus" if "opus_inside" in src.name else "aac"

    monkeypatch.setattr(light, "convert", fake_convert)
    monkeypatch.setattr(light, "codec", fake_codec)
    monkeypatch.setattr(telegram, "MAX_FILE_BYTES", 1024)

    # 1. Normal MP3 under limit -> sent directly without transcoding
    mp3 = tmp_path / "song.mp3"
    mp3.write_bytes(b"\0" * 200)
    path, is_light = await _prepare_audio(mp3, 1)
    assert path == mp3 and is_light is False and calls == []

    # 2. Normal AAC M4A under limit -> sent directly without transcoding
    m4a = tmp_path / "song.m4a"
    m4a.write_bytes(b"\0" * 200)
    path, is_light = await _prepare_audio(m4a, 2)
    assert path == m4a and is_light is False and calls == []

    # 3. Ogg Opus (.opus / .ogg) -> converted to AAC M4A (PLAYABLE), never sent as .opus/.ogg
    opus = tmp_path / "yt.opus"
    opus.write_bytes(b"\0" * 200)
    path, is_light = await _prepare_audio(opus, 3)
    assert path.suffix == ".m4a" and is_light is False and calls == ["playable"]

    # 4. Opus codec inside .m4a -> re-encoded to AAC M4A
    calls.clear()
    opus_m4a = tmp_path / "opus_inside.m4a"
    opus_m4a.write_bytes(b"\0" * 200)
    path, is_light = await _prepare_audio(opus_m4a, 4)
    assert path.suffix == ".m4a" and is_light is False and calls == ["playable"]

    # 5. Oversize FLAC (> limit) -> converted to AAC M4A (NOT light.OPUS!), flagged is_light=True
    calls.clear()
    big_flac = tmp_path / "huge.flac"
    big_flac.write_bytes(b"\0" * 2048)
    path, is_light = await _prepare_audio(big_flac, 5)
    assert path.suffix == ".m4a" and is_light is True and calls == ["aac"]


async def test_send_album_endpoint_and_per_user_quota(env):
    from sqlalchemy import select

    from app.db import session_scope
    from app.matching.normalize import fingerprint
    from app.models.accounts import User
    from app.models.library import Album

    c, state, music = env["client"], env["state"], env["music"]
    await pair(c, state, 42, first_name="Алён", username="alen")

    album_dir = music / "library" / "Кино" / "Группа крови"
    album_dir.mkdir(parents=True, exist_ok=True)
    track_ids: list[int] = []
    async with session_scope() as s:
        alb = Album(uid=str(uuid.uuid4()), title="Группа крови", album_artist="Кино", year=1988)
        s.add(alb)
        await s.flush()
        album_id = alb.id
        for idx in range(1, 7):
            rel = f"Кино/Группа крови/{idx:02d}.mp3"
            (music / "library" / rel).write_bytes(b"\0" * 1024)
            tr = filed_track(
                uid=str(uuid.uuid4()),
                path=rel,
                nd_song_id=f"nd-alb-{idx}",
                artist="Кино",
                title=f"Песня {idx}",
                album="Группа крови",
                album_id=alb.id,
                track_no=idx,
                duration_s=200,
                fingerprint=fingerprint("Кино", f"Песня {idx}"),
            )
            s.add(tr)
            await s.flush()
            track_ids.append(tr.id)

        adm = (await s.execute(select(User))).scalar_one()
        adm.quota_tg_share_tracks = 5

    assert (await c.get("/api/telegram")).json()["max_tracks"] == 5

    # Exceeding per-user quota (6 > 5) returns 400
    too_many = await c.post("/api/telegram/send-album", json={"album_ref": f"lib:{album_id}", "track_ids": track_ids})
    assert too_many.status_code == 400 and "5" in too_many.json()["detail"]

    # Raising quota to 15 via DB/admin allows all 6 tracks
    async with session_scope() as s:
        adm = (await s.execute(select(User))).scalar_one()
        adm.quota_tg_share_tracks = 15

    assert (await c.get("/api/telegram")).json()["max_tracks"] == 15
    ok = await c.post("/api/telegram/send-album", json={"album_ref": f"lib:{album_id}", "track_ids": track_ids})
    assert ok.status_code == 200, ok.text
    assert ok.json() == {"ok": True, "name": "Кино — Группа крови", "tracks_sent": 6, "light": False}
    assert len(state["media_groups"]) == 1 and len(state["media_groups"][0]["media"]) == 6


async def test_deferred_telegram_send_delivers_once_downloaded(env):
    from sqlalchemy import select

    from app.db import session_scope
    from app.jobs.queue import RetryLater
    from app.matching.normalize import fingerprint
    from app.models.downloads import DownloadItem
    from app.models.library import Track, TrackFile
    from app.models.system import Job
    from app.telegram_deferred import handle_deferred_telegram_send

    c, state, music = env["client"], env["state"], env["music"]
    await pair(c, state, 42, first_name="Алён", username="alen")

    async with session_scope() as s:
        tr = Track(ref="ym:777", artist="Кино", title="Пачка сигарет", duration_s=268,
                   fingerprint=fingerprint("Кино", "Пачка сигарет"))
        s.add(tr)
        await s.flush()
        tid = tr.id

    r = await c.post("/api/telegram/send", json={"ref": "ym:777"})
    assert r.status_code == 200, r.text
    assert r.json() == {
        "ok": True, "queued": True, "title": "Пачка сигарет", "version_label": None, "light": False, "lyrics": False,
    }
    assert state.get("sent", []) == []

    async with session_scope() as s:
        job = (await s.scalars(select(Job).where(Job.kind == "telegram_deferred_send"))).one()
        expand_job = (await s.scalars(select(Job).where(Job.kind == "expand_batch"))).one()
        assert expand_job.status == "queued"

    # 1. While expand_batch is still queued (before DownloadItem rows exist), handler waits via RetryLater.
    with pytest.raises(RetryLater):
        await handle_deferred_telegram_send(job)

    # 2. Simulate expand_batch finishing and creating a queued DownloadItem.
    async with session_scope() as s:
        exp_row = await s.get(Job, expand_job.id)
        assert exp_row is not None
        exp_row.status = "done"
        dl_item = DownloadItem(
            batch_id=job.payload_json["batch_id"],
            user_id=job.payload_json["user_id"],
            query_json={"query": {"artist": "Кино", "title": "Пачка сигарет"}, "requested": True},
            status="downloading",
        )
        s.add(dl_item)
        await s.flush()
        dl_item_id = dl_item.id

    with pytest.raises(RetryLater):
        await handle_deferred_telegram_send(job)

    # 3. Simulate download completion writing main TrackFile and linking DownloadItem.track_id.
    rel = "Кино/Пачка сигарет.mp3"
    full = music / "library" / rel
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_bytes(b"\0" * 1500)
    async with session_scope() as s:
        s.add(TrackFile(uid=str(uuid.uuid4()), track_id=tid, path=rel, nd_song_id="nd-777", main=True))
        item_row = await s.get(DownloadItem, dl_item_id)
        assert item_row is not None
        item_row.status = "done"
        item_row.track_id = tid

    await handle_deferred_telegram_send(job)
    assert len(state["sent"]) == 1
    sent = state["sent"][0]
    assert (sent["chat_id"], sent["title"], sent["performer"]) == (42, "Пачка сигарет", "Кино")
    assert sent["caption"] == "От @alen"


async def test_private_chat_avatar_fetched_cached_refreshed_and_served(env):
    from datetime import timedelta

    from app import telegram, telegram_chats
    from app.db import session_scope
    from app.models.base import utcnow
    from app.models.integrations import TelegramAccount

    c, state = env["client"], env["state"]
    # Unlinked account -> 404 on /chats/0/photo
    assert (await c.get("/api/telegram/chats/0/photo")).status_code == 404

    await pair(c, state, 42, first_name="Алён", username="alen")
    state["profile_photos"] = {
        42: [[
            SimpleNamespace(file_id="small_id", file_unique_id="uniq_small"),
            SimpleNamespace(file_id="mid_id", file_unique_id="uniq_mid"),
            SimpleNamespace(file_id="big_id", file_unique_id="uniq_big"),
        ]],
    }

    # First GET /chats fetches, picks sizes[1], caches in DB, and returns photo key on id=0
    chats = await c.get("/api/telegram/chats")
    assert chats.status_code == 200, chats.text
    assert chats.json() == [{"id": 0, "kind": "private", "title": "Алён @alen", "photo": "uniq_mid"}]
    assert len(state["profile_photo_calls"]) == 1

    photo_res = await c.get("/api/telegram/chats/0/photo")
    assert photo_res.status_code == 200
    assert photo_res.content == b"jpeg of mid_id"
    assert photo_res.headers["content-type"] == "image/jpeg"
    assert photo_res.headers["cache-control"] == "private, max-age=86400"

    # Cached within 24h TTL: no new Telegram network call on GET /chats
    chats_cached = await c.get("/api/telegram/chats")
    assert chats_cached.status_code == 200
    assert chats_cached.json()[0]["photo"] == "uniq_mid"
    assert len(state["profile_photo_calls"]) == 1

    # Transient Telegram error on refresh keeps previous cached photo intact
    state["profile_photo_error"] = TelegramBadRequest(
        method=GetUserProfilePhotos(user_id=42),
        message="Temporary error",
    )
    refreshed_err = await c.post("/api/telegram/chats/refresh")
    assert refreshed_err.status_code == 200
    assert refreshed_err.json()[0]["photo"] == "uniq_mid"
    assert (await c.get("/api/telegram/chats/0/photo")).content == b"jpeg of mid_id"
    state.pop("profile_photo_error", None)

    # Empty profile_photos falls back to get_chat(user_id).photo
    state["profile_photos"] = {42: []}
    state["profile_chat_photos"] = {42: SimpleNamespace(small_file_id="chat_sm", small_file_unique_id="uniq_chat")}
    refreshed_fallback = await c.post("/api/telegram/chats/refresh")
    assert refreshed_fallback.status_code == 200
    assert refreshed_fallback.json()[0]["photo"] == "uniq_chat"
    assert (await c.get("/api/telegram/chats/0/photo")).content == b"jpeg of chat_sm"

    # Expire TTL and remove both photos -> clears cached photo
    state["profile_chat_photos"] = {}
    async with session_scope() as s:
        acc = await s.get(TelegramAccount, 1)
        assert acc is not None
        acc.photo_checked_at = utcnow() - timedelta(hours=25)
    chats_cleared = await c.get("/api/telegram/chats")
    assert chats_cleared.json()[0]["photo"] is None
    assert (await c.get("/api/telegram/chats/0/photo")).status_code == 404

    # link_url clears photo columns when re-linking (e.g. bot_id mismatch)
    async with session_scope() as s:
        acc = await s.get(TelegramAccount, 1)
        assert acc is not None
        acc.photo = b"old"
        acc.photo_key = "old_key"
        acc.photo_checked_at = utcnow()
        acc.bot_id = "other_bot"
    async with session_scope() as s:
        shared = await telegram.shared_bot()
        assert shared is not None
        url = await telegram_chats.link_url(s, 1, shared)
        assert url is not None
    async with session_scope() as s:
        acc = await s.get(TelegramAccount, 1)
        assert acc is not None
        assert acc.photo is None and acc.photo_key is None and acc.photo_checked_at is None


async def test_chat_photos_serve_from_cache_without_telegram_network(env, monkeypatch):
    from app import telegram, telegram_chats

    c, state = env["client"], env["state"]
    await pair(c, state, 42, first_name="Алён", username="alen")
    state["profile_photos"] = {
        42: [[SimpleNamespace(file_id="mid_id", file_unique_id="uniq_mid")]],
    }
    state["chats"] = {
        -100: SimpleNamespace(
            id=-100,
            title="Друзья",
            first_name=None,
            last_name=None,
            username=None,
            photo=SimpleNamespace(small_file_id="f1", small_file_unique_id="u1"),
        ),
    }
    state["updates"].append(member(-100, "supergroup", "administrator"))
    state["members"] = {(-100, BOT_ID): membership("administrator"), (-100, 42): membership("member")}

    got = (await c.post("/api/telegram/chats/refresh")).json()
    group_id = next(row["id"] for row in got if row["kind"] == "supergroup")

    # Simulate cold _shared cache and unreachable Telegram Bot API: cached photos still serve immediately.
    with monkeypatch.context() as m:
        m.setattr(telegram, "_shared", None)

        def fail_bot(*_args, **_kwargs):
            raise AssertionError("Telegram network should not be called for cached chat_photo")

        m.setattr(telegram, "make_bot", fail_bot)

        r_priv = await c.get("/api/telegram/chats/0/photo")
        assert r_priv.status_code == 200
        assert r_priv.content == b"jpeg of mid_id"

        r_grp = await c.get(f"/api/telegram/chats/{group_id}/photo")
        assert r_grp.status_code == 200
        assert r_grp.content == b"jpeg of f1"

    # Unlink clears access cache and removes account.
    assert (await c.delete("/api/telegram")).status_code == 200
    assert not telegram_chats.has_cached_access(str(BOT_ID), group_id, "42")
    assert (await c.get("/api/telegram/chats/0/photo")).status_code == 404
