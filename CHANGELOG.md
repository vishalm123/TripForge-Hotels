# Changelog

Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added
- Repository skeleton: README, `.env.example`, `.gitignore`, `.gitattributes` (VIS-30).
- Migration `20261231000001_create_hotels_schema`: locations, hotels, rooms (one row per physical room), reservations. Double booking is blocked in the database by the exclusion constraint `reservations_no_overlap` (btree_gist, half-open date ranges, CONFIRMED rows only); stays are limited to 1–30 nights (VIS-30).
- Deterministic synthetic data generator (`db/seed/generate.py`, 60 hotels / 1,500 rooms / 500 reservations in dev, 400 / 10,000 / 5,000 with `--full`) and invariant checks (`db/seed/validate.sql`) (VIS-30).
