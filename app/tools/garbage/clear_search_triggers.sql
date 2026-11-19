DO $$
DECLARE r RECORD;
BEGIN
    FOR r IN SELECT tgname, tgrelid::regclass::text AS tbl
             FROM pg_trigger
             WHERE tgname LIKE 'sc_trg_refresh_%'
    LOOP
        EXECUTE format('DROP TRIGGER IF EXISTS %I ON %s', r.tgname, r.tbl);
    END LOOP;
    FOR r IN SELECT proname FROM pg_proc
             WHERE proname LIKE 'sc_refresh_from_%'
                OR proname = 'refresh_items_search_content'
    LOOP
        EXECUTE format('DROP FUNCTION IF EXISTS %I() CASCADE', r.proname);
    END LOOP;
END $$;