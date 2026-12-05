# Derive favorites from the Hub journal and verified sources

Status — Accepted

## Context

A like can arrive from a user action, a transfer that carries the original date, or a star seen in Navidrome. The same track can appear under multiple catalog or file IDs. Navidrome can omit a song during a scan or while its file is unavailable.

## Decision

Use the Hub's journal of like, unlike, and rollback events to determine the user's own decisions. Fold verified aliases to the same Hub track. Record an external like or unlike when reconciliation has evidence of a decision. Derived membership must respect an effective unlike.

Project “Любимое” from the journal, selected imports, and observed Navidrome stars. Preserve the imported date when it is available. Discovering a mirrored star for an already listed track preserves the existing date. A later explicit like after an unlike starts a new addition.

Reconcile external stars with the journal before treating a disappearance as an unlike. A failed read or an absent file leaves the entry pending verification. Compare the actual track-to-file bindings when reusing the cached projection so that a relink can change membership even when the library's file count stays the same.

## Consequences

Likes can exist for tracks whose files have yet to arrive. A scan can refresh available files and remove duplicate representations while preserving membership and dates. An unavailable Navidrome snapshot delays reconciliation and lets the Hub continue showing its known state.

[Journal](../../hub/app/favorites.py) · [«Любимое»](../../hub/app/favorites_liked.py) · [Reconciliation with Navidrome](../../hub/app/favorites_navidrome.py) · [Favorites endpoint](../../hub/app/api/medialib.py)
