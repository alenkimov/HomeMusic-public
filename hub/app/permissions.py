"""Role-based access control and Telegram-style granular moderator permissions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from app.models.accounts import User

UserRole = Literal["admin", "moderator", "user"]

PermKey = Literal[
    "manage_files",
    "upload_public",
    "edit_metadata",
    "edit_artwork",
    "edit_lyrics",
    "manage_tidy",
    "delete_files",
    "invite_users",
]


@dataclass(frozen=True)
class PermSpec:
    key: PermKey
    title: str
    description: str
    default_for_moderator: bool


PERM_SPECS: tuple[PermSpec, ...] = (
    PermSpec(
        "manage_files",
        "Замена и выбор аудиофайлов",
        "«Найти другой файл», переключение главного файла трека, раздел «Качество звука», восстановление файла из истории",
        True,
    ),
    PermSpec(
        "upload_public",
        "Загрузка файлов сразу в общую библиотеку",
        "Загруженные с диска MP3/FLAC попадают в общую библиотеку напрямую без песочницы, плюс загрузка файла при замене",
        True,
    ),
    PermSpec(
        "edit_metadata",
        "Редактирование названий и связей",
        "Переименование треков, альбомов и артистов; псевдонимы, версии, перенос в альбом, слияния, «Это другой артист» и скрытие тёзок",
        True,
    ),
    PermSpec(
        "edit_artwork",
        "Обложки и оформление артистов",
        "Смена и загрузка обложек альбомов и треков, выбор фото и баннеров исполнителей",
        True,
    ),
    PermSpec(
        "edit_lyrics",
        "Тексты, караоке и переводы",
        "Выбор и ввод текста, пометка «без слов», сдвиг таймингов, правка перевода, переперевод LLM и GPU-анализ вокала",
        True,
    ),
    PermSpec(
        "manage_tidy",
        "Наведение порядка и жалобы",
        "Раздел «Наведение порядка»: разбор предложений, жалоб пользователей и одобрение пользовательских загрузок",
        True,
    ),
    PermSpec(
        "delete_files",
        "Удаление файлов и общая корзина",
        "Удаление файлов треков с сервера (включая чужие/общие), просмотр и восстановление из общей корзины",
        False,
    ),
    PermSpec(
        "invite_users",
        "Приглашение новых пользователей",
        "Создание и отзыв одноразовых инвайт-кодов (новые пользователи всегда получают роль «Пользователь»)",
        False,
    ),
)

ALL_PERMS: tuple[PermKey, ...] = tuple(p.key for p in PERM_SPECS)
ALL_PERMS_SET: frozenset[str] = frozenset(ALL_PERMS)
DEFAULT_MODERATOR_PERMS: list[str] = [p.key for p in PERM_SPECS if p.default_for_moderator]


def effective_role(user: User) -> UserRole:
    if user.is_admin or user.role == "admin":
        return "admin"
    if user.role == "moderator":
        return "moderator"
    return "user"


def effective_permissions(user: User) -> list[str]:
    role = effective_role(user)
    if role == "admin":
        return list(ALL_PERMS)
    if role == "moderator":
        raw = user.permissions or []
        return [p for p in ALL_PERMS if p in raw]
    return []


def has_perm(user: User, perm: PermKey) -> bool:
    role = effective_role(user)
    if role == "admin":
        return True
    if role == "moderator":
        return perm in (user.permissions or ())
    return False


def has_any_perm(user: User, *perms: PermKey) -> bool:
    role = effective_role(user)
    if role == "admin":
        return True
    if role == "moderator":
        owned = set(user.permissions or ())
        return any(p in owned for p in perms)
    return False


def sanitize_permissions(perms: list[str]) -> list[str]:
    wanted = set(perms)
    return [p for p in ALL_PERMS if p in wanted]
