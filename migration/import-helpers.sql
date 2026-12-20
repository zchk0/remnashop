CREATE FUNCTION pg_temp.require(ok boolean, reason text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF ok IS NOT TRUE THEN RAISE EXCEPTION 'rehearsal: %', reason; END IF;
END $$;

-- Insert once, compare both directions on every pass. A conflicting value aborts the transaction.
CREATE FUNCTION pg_temp.apply_rows(staged regclass, dest regclass) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
    cols text;
    matches boolean;
    seq regclass;
    next_id bigint;
BEGIN
    SELECT string_agg(quote_ident(attname), ', ' ORDER BY attnum) INTO cols
    FROM pg_attribute WHERE attrelid = staged AND attnum > 0 AND NOT attisdropped;
    EXECUTE format('INSERT INTO %s (%s) SELECT %s FROM %s ON CONFLICT DO NOTHING',
                   dest, cols, cols, staged);
    EXECUTE format('SELECT NOT EXISTS (
        (SELECT %1$s FROM %2$s EXCEPT ALL SELECT %1$s FROM %3$s) UNION ALL
        (SELECT %1$s FROM %3$s EXCEPT ALL SELECT %1$s FROM %2$s))', cols, staged, dest)
    INTO matches;
    PERFORM pg_temp.require(matches, 'row mismatch in ' || dest::text);
    IF EXISTS (SELECT FROM pg_attribute WHERE attrelid = dest AND attname = 'id') THEN
        seq := pg_get_serial_sequence(dest::text, 'id');
        IF seq IS NOT NULL THEN
            EXECUTE format('SELECT max(id)::bigint + 1 FROM %s', dest) INTO next_id;
            IF next_id IS NOT NULL AND coalesce(pg_sequence_last_value(seq), 0) < next_id THEN
                EXECUTE format('ALTER SEQUENCE %s RESTART WITH %s', seq, next_id);
            END IF;
        END IF;
    END IF;
END $$;
