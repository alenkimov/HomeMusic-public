# Preserve track and file identity across library edits

Status — Accepted

## Context

A catalog track can join the Hub library before it has audio. A library track can then gain, lose, or change its main file. Navidrome scans the same library and assigns song IDs that external players use. Windows and Linux can resolve differently cased paths differently.

## Decision

Use the Hub track ID for membership, tags, and listening history. Give each audio file a UUID and store it in the file's `HOMEMUSIC_TRACK_ID` tag. Navidrome uses that tag to derive a persistent identity. Store the Navidrome song ID as a binding on the file and use the `main` flag to select which file plays. Changing the main file preserves the Hub track ID.

Store the file path relative to the Hub library. When linking a scan result, strip the configured Navidrome music root from absolute paths and compare the entire relative path. The bundled configuration uses `/music`. For a custom mount, set `NAVIDROME_MUSIC_ROOT` on the Hub to the absolute path Navidrome reports. A spelling difference in case or Unicode normalization requires the filesystem to confirm that both paths reach the same file. Catalog metadata can find candidates. File identity determines which candidate to bind.

Keep the existing path and binding when a library edit resolves to the same file. After a physical move, the worker verifies the binding against a completed scan. A new file gets its own UUID. Existing track membership and history follow the track, and synchronization updates the external playlist and star bindings.

## Consequences

File moves can temporarily leave a Navidrome binding pending. The Hub can still play the local file by its track ID. Case-sensitive installations can retain distinct filenames. The binding follows verified scan results because Navidrome's Subsonic song response currently exposes the path and song ID.

[File model](../../hub/app/models/library.py) · [Relocation](../../hub/app/library/editor.py) · [Scan and link](../../hub/app/jobs/downloads.py)
