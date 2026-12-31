-- migrate:up

-- btree_gist lets a GiST index handle plain "=" on TEXT (room_id), so one
-- exclusion constraint can combine "same room" (=) with "dates overlap" (&&).
-- It is a trusted extension (PG13+): the database owner may create it.
CREATE EXTENSION IF NOT EXISTS btree_gist;

-- Reference data -------------------------------------------------------------

CREATE TABLE locations (
    city_code  CHAR(3) PRIMARY KEY CHECK (city_code ~ '^[A-Z]{3}$'),  -- shared TripForge city code
    city_name  TEXT    NOT NULL UNIQUE
);

CREATE TABLE hotels (
    hotel_id      TEXT         PRIMARY KEY CHECK (hotel_id ~ '^HT-[0-9]+$'),
    city_code     CHAR(3)      NOT NULL REFERENCES locations (city_code),
    name          TEXT         NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
    rating        NUMERIC(2,1) NOT NULL CHECK (rating BETWEEN 1 AND 5),
    address       TEXT         NOT NULL CHECK (length(address) BETWEEN 1 AND 200),
    is_synthetic  BOOLEAN      NOT NULL DEFAULT TRUE CHECK (is_synthetic),

    -- Also the index for the main search (WHERE city_code = ?): city_code comes first.
    CONSTRAINT hotels_name_unique_per_city UNIQUE (city_code, name)
);

-- Inventory: one row = one physical, bookable room -----------------------------

CREATE TABLE rooms (
    room_id            TEXT          PRIMARY KEY CHECK (room_id ~ '^RM-[0-9]+$'),
    hotel_id           TEXT          NOT NULL REFERENCES hotels (hotel_id),
    room_number        TEXT          NOT NULL CHECK (length(room_number) BETWEEN 1 AND 10),
    room_type          TEXT          NOT NULL CHECK (room_type IN ('STANDARD', 'DOUBLE', 'FAMILY', 'SUITE')),
    -- Price and max_guests are the same for all rooms of one type in one hotel,
    -- because the API shows one price per type. db/seed/validate.sql checks this.
    max_guests         SMALLINT      NOT NULL CHECK (max_guests BETWEEN 1 AND 10),
    nightly_price_usd  NUMERIC(10,2) NOT NULL CHECK (nightly_price_usd > 0),
    is_synthetic       BOOLEAN       NOT NULL DEFAULT TRUE CHECK (is_synthetic),

    CONSTRAINT rooms_number_unique_per_hotel UNIQUE (hotel_id, room_number)
);

-- Rooms of one hotel, grouped or filtered by type.
CREATE INDEX rooms_hotel_type_idx ON rooms (hotel_id, room_type);

-- Simulated reservations ------------------------------------------------------

CREATE SEQUENCE reservation_number_seq START 100000;

CREATE TABLE reservations (
    reservation_id   TEXT          PRIMARY KEY DEFAULT ('HR-' || nextval('reservation_number_seq'))
                                   CHECK (reservation_id ~ '^HR-[0-9]+$'),
    room_id          TEXT          NOT NULL REFERENCES rooms (room_id),
    check_in         DATE          NOT NULL,
    check_out        DATE          NOT NULL,   -- exclusive: the room is free again on this day
    guest_name       TEXT          NOT NULL CHECK (length(guest_name) BETWEEN 1 AND 100),
    guests           SMALLINT      NOT NULL CHECK (guests BETWEEN 1 AND 10),  -- <= rooms.max_guests: checked by the service
    total_price_usd  NUMERIC(10,2) NOT NULL CHECK (total_price_usd >= 0),
    status           TEXT          NOT NULL DEFAULT 'CONFIRMED' CHECK (status IN ('CONFIRMED', 'CANCELLED')),
    created_at       TIMESTAMPTZ   NOT NULL DEFAULT now(),
    is_synthetic     BOOLEAN       NOT NULL DEFAULT TRUE CHECK (is_synthetic),

    -- DATE - DATE = integer nights. 1..30 nights, same limit as car rentals.
    CONSTRAINT reservations_length_1_to_30_nights CHECK (check_out - check_in BETWEEN 1 AND 30),

    -- The double-booking guard. Two CONFIRMED rows for the same room whose
    -- half-open ranges [check_in, check_out) overlap are rejected by the database,
    -- even when two transactions insert at the same moment.
    -- Error: SQLSTATE 23P01 (exclusion_violation) -> the service tries another room.
    -- '[)' means a check-out on the 10th and a new check-in on the 10th do NOT overlap.
    -- CANCELLED rows are ignored (partial constraint), so they never block a room.
    -- The GiST index behind this constraint also serves the availability query
    -- (NOT EXISTS an overlapping CONFIRMED reservation for this room).
    CONSTRAINT reservations_no_overlap EXCLUDE USING gist (
        room_id WITH =,
        daterange(check_in, check_out, '[)') WITH &&
    ) WHERE (status = 'CONFIRMED')
);

ALTER SEQUENCE reservation_number_seq OWNED BY reservations.reservation_id;

-- migrate:down

DROP TABLE reservations;
DROP TABLE rooms;
DROP TABLE hotels;
DROP TABLE locations;
DROP EXTENSION IF EXISTS btree_gist;
