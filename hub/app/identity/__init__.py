"""What is one and the same: two releases of the catalogs, two artists of the library, two albums, two recordings.

Every question of the kind is answered the same way here, from the Hub's own data:

- `names` — what makes two names the same name (one way of writing it down for everybody who compares);
- `clues` — what tells that two things are one, each with its weight (or its veto, which tells they are not), summed
  into a judgement: sure (done by itself), worth asking (the AI, else a person), or not one;
- `tracklists` — two lists of tracks laid side by side in their order, a track missing on either side allowed:
  which of them are one recording.

The callers (`app.catalog.release_matches`, `app.tidy.twins`) say which clues their question has and where its
bands lie; the clues they find are the words the listener reads («4 записи звучат одинаково»), and the score is
their sum — what is shown and what is decided are one thing.
"""
