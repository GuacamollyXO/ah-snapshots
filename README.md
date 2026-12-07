# ah-snapshots

Hourly auction house snapshots from the Blizzard Game Data API (WoW Classic "Forever", EU), fetched by GitHub Actions so no data is lost while the home PC is off.

- `ah_fetch.py`: the fetch script (standard library only).
- `.github/workflows/fetch.yml`: runs twice an hour and uploads each new snapshot to a release per day (`snap-YYYY-MM-DD`, UTC). Releases older than 30 days are deleted.
- File names: `h<house>_<item|commodity>_<YYYYMMDDTHHMMSSZ>.json.gz`, the timestamp is Blizzard's `Last-Modified` of that data.

Secrets: `BLIZZARD_CLIENT_ID`, `BLIZZARD_CLIENT_SECRET`.
