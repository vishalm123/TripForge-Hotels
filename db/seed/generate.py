"""Deterministic synthetic data generator for StayMock (tripforge-hotels).

Writes a single SQL file that TRUNCATEs the tables and bulk-loads them with
COPY. Standard library only, so it runs on any Python 3.11+ and is NOT a
runtime dependency of the Go service.

Same --seed + same sizes  ->  byte-identical output file.

Every hotel has 25 rooms (decision D8).

Usage (from repo root):
    python db/seed/generate.py                      # dev size: 60 hotels / 500 reservations
    python db/seed/generate.py --full               # target size: 400 / 5,000
    python db/seed/generate.py --hotels 100 --reservations 900 --seed 7
"""

from __future__ import annotations

import argparse
import hashlib
import random
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

# ---------------------------------------------------------------------------
# Shared TripForge world. These values MUST match the flights/cars generators
# (same city codes, same date window) so the agent can combine results.
# ---------------------------------------------------------------------------
WINDOW_START = date(2027, 3, 1)
WINDOW_END = date(2027, 5, 31)  # last day a guest may check in or out

LOCATIONS = [
    ("NYC", "New York"),
    ("LAX", "Los Angeles"),
    ("SFO", "San Francisco"),
    ("MIA", "Miami"),
    ("CHI", "Chicago"),
]

# The demo prompt must always have answers: enough hotels in this city with a
# FAMILY or SUITE room free for these nights. validate.sql checks the same rule.
DEMO_CITY = "LAX"
DEMO_CHECK_IN, DEMO_CHECK_OUT = date(2027, 3, 15), date(2027, 3, 20)
DEMO_ROOM_TYPES = ("FAMILY", "SUITE")
MIN_DEMO_HOTELS = 10

# room_type -> (max guests, price multiplier, weight)
ROOM_TYPES = {
    "STANDARD": (2, 1.00, 40),
    "DOUBLE": (2, 1.15, 30),
    "FAMILY": (4, 1.50, 18),
    "SUITE": (3, 2.00, 12),
}
ROOM_TYPE_ORDER = list(ROOM_TYPES)  # stable order, cheapest first
ROOMS_PER_HOTEL = 25
ROOMS_PER_FLOOR = 5

# Price multiplier per city (invented, same values as tripforge-cars).
CITY_FACTOR = {"NYC": 1.25, "LAX": 1.10, "SFO": 1.20, "MIA": 1.00, "CHI": 0.95}
BASE_NIGHTLY_USD = 110

# Fictional hotel names: every one starts with a word that says "not real".
NAME_PREFIXES = [
    "Mock",
    "Demo",
    "Sample",
    "Placeholder",
    "Synthetic",
    "Fixture",
    "Draft",
    "Stub",
    "Seeded",
    "Pretend",
    "Fictional",
    "Imaginary",
]
NAME_ENDINGS = [
    "Harbor Inn",
    "Garden Hotel",
    "Plaza Hotel",
    "Skyline Suites",
    "Station Lodge",
    "Park House",
    "Riverside Hotel",
    "Lantern Inn",
    "Courtyard House",
    "Summit Lodge",
]
STREETS = [
    "Mock Avenue",
    "Sample Street",
    "Placeholder Road",
    "Demo Boulevard",
    "Fixture Lane",
    "Synthetic Way",
]

# Stay length in nights and how likely each is.
LENGTHS = [1, 2, 3, 4, 5, 6, 7, 10, 14]
LENGTH_WEIGHTS = [12, 18, 20, 16, 12, 8, 8, 4, 2]

FIRST_NAMES = [
    "Avery",
    "Jordan",
    "Riley",
    "Morgan",
    "Casey",
    "Taylor",
    "Quinn",
    "Rowan",
    "Sage",
    "Parker",
    "Emerson",
    "Hayden",
    "Kai",
    "Logan",
    "Reese",
    "Skyler",
]
LAST_NAMES = [
    "Testwell",
    "Sampleton",
    "Mockford",
    "Demoson",
    "Fakeley",
    "Stubbs",
    "Fixture",
    "Seedman",
    "Placeholder",
    "Synthwood",
    "Draftly",
    "Pilotson",
]

# Fixed "now" for generated timestamps -> output never depends on wall-clock time.
BOOKING_EPOCH = datetime(2026, 12, 1, tzinfo=UTC)

CANCELLED_SHARE = 0.05

FULL_HOTELS, FULL_RESERVATIONS = 400, 5_000
DEV_HOTELS, DEV_RESERVATIONS = 60, 500


@dataclass
class Hotel:
    hotel_id: str
    city_code: str
    name: str
    rating_tenths: int
    address: str


@dataclass
class Room:
    room_id: str
    hotel: Hotel
    room_number: str
    room_type: str
    max_guests: int
    price_cents: int
    booked: list[tuple[date, date]] = field(
        default_factory=list
    )  # CONFIRMED [check_in, check_out)

    def is_free(self, check_in: date, check_out: date) -> bool:
        """Half-open overlap test, same rule as daterange(..., '[)') && in Postgres."""
        return not any(
            check_in < end and start < check_out for start, end in self.booked
        )


@dataclass
class Reservation:
    reservation_id: str
    room_id: str
    check_in: date
    check_out: date
    guest_name: str
    guests: int
    total_cents: int
    status: str
    created_at: datetime


def ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S+00:00")


def money(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"


def generate_hotels(rng: random.Random, n_hotels: int) -> list[Hotel]:
    all_names = [f"{p} {e}" for p in NAME_PREFIXES for e in NAME_ENDINGS]
    min_hotels = MIN_DEMO_HOTELS * len(LOCATIONS)
    max_hotels = len(all_names) * len(LOCATIONS)
    if not min_hotels <= n_hotels <= max_hotels:
        raise SystemExit(f"--hotels must be between {min_hotels} and {max_hotels}")

    # Names are unique within a city: each city takes them from its own shuffled list.
    names = {city: rng.sample(all_names, len(all_names)) for city, _ in LOCATIONS}
    hotels: list[Hotel] = []
    for i in range(n_hotels):
        city, city_name = LOCATIONS[i % len(LOCATIONS)]  # even split across cities
        hotels.append(
            Hotel(
                hotel_id=f"HT-{1000 + i}",
                city_code=city,
                name=names[city].pop(),
                rating_tenths=rng.randint(25, 49),
                address=f"{rng.randint(1, 999)} {rng.choice(STREETS)}, {city_name}",
            )
        )
    return hotels


def nightly_prices(rng: random.Random, hotel: Hotel) -> dict[str, int]:
    """One price in cents per room type: rating x city x a hotel-wide random spread."""
    rating_factor = 0.6 + (hotel.rating_tenths - 25) * 0.045  # 2.5 -> 0.6, 4.9 -> 1.68
    base = (
        BASE_NIGHTLY_USD
        * rating_factor
        * CITY_FACTOR[hotel.city_code]
        * rng.uniform(0.9, 1.15)
    )
    # e.g. 142 dollars -> 141.99
    return {t: round(base * ROOM_TYPES[t][1]) * 100 - 1 for t in ROOM_TYPE_ORDER}


def generate_rooms(rng: random.Random, hotels: list[Hotel]) -> list[Room]:
    weights = [ROOM_TYPES[t][2] for t in ROOM_TYPE_ORDER]
    rooms: list[Room] = []
    for hotel in hotels:
        prices = nightly_prices(rng, hotel)
        # At least one room of every type, the rest weighted. Sorted, so the
        # cheap rooms are on the low floors and the suites on top.
        types = ROOM_TYPE_ORDER + rng.choices(
            ROOM_TYPE_ORDER, weights=weights, k=ROOMS_PER_HOTEL - len(ROOM_TYPE_ORDER)
        )
        types.sort(key=ROOM_TYPE_ORDER.index)
        for i, room_type in enumerate(types):
            floor, position = divmod(i, ROOMS_PER_FLOOR)
            rooms.append(
                Room(
                    room_id=f"RM-{10000 + len(rooms)}",
                    hotel=hotel,
                    room_number=f"{floor + 1}{position + 1:02d}",  # 101..105, 201..
                    room_type=room_type,
                    max_guests=ROOM_TYPES[room_type][0],
                    price_cents=prices[room_type],
                )
            )
    return rooms


def generate_reservations(
    rng: random.Random, rooms: list[Room], n_res: int
) -> list[Reservation]:
    window_days = (WINDOW_END - WINDOW_START).days
    out: list[Reservation] = []
    for _ in range(n_res):
        status = "CANCELLED" if rng.random() < CANCELLED_SHARE else "CONFIRMED"
        # Bounded retries keep this deterministic and fast; skip rather than double-book.
        for _attempt in range(50):
            room = rng.choice(rooms)
            nights = rng.choices(LENGTHS, weights=LENGTH_WEIGHTS)[0]
            check_in = WINDOW_START + timedelta(
                days=rng.randint(0, window_days - nights)
            )
            check_out = check_in + timedelta(days=nights)
            # CANCELLED rows may overlap anything: the exclusion constraint ignores them.
            if status == "CANCELLED" or room.is_free(check_in, check_out):
                break
        else:
            continue
        if status == "CONFIRMED":
            room.booked.append((check_in, check_out))
        check_in_dt = datetime(check_in.year, check_in.month, check_in.day, tzinfo=UTC)
        lead_minutes = int((check_in_dt - BOOKING_EPOCH).total_seconds() // 60)
        out.append(
            Reservation(
                reservation_id=f"HR-{100000 + len(out)}",
                room_id=room.room_id,
                check_in=check_in,
                check_out=check_out,
                guest_name=f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}",
                guests=rng.randint(1, room.max_guests),
                total_cents=nights * room.price_cents,
                status=status,
                created_at=BOOKING_EPOCH
                + timedelta(minutes=rng.randint(0, lead_minutes - 60)),
            )
        )
    return out


def check_demo_path(rooms: list[Room]) -> None:
    hotels = {
        r.hotel.hotel_id
        for r in rooms
        if r.hotel.city_code == DEMO_CITY
        and r.room_type in DEMO_ROOM_TYPES
        and r.is_free(DEMO_CHECK_IN, DEMO_CHECK_OUT)
    }
    if len(hotels) < MIN_DEMO_HOTELS:
        raise SystemExit(
            f"demo path broken: only {len(hotels)} {DEMO_CITY} hotels have a free "
            f"{' or '.join(DEMO_ROOM_TYPES)} room (need {MIN_DEMO_HOTELS})"
        )


def copy_block(table: str, columns: list[str], rows: list[list[str]]) -> str:
    # Values never contain tabs, newlines or backslashes, so no COPY escaping is needed.
    lines = [f"COPY {table} ({', '.join(columns)}) FROM stdin;"]
    lines += ["\t".join(r) for r in rows]
    lines.append("\\.")
    return "\n".join(lines) + "\n"


def render_sql(
    seed: int, hotels: list[Hotel], rooms: list[Room], reservations: list[Reservation]
) -> str:
    out = [
        "-- GENERATED FILE. Do not edit. Re-create with: python db/seed/generate.py",
        f"-- seed={seed} hotels={len(hotels)} rooms={len(rooms)} reservations={len(reservations)}",
        "\\set ON_ERROR_STOP on",
        "BEGIN;",
        "TRUNCATE reservations, rooms, hotels, locations RESTART IDENTITY CASCADE;",
        copy_block(
            "locations", ["city_code", "city_name"], [list(x) for x in LOCATIONS]
        ),
        copy_block(
            "hotels",
            ["hotel_id", "city_code", "name", "rating", "address"],
            [
                [
                    h.hotel_id,
                    h.city_code,
                    h.name,
                    f"{h.rating_tenths // 10}.{h.rating_tenths % 10}",
                    h.address,
                ]
                for h in hotels
            ],
        ),
        copy_block(
            "rooms",
            [
                "room_id",
                "hotel_id",
                "room_number",
                "room_type",
                "max_guests",
                "nightly_price_usd",
            ],
            [
                [
                    r.room_id,
                    r.hotel.hotel_id,
                    r.room_number,
                    r.room_type,
                    str(r.max_guests),
                    money(r.price_cents),
                ]
                for r in rooms
            ],
        ),
        copy_block(
            "reservations",
            [
                "reservation_id",
                "room_id",
                "check_in",
                "check_out",
                "guest_name",
                "guests",
                "total_price_usd",
                "status",
                "created_at",
            ],
            [
                [
                    r.reservation_id,
                    r.room_id,
                    r.check_in.isoformat(),
                    r.check_out.isoformat(),
                    r.guest_name,
                    str(r.guests),
                    money(r.total_cents),
                    r.status,
                    ts(r.created_at),
                ]
                for r in reservations
            ],
        ),
        # New API reservations continue after the seeded ones.
        (
            "SELECT setval('reservation_number_seq', "
            "COALESCE((SELECT max(substring(reservation_id FROM 4)::bigint) "
            "FROM reservations), 100000), true);"
        ),
        "COMMIT;",
        "ANALYZE;",
    ]
    return "\n".join(out) + "\n"


def main() -> None:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--hotels", type=int, default=DEV_HOTELS)
    p.add_argument("--reservations", type=int, default=DEV_RESERVATIONS)
    p.add_argument(
        "--full",
        action="store_true",
        help=f"use target sizes ({FULL_HOTELS}/{FULL_RESERVATIONS})",
    )
    p.add_argument("--out", type=Path, default=Path(__file__).with_name("seed.sql"))
    args = p.parse_args()
    if args.full:
        args.hotels, args.reservations = FULL_HOTELS, FULL_RESERVATIONS

    rng = random.Random(args.seed)
    hotels = generate_hotels(rng, args.hotels)
    rooms = generate_rooms(rng, hotels)
    reservations = generate_reservations(rng, rooms, args.reservations)
    check_demo_path(rooms)
    data = render_sql(args.seed, hotels, rooms, reservations).encode("utf-8")

    args.out.write_bytes(data)  # bytes -> identical LF output on every OS
    print(
        f"wrote {args.out} hotels={len(hotels)} rooms={len(rooms)} "
        f"reservations={len(reservations)} sha256[:16]={hashlib.sha256(data).hexdigest()[:16]}"
    )


if __name__ == "__main__":
    main()
