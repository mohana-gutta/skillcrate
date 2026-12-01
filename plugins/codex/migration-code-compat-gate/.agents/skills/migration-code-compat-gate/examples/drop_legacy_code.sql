-- Example migration: removes a column and a table.
-- Try: python3 scripts/mcg.py check --repo <your-repo> --migrations examples/drop_legacy_code.sql --deployed-ref <release-tag>
ALTER TABLE public.orders DROP COLUMN legacy_code;
ALTER TABLE orders ALTER COLUMN status SET NOT NULL;
DROP TABLE IF EXISTS old_invoices CASCADE;
