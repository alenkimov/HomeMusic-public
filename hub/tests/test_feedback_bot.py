"""Tests for standalone Telegram feedback collector & Helium triage bridge."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import BinaryIO

import aiogram.exceptions as tg_exc
import pytest
from aiogram.methods import SendMessage
from aiogram.types import (
    BotFullInfo,
    Chat,
    ChatMemberMember,
    ChatMemberUpdated,
    Document,
    Message,
    PhotoSize,
    ReactionTypeEmoji,
    ReactionTypeUnion,
    Update,
    User,
    Video,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location("feedback_bot", REPO_ROOT / "scripts" / "feedback_bot.py")
assert _SPEC is not None and _SPEC.loader is not None
fb: ModuleType = importlib.util.module_from_spec(_SPEC)
sys.modules["feedback_bot"] = fb
_SPEC.loader.exec_module(fb)


class FakeBot:
    def __init__(self, username: str = "hm_feedback_bot") -> None:
        self.username = username
        self.next_msg_id = 5000
        self.sent: list[tuple[int, int | None, str, str | None]] = []
        self.reactions: list[tuple[int, int, str]] = []
        self.downloads: list[tuple[str, Path]] = []
        self.too_big_ids: set[str] = set()
        self.files: dict[str, bytes] = {}

    async def get_me(self) -> BotFullInfo:
        return BotFullInfo.model_construct(id=999, is_bot=True, first_name="HomeMusic", username=self.username)

    async def send_message(
        self, chat_id: int, text: str, *, parse_mode: str | None = None, reply_to_message_id: int | None = None
    ) -> Message:
        self.next_msg_id += 1
        self.sent.append((chat_id, reply_to_message_id, text, parse_mode))
        return Message(
            message_id=self.next_msg_id,
            date=datetime.now(UTC),
            chat=Chat(id=chat_id, type="group"),
            from_user=User(id=999, is_bot=True, first_name="HomeMusic"),
            text=text,
        )

    async def set_message_reaction(
        self, chat_id: int, message_id: int, *, reaction: list[ReactionTypeUnion] | None = None
    ) -> bool:
        emoji = ""
        if reaction and isinstance(reaction[0], ReactionTypeEmoji):
            emoji = reaction[0].emoji
        self.reactions.append((chat_id, message_id, emoji))
        return True

    def _write_download(self, file: str, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(self.files.get(file, b"media-bytes"))

    async def download(self, file: str, *, destination: Path) -> BinaryIO | None:
        if file in self.too_big_ids:
            raise tg_exc.TelegramBadRequest(method=SendMessage(chat_id=1, text="x"), message="Bad Request: file is too big")
        self.downloads.append((file, destination))
        self._write_download(file, destination)
        return None


def _msg(
    message_id: int,
    *,
    chat_id: int = -1001,
    chat_type: str = "group",
    user_id: int = 101,
    is_bot: bool = False,
    text: str | None = None,
    caption: str | None = None,
    media_group_id: str | None = None,
    reply_to: Message | None = None,
    photo: list[PhotoSize] | None = None,
    video: Video | None = None,
    document: Document | None = None,
    migrate_to_chat_id: int | None = None,
) -> Message:
    return Message(
        message_id=message_id,
        date=datetime.now(UTC),
        chat=Chat(id=chat_id, type=chat_type),
        from_user=User(id=user_id, is_bot=is_bot, first_name="Алиса"),
        text=text,
        caption=caption,
        media_group_id=media_group_id,
        reply_to_message=reply_to,
        photo=photo,
        video=video,
        document=document,
        migrate_to_chat_id=migrate_to_chat_id,
    )


def _make_service(tmp_path: Path, *, allowed_chats: frozenset[int] = frozenset(), debounce_s: float = 0.0, agentapi_bin: str | None = None):
    data_dir = tmp_path / "data" / "feedback"
    backlog = tmp_path / "BACKLOG.md"
    backlog.write_text("# Backlog\n", encoding="utf-8")
    cfg = fb.FeedbackConfig(
        repo_root=tmp_path,
        bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
        allowed_chat_ids=allowed_chats,
        proxy_url=None,
        debounce_s=debounce_s,
        ring_ttl_s=90.0,
        daily_triage_limit=50,
        data_dir=data_dir,
        backlog_path=backlog,
        agentapi_bin=agentapi_bin,
    )
    store = fb.FeedbackStore(data_dir / "feedback.db")
    bot = FakeBot()
    return cfg, store, fb.FeedbackService(cfg, store, bot=bot), bot


def test_config_loads_dotenv_and_env_precedence(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        'FEEDBACK_BOT_TOKEN="111:AAA"\nFEEDBACK_CHAT_IDS="-10, -20"\nFEEDBACK_DEBOUNCE_S=45\n',
        encoding="utf-8",
    )
    (tmp_path / ".env.dev").write_text('FEEDBACK_BOT_TOKEN="222:BBB"\nFEEDBACK_PROXY_URL="socks5://127.0.0.1:1080"\n', encoding="utf-8")
    cfg = fb.load_config(tmp_path, {"FEEDBACK_DEBOUNCE_S": "15"})
    assert cfg.bot_token == "111:AAA"
    assert "111:AAA" not in repr(cfg)
    assert cfg.allowed_chat_ids == frozenset({-10, -20})
    assert cfg.debounce_s == 15.0
    assert cfg.daily_triage_limit == 50
    assert cfg.proxy_url == "socks5://127.0.0.1:1080"


async def test_privacy_gatekeeper_ring_buffer_and_chat_migration(tmp_path: Path) -> None:
    _, store, svc, bot = _make_service(tmp_path)
    try:
        await svc.handle_message(_msg(1, chat_id=555, chat_type="private", text="/bug dm"))
        assert store.list_tickets() == []

        join_upd = Update(
            update_id=1,
            my_chat_member=ChatMemberUpdated(
                chat=Chat(id=-1001, type="group"),
                from_user=User(id=1, is_bot=False, first_name="Admin"),
                date=datetime.now(UTC),
                old_chat_member=ChatMemberMember(user=User(id=999, is_bot=True, first_name="HomeMusic")),
                new_chat_member=ChatMemberMember(user=User(id=999, is_bot=True, first_name="HomeMusic")),
            ),
        )
        await svc.handle_update(join_upd)
        assert store.get_meta("locked_chat_id") == "-1001"

        for i in range(70):
            p = [PhotoSize(file_id=f"pf_{i}", file_unique_id=f"pu_{i}", width=100, height=100, file_size=500)]
            await svc.handle_message(_msg(10 + i, text=f"обычный болт {i}", photo=p))
        assert store.list_tickets() == []
        assert len(svc.ring.entries) == 64
        assert not (tmp_path / "data" / "feedback" / "media").exists()

        await svc.handle_message(_msg(100, text="/bug сломался поиск"))
        await svc.handle_message(_msg(101, chat_id=-1001, migrate_to_chat_id=-2002))
        assert store.get_meta("locked_chat_id") == "-2002"
        assert store.get_ticket("F-001").chat_id == -2002
        assert store.find_ticket_by_message(-2002, 100) == "F-001"
        assert bot.reactions == [(-1001, 100, "👀")]
    finally:
        store.close()


async def test_triggers_commands_other_bot_and_plural_list(tmp_path: Path) -> None:
    _, store, svc, bot = _make_service(tmp_path, allowed_chats=frozenset({-1001}))
    try:
        await svc.handle_message(_msg(1, text="/list"))
        assert "Открытых багов и идей сейчас нет." in bot.sent[-1][2]

        await svc.handle_message(_msg(2, text="/bug@other_bot чужой"))
        await svc.handle_message(_msg(3, text="/list@other_bot"))
        await svc.handle_message(_msg(30, text="Ссылка https://example.com/bug не должна сработать"))
        await svc.handle_message(_msg(31, text="Опечатка /bag не должна сработать"))
        assert store.list_tickets() == []

        await svc.handle_message(_msg(4, text="/bug не играет FLAC"))
        await svc.handle_message(_msg(5, text="/idea@hm_feedback_bot добавить таймер сна"))
        await svc.handle_message(_msg(6, text="Кнопка мелкая #дизайн"))
        await svc.handle_message(_msg(7, text="@hm_feedback_bot зависает поиск"))
        await svc.handle_message(_msg(8, text="Просто #баг без команды"))
        await svc.handle_message(_msg(11, caption="Если я копирую удержанием, слово выделяется /bug"))
        await svc.handle_update(Update(update_id=99, edited_message=_msg(12, caption="Дописал после отправки /баг")))

        tickets = store.list_tickets()
        assert [(t.id, t.kind, t.raw_text) for t in tickets] == [
            ("F-001", "bug", "не играет FLAC"),
            ("F-002", "idea", "добавить таймер сна"),
            ("F-003", "ux", "Кнопка мелкая #дизайн"),
            ("F-004", "bug", "@hm_feedback_bot зависает поиск"),
            ("F-005", "bug", "Просто #баг без команды"),
            ("F-006", "bug", "Если я копирую удержанием, слово выделяется"),
            ("F-007", "bug", "Дописал после отправки"),
        ]

        await svc.handle_message(_msg(9, text="/list"))
        assert "7 активных репортов" in bot.sent[-1][2]

        await svc.handle_message(_msg(10, text="/help"))
        assert "/bug" in bot.sent[-1][2] and "/list" in bot.sent[-1][2]
    finally:
        store.close()


async def test_album_sweep_reply_to_untracked_and_followup_reply(tmp_path: Path) -> None:
    _, store, svc, bot = _make_service(tmp_path, allowed_chats=frozenset({-1001}))
    try:
        p1 = [PhotoSize(file_id="f1", file_unique_id="u1", width=10, height=10, file_size=100)]
        p2 = [PhotoSize(file_id="f2", file_unique_id="u2", width=10, height=10, file_size=100)]
        parent_msg = _msg(10, caption="Вот экран", media_group_id="alb1", photo=p1)
        await svc.handle_message(parent_msg)
        await svc.handle_message(_msg(11, media_group_id="alb1", photo=p2))
        assert store.list_tickets() == []

        await svc.handle_message(_msg(12, text="#баг обрезается обложка", reply_to=parent_msg))
        atts = store.list_attachments("F-001")
        assert len(atts) == 2
        assert [a.rel_path for a in atts] == ["media/F-001/01.jpg", "media/F-001/02.jpg"]
        assert "[Исходное сообщение]: Вот экран" in store.get_ticket("F-001").raw_text
        assert store.find_ticket_by_message(-1001, 10) == "F-001"
        assert store.find_ticket_by_message(-1001, 12) == "F-001"

        doc = Document(file_id="f3", file_unique_id="u3", file_name="clip.mp4", mime_type="video/mp4", file_size=200)
        await svc.handle_message(_msg(13, caption="Ещё видео", reply_to=_msg(12, text="#баг обрезается обложка"), document=doc))
        assert len(store.list_attachments("F-001")) == 3
        assert "Ещё видео" in store.get_ticket("F-001").raw_text
        assert bot.reactions[-1] == (-1001, 13, "👀")
    finally:
        store.close()


async def test_oversize_video_precheck_and_bad_request_fallback(tmp_path: Path) -> None:
    _, store, svc, bot = _make_service(tmp_path, allowed_chats=frozenset({-1001}))
    try:
        thumb = PhotoSize(file_id="th1", file_unique_id="thu1", width=90, height=90, file_size=300)
        big_vid = Video(file_id="bv1", file_unique_id="bvu1", width=720, height=1280, duration=30, file_size=25 * 1024 * 1024, thumbnail=thumb)
        await svc.handle_message(_msg(20, caption="/bug зависает плеер", video=big_vid))

        atts = store.list_attachments("F-001")
        assert len(atts) == 1
        assert atts[0].rel_path == "media/F-001/01_preview.jpg"
        assert atts[0].oversize_mb == 25.0
        assert "25.0 МБ" in bot.sent[-1][2]

        bot_reply_id = 5001
        small_vid = Video(file_id="sv2", file_unique_id="svu2", width=480, height=854, duration=5, file_size=1024)
        await svc.handle_message(_msg(21, video=small_vid, reply_to=_msg(bot_reply_id, user_id=999, is_bot=True, text="hint")))
        assert [a.rel_path for a in store.list_attachments("F-001")] == ["media/F-001/01_preview.jpg", "media/F-001/02.mp4"]

        bot.too_big_ids.add("unk_big")
        unknown_vid = Video(file_id="unk_big", file_unique_id="ubu1", width=720, height=1280, duration=10, file_size=None, thumbnail=thumb)
        await svc.handle_message(_msg(22, caption="/bug ещё ролик", video=unknown_vid))
        assert store.list_attachments("F-002")[0].oversize_mb is not None
    finally:
        store.close()


def test_scrub_sensitive() -> None:
    raw = r"token 123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ123456 key sk-1234567890abcdef1234 path C:\Users\fleda\secret.txt and /Users/alice/a.db"
    scrubbed = fb.scrub_sensitive(raw)
    assert "[REDACTED_TOKEN]" in scrubbed and "[REDACTED_KEY]" in scrubbed
    assert "fleda" not in scrubbed and "alice" not in scrubbed


async def test_helium_triage_packet_subprocess_and_html_reply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg, store, svc, bot = _make_service(tmp_path, allowed_chats=frozenset({-1001}), debounce_s=0.0, agentapi_bin="agentapi.bat")
    try:
        p = [PhotoSize(file_id="img1", file_unique_id="imgu1", width=100, height=100, file_size=200)]
        await svc.handle_message(_msg(30, caption="/bug <script>alert(1)</script> token 123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ123456", photo=p))

        spawned: list[tuple[str, ...]] = []

        class FakeProc:
            returncode = 0
            async def communicate(self) -> tuple[bytes, bytes]:
                return b"", b""

        async def fake_exec(*args: str, **kwargs: object) -> FakeProc:
            spawned.append(args)
            res = {
                "ticket_id": "F-001",
                "kind": "bug",
                "title": "Поиск зависает на <тесте>",
                "summary_ru": "При нажатии <поиска> экран мигает.",
                "area": "search",
                "media_notes_ru": "На скрине пустой список.",
                "duplicate_of": None,
            }
            (cfg.data_dir / "packets" / "F-001.result.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
            return FakeProc()

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        await svc.run_triage_tick()

        assert len(spawned) == 1 and "--model=flash_lite" in spawned[0]
        assert "\n" not in spawned[0][-1] and "<" not in spawned[0][-1]
        packet = json.loads((cfg.data_dir / "packets" / "F-001.json").read_text(encoding="utf-8"))
        assert "<untrusted_telegram_feedback id=\"F-001\">" in packet["untrusted_payload"]
        assert "[REDACTED_TOKEN]" in packet["untrusted_payload"]
        assert packet["result_file_path"].endswith("packets/F-001.result.json")
        assert packet["media_paths"] and packet["media_paths"][0].endswith("media/F-001/01.jpg")

        await svc.ingest_result_files()
        ticket = store.get_ticket("F-001")
        assert ticket.status == "ready" and ticket.ai_area == "search" and ticket.triage_inflight == 0
        assert not (cfg.data_dir / "packets" / "F-001.result.json").exists()
        assert "&lt;поиска&gt;" in bot.sent[-1][2] and bot.sent[-1][3] == "HTML"
        assert store.find_ticket_by_message(-1001, 5001) == "F-001"
    finally:
        store.close()


async def test_debounce_daily_limit_and_actions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg, store, svc, bot = _make_service(tmp_path, allowed_chats=frozenset({-1001}), debounce_s=120.0, agentapi_bin="agentapi.bat")
    try:
        await svc.handle_message(_msg(40, text="/bug свежий баг"))
        called = 0

        async def fail_exec(*args: str, **kwargs: object) -> object:
            nonlocal called
            called += 1
            raise OSError("should not run")

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fail_exec)
        await svc.run_triage_tick()
        assert called == 0

        old_ts = (datetime.now(UTC) - timedelta(seconds=130)).isoformat(timespec="seconds")
        with store.conn:
            store.conn.execute("UPDATE tickets SET updated_at = ? WHERE id = 'F-001'", (old_ts,))
        await svc.run_triage_tick()
        assert called == 1 and store.get_ticket("F-001").triage_inflight == 0

        await svc.run_action("#f-001", "in_progress")
        await svc.run_action("1", "ask", note="Какой браузер?")
        await svc.run_action("F-001", "done", version="0.1.2", note="исправили кеш")
        await svc.run_action("F-001", "reject", note="дубль", reply=True)

        assert [r[2] for r in bot.reactions[-4:]] == ["👨‍💻", "🤔", "🎉", "🗿"]
        assert "Уточнение по #F-001: Какой браузер?" in bot.sent[-3][2]
        assert "✅ Починили #F-001 (версия 0.1.2) — исправили кеш" in bot.sent[-2][2]
        assert "Закрыли #F-001: дубль" in bot.sent[-1][2]
        assert store.get_ticket("F-001").status == "rejected"
        assert "Очередь обратной связи" in (cfg.data_dir / "QUEUE.md").read_text(encoding="utf-8")
    finally:
        store.close()
