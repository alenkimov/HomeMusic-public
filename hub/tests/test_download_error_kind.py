"""What a download's error is, told apart from its words (`DownloadItem.error_kind`): the page tells by it."""

from __future__ import annotations

from app.models.downloads import DownloadItem


def test_other_words_of_an_error_are_another_error():
    item = DownloadItem(error="Не найдено ни в одном источнике", error_kind="not_found")
    assert item.error_kind == "not_found"
    item.error = "Файл не подошёл (короче)"  # told anew with its words, or none
    assert item.error_kind is None
    item.error, item.error_kind = "Ни один кандидат не подошёл", "none_fit"
    assert item.error_kind == "none_fit"
    item.error = "Ни один кандидат не подошёл"  # the same words: the same error
    assert item.error_kind == "none_fit"
