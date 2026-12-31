# StayMock: tripforge-hotels

**Synthetic hotel search and simulated reservation service** for TripForge, a collaborative AI travel planner. It will provide a REST API (Go) and a small React UI on its own PostgreSQL database.

> ⚠️ **Everything here is synthetic.** Hotels, rooms, prices, addresses and reservations are generated test data. Nothing is real, bookable or connected to any hotel company.

---

## Status

| Area | State |
|---|---|
| Database schema, migrations, synthetic data, validation | ✅ Done (VIS-30) |
| Local dev Postgres + dbmate (`docker-compose.dev.yml`) | ⬜ To do (VIS-30) |
| Go service, API, OpenAPI contract, React UI, Dockerfile, CI | ⬜ To do (W4) |

## Part of TripForge

| Repo | Role | Stack |
|---|---|---|
| tripforge-flights | SkyMock: flights | TypeScript, Fastify, React |
| tripforge-cars | RentMock: rental cars | Python, Flask, Jinja |
| **tripforge-hotels** (this repo) | StayMock: hotels | Go, React |
| tripforge-planner | Group chat + AI agent (Qwen via Ollama, MCP tools) | React, Python |

The planner's AI agent will call this service's **read-only search endpoints** through an MCP tool adapter. No other service reads this database directly.

## Quick start (Windows PowerShell)

**Prerequisites:** Docker Desktop, and Python 3.11+ for the data generator (standard library only).

### 1. Configure

```powershell
Copy-Item .env.example .env
```

Edit `.env`: set `POSTGRES_PASSWORD`, and put the same password inside `DATABASE_URL`. Postgres listens on host port **5435** so it can run next to tripforge-flights (5433) and tripforge-cars (5434).

### 2. Start the database, migrate, seed and validate

```powershell
docker compose -f docker-compose.dev.yml up -d postgres
```
```powershell
docker compose -f docker-compose.dev.yml run --rm dbmate up
```
```powershell
python db/seed/generate.py
```
```powershell
docker compose -f docker-compose.dev.yml exec -T postgres psql -q -U hotels_svc -d tripforge_hotels -f /db/seed/seed.sql
```
```powershell
docker compose -f docker-compose.dev.yml exec -T postgres psql -U hotels_svc -d tripforge_hotels -f /db/seed/validate.sql
```

The last command prints `All hotels data checks passed.` and a summary row, or stops with `FAIL: ...`.

Loading the seed **wipes all existing data**, including reservations.

## Data model

```mermaid
erDiagram
  locations ||--o{ hotels : "city_code"
  hotels ||--|{ rooms : "hotel_id"
  rooms ||--o{ reservations : "room_id"
  locations {
    char city_code PK
    text city_name
  }
  hotels {
    text hotel_id PK
    char city_code FK
    text name
    numeric rating
    text address
  }
  rooms {
    text room_id PK
    text hotel_id FK
    text room_number
    text room_type
    smallint max_guests
    numeric nightly_price_usd
  }
  reservations {
    text reservation_id PK
    text room_id FK
    date check_in
    date check_out
    text guest_name
    smallint guests
    numeric total_price_usd
    text status
  }
```

- **One row per physical room.** Availability is counted from rooms and reservations; there is no "available rooms" column to keep in sync.
- **No double booking, enforced by the database.** The exclusion constraint `reservations_no_overlap` forbids two `CONFIRMED` reservations for the same room whose ranges `[check_in, check_out)` overlap. When two requests race for one room, the loser gets SQLSTATE `23P01`.
- **Half-open ranges.** Checking out on 10 April and a new check-in on 10 April do not overlap.
- **Cancelled reservations never block a room** (the constraint has `WHERE (status = 'CONFIRMED')`).
- Stays are 1–30 nights (a `CHECK`).
- All rooms of one type in one hotel have the same price and `max_guests`. `validate.sql` checks this; the schema does not enforce it.

## Synthetic data

`db/seed/generate.py` writes `db/seed/seed.sql` (git-ignored) using `COPY`:

| Size | Hotels | Rooms | Reservations | Command |
|---|---:|---:|---:|---|
| Dev (default) | 60 | 1,500 | 500 | `python db/seed/generate.py` |
| Full (load tests) | 400 | 10,000 | 5,000 | `python db/seed/generate.py --full` |

- **Deterministic:** the same `--seed` and sizes give a byte-identical file (the script prints a SHA-256 prefix; run it twice to check).
- 5 cities (NYC, LAX, SFO, MIA, CHI) with the same number of hotels each, and 25 rooms per hotel. The dev size is 60 hotels because the demo check needs at least 10 in LAX.
- Room types (max guests): `STANDARD` (2), `DOUBLE` (2), `FAMILY` (4), `SUITE` (3). Every hotel has all four.
- Nightly price depends on rating, city and room type, plus noise. Reservation total = nights × nightly price.
- Seeded `CONFIRMED` reservations never overlap (the generator tracks booked ranges per room, then the constraint re-checks them on load). About 5% are `CANCELLED`.
- All reservations fall inside the shared window 2027-03-01 → 2027-05-31.

`db/seed/validate.sql` checks: the 5 cities and 25 rooms per hotel, the exclusion constraint exists, no overlapping confirmed reservations, prices = nights × nightly price, no room over its guest limit, reservations made before check-in and inside the window, one price per room type in each hotel, every hotel has all room types, at least 10 LAX hotels have a FAMILY or SUITE room free for 2027-03-15 → 2027-03-20 (demo path), and room types are priced in order.

## Environment variables

Full list with comments: [.env.example](.env.example).

| Variable | Used for |
|---|---|
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` / `POSTGRES_HOST_PORT` | Dev database container |
| `DATABASE_URL`, `PORT` (3003), `LOG_LEVEL`, `DB_STATEMENT_TIMEOUT_MS` | Go service (not written yet) |

## Changelog

See [CHANGELOG.md](CHANGELOG.md).
