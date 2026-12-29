SELECT format('%s = { rows = %s, bytes = %s }', oid::regclass, rows, greatest(pg_table_size(oid) / rows, 1))
FROM pg_class, greatest(reltuples::bigint, 1) AS rows
WHERE relkind = 'r' AND relnamespace NOT IN ('pg_catalog'::regnamespace, 'information_schema'::regnamespace);
