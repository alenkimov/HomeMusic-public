# Tidy replay fixtures

Run `python -m tests.tidy_replay` from `hub/`. The report shows the current rules, the experimental
result, and the expected result for each case. The replay uses local fixtures and needs no PostgreSQL
connection, audio files, or catalog requests. The pytest suite also checks the current artist and file
scanners in an isolated test database.

With the Hub's database configuration, `python -m tests.tidy_replay --artist-id 919` compares saved
complete album roots of The Weeknd with related titles. It reads a PostgreSQL snapshot in a read-only
transaction and compares metadata offline. The output shows candidates for inspection.

Add `--release-title 'Kiss Land'` to run the worker's scoped same-edition comparison and proposal planner
against the saved snapshots. Repeat `--release-title` to test a batch of releases. This path uses saved
corrections and cached covers and reports both checks without writing or contacting providers.

With the same configuration, `python -m tests.tidy_replay --history` inventories the full proposal
journal. It checks every pending proposal's saved preconditions, compares the stored metadata of
pending version labels and import matches, and checks whether each lyric change has a hash-verified
original. The report contains proposal IDs and evidence counts. It contains no lyric lines and makes
no writes or external requests. Journal outcomes record what happened. Expected replay decisions
are set independently because most automatic edits have never been explicitly reviewed.

- `catalog` uses compact snapshots from eight saved Spotify, Yandex Music and Deezer release records.
  The tracklists, durations, dates and provided recording codes come from the catalog snapshots.
  The matching Kiss Land covers were checked separately.
- `library` uses the public references of the separate Bones profiles already known to the Hub.
- `reconstruction` uses the saved recording references and codes for «сайт» and «не везёт». The
  historical file comparison is represented by a score that rounds to the reported 93%. The confirmed
  file owner is supplied as a case input.
- `journal_pair` uses saved title, artist, duration and recording-code fields from the two sides of an
  unresolved import match. The references are synthetic.
- `journal_pattern` uses invented lyric lines that exercise structures found in the journal. Only the
  chosen replacement and previous text are recoverable for many historical edits. Rejected source
  variants often have to be represented by a control case.
- `control` covers deliberately constructed conflicts, incomplete data and ambiguous matches.

Add a case to `cases.json` with its input facts and expected decision. For an album match, include the
expected number of matched tracks and the bonus or unresolved tracks where applicable. Add catalogue
snapshots to `albums.json` when needed. Use `imports.json` for journal pairs and `lyrics.json` for lyric
cases. The test parametrization picks up the new case automatically.
