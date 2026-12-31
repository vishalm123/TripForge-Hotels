-- Data validation for tripforge_hotels.
-- Run after seeding AND after load tests (it checks invariants the API must preserve).
--   docker compose -f docker-compose.dev.yml exec -T postgres \
--     psql -U hotels_svc -d tripforge_hotels -f /db/seed/validate.sql
-- Any failed check raises an exception -> psql exits non-zero (usable in CI).

\set ON_ERROR_STOP on

DO $$
DECLARE
    n BIGINT;
    missing TEXT;
BEGIN
    -- 1. Reference data and inventory present: the 5 shared cities, 25 rooms per hotel (D8)
    SELECT count(*) INTO n FROM locations WHERE city_code IN ('NYC', 'LAX', 'SFO', 'MIA', 'CHI');
    IF n <> 5 OR (SELECT count(*) FROM locations) <> 5 THEN
        RAISE EXCEPTION 'FAIL: locations must be exactly NYC, LAX, SFO, MIA, CHI';
    END IF;
    SELECT count(*) INTO n FROM hotels;
    IF n = 0 THEN RAISE EXCEPTION 'FAIL: hotels table is empty'; END IF;
    SELECT count(*) INTO n FROM hotels h
    WHERE (SELECT count(*) FROM rooms r WHERE r.hotel_id = h.hotel_id) <> 25;
    IF n > 0 THEN RAISE EXCEPTION 'FAIL: % hotels do not have exactly 25 rooms', n; END IF;

    -- 2. The double-booking guard still exists. If someone drops it in a later
    --    migration, check 3 might still pass on seed data but the API would be unsafe.
    SELECT count(*) INTO n
    FROM pg_constraint
    WHERE conrelid = 'reservations'::regclass AND contype = 'x' AND conname = 'reservations_no_overlap';
    IF n <> 1 THEN RAISE EXCEPTION 'FAIL: exclusion constraint reservations_no_overlap is missing'; END IF;

    -- 3. No overlapping CONFIRMED reservations for the same room.
    SELECT count(*) INTO n
    FROM reservations a
    JOIN reservations b
      ON a.room_id = b.room_id
     AND a.reservation_id < b.reservation_id
     AND daterange(a.check_in, a.check_out, '[)') && daterange(b.check_in, b.check_out, '[)')
    WHERE a.status = 'CONFIRMED' AND b.status = 'CONFIRMED';
    IF n > 0 THEN RAISE EXCEPTION 'FAIL: % pairs of overlapping CONFIRMED reservations', n; END IF;

    -- 4. Price = nights x nightly price (prices are static in the MVP)
    SELECT count(*) INTO n
    FROM reservations v JOIN rooms r USING (room_id)
    WHERE v.total_price_usd <> (v.check_out - v.check_in) * r.nightly_price_usd;
    IF n > 0 THEN RAISE EXCEPTION 'FAIL: % reservations have total_price_usd <> nights * nightly_price_usd', n; END IF;

    -- 5. Nobody booked a room that is too small (spans two tables, so no CHECK can enforce it)
    SELECT count(*) INTO n
    FROM reservations v JOIN rooms r USING (room_id)
    WHERE v.guests > r.max_guests;
    IF n > 0 THEN RAISE EXCEPTION 'FAIL: % reservations have more guests than the room allows', n; END IF;

    -- 6. Reservations made before check-in
    SELECT count(*) INTO n FROM reservations WHERE created_at >= check_in::timestamptz;
    IF n > 0 THEN RAISE EXCEPTION 'FAIL: % reservations created on/after check-in day', n; END IF;

    -- 7. Reservations stay inside the shared window (API-made ones must too)
    SELECT count(*) INTO n FROM reservations
    WHERE check_in < date '2027-03-01' OR check_out > date '2027-05-31';
    IF n > 0 THEN RAISE EXCEPTION 'FAIL: % reservations outside 2027-03-01..2027-05-31', n; END IF;

    -- 8. One price and one max_guests per (hotel, room type): the API groups by type
    SELECT count(*) INTO n
    FROM (SELECT 1 FROM rooms GROUP BY hotel_id, room_type
          HAVING count(DISTINCT nightly_price_usd) > 1 OR count(DISTINCT max_guests) > 1) s;
    IF n > 0 THEN RAISE EXCEPTION 'FAIL: % (hotel, room type) groups have mixed price or max_guests', n; END IF;

    -- 9. Coverage: every city has hotels, and every hotel has all four room types
    SELECT string_agg(l.city_code, ', ') INTO missing
    FROM locations l WHERE NOT EXISTS (SELECT 1 FROM hotels h WHERE h.city_code = l.city_code);
    IF missing IS NOT NULL THEN RAISE EXCEPTION 'FAIL: no hotels in %', missing; END IF;
    SELECT count(*) INTO n FROM hotels h
    WHERE (SELECT count(DISTINCT room_type) FROM rooms r WHERE r.hotel_id = h.hotel_id) <> 4;
    IF n > 0 THEN RAISE EXCEPTION 'FAIL: % hotels are missing a room type', n; END IF;

    -- 10. Demo path: >= 10 LAX hotels with a FAMILY or SUITE room free for the demo
    --     trip (2027-03-15 -> 2027-03-20). Same shape as the API's availability query.
    SELECT count(DISTINCT h.hotel_id) INTO n
    FROM hotels h JOIN rooms r USING (hotel_id)
    WHERE h.city_code = 'LAX' AND r.room_type IN ('FAMILY', 'SUITE')
      AND NOT EXISTS (
          SELECT 1 FROM reservations v
          WHERE v.room_id = r.room_id AND v.status = 'CONFIRMED'
            AND daterange(v.check_in, v.check_out, '[)') && daterange(date '2027-03-15', date '2027-03-20', '[)'));
    IF n < 10 THEN
        RAISE EXCEPTION 'FAIL: only % LAX hotels have a FAMILY/SUITE room free 2027-03-15..2027-03-20 (need >= 10)', n;
    END IF;

    -- 11. Prices plausible: in every hotel STANDARD < DOUBLE < FAMILY < SUITE
    SELECT count(*) INTO n
    FROM (SELECT min(nightly_price_usd) FILTER (WHERE room_type = 'STANDARD') AS standard,
                 min(nightly_price_usd) FILTER (WHERE room_type = 'DOUBLE')   AS dbl,
                 min(nightly_price_usd) FILTER (WHERE room_type = 'FAMILY')   AS family,
                 min(nightly_price_usd) FILTER (WHERE room_type = 'SUITE')    AS suite
          FROM rooms GROUP BY hotel_id) s
    WHERE NOT (standard < dbl AND dbl < family AND family < suite);
    IF n > 0 THEN RAISE EXCEPTION 'FAIL: % hotels break STANDARD < DOUBLE < FAMILY < SUITE prices', n; END IF;

    RAISE NOTICE 'All hotels data checks passed.';
END
$$;

-- Summary (informational)
SELECT
    (SELECT count(*) FROM locations)                                  AS locations,
    (SELECT count(*) FROM hotels)                                     AS hotels,
    (SELECT count(*) FROM hotels WHERE city_code = 'LAX')             AS lax_hotels,
    (SELECT count(*) FROM rooms)                                      AS rooms,
    (SELECT count(*) FROM reservations)                               AS reservations,
    (SELECT count(*) FROM reservations WHERE status = 'CANCELLED')    AS cancelled,
    (SELECT min(nightly_price_usd) FROM rooms)                        AS min_nightly,
    (SELECT max(nightly_price_usd) FROM rooms)                        AS max_nightly,
    (SELECT min(check_in) FROM reservations)                          AS first_check_in,
    (SELECT max(check_out) FROM reservations)                         AS last_check_out;
