# Tidy replay fixtures

Run `python -m tests.tidy_replay` from `hub/`. The report shows the current rules, the experimental
result, and the expected result for each case. The replay uses local fixtures and needs no PostgreSQL
connection, audio files, or catalog requests. The pytest suite also checks the current artist and file
scanners in an isolated test database.

With the Hub's database configuration, `python -m tests.tidy_replay --artist-id 919` compares saved
complete album roots of The Weeknd with related titles. It reads a PostgreSQL snapshot in a read-only
transaction and compares metadata offline. The output shows candidates for inspection.

- `catalog` uses compact snapshots from eight saved Spotify, Yandex Music and Deezer release records.
  The tracklists, durations, dates and provided recording codes come from the catalog snapshots.
  The matching Kiss Land covers were checked separately.
- `library` uses the public references of the separate Bones profiles already known to the Hub.
- `reconstruction` uses the saved recording references and codes for «сайт» and «не везёт». The
  historical file comparison is represented by a score that rounds to the reported 93%. The confirmed
  file owner is supplied as a case input.
- `control` covers deliberately constructed conflicts, incomplete data and ambiguous matches.

Add a case to `cases.json` with its input facts and expected decision. For an album match, include the
expected number of matched tracks and the bonus or unresolved tracks where applicable. Add catalogue
snapshots to `albums.json` when needed. The test parametrization picks up the new case automatically.
