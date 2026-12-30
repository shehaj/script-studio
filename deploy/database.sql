-- One-time setup, run by a PostgreSQL administrator. Replace the three passwords, and adjust the
-- last part to the company's own business tables.
--
-- kpi_owner   creates the app's tables (migrations only)
-- kpi_app     used by the app: can read and add rows, but never change or delete them
-- kpi_reader  used by the app to read business data, and nothing else

CREATE ROLE kpi_owner LOGIN PASSWORD 'CHANGE_ME_1';
CREATE ROLE kpi_app LOGIN PASSWORD 'CHANGE_ME_2';
CREATE ROLE kpi_reader LOGIN PASSWORD 'CHANGE_ME_3';

CREATE DATABASE kpi_studio OWNER kpi_owner;
REVOKE ALL ON DATABASE kpi_studio FROM PUBLIC;
GRANT CONNECT ON DATABASE kpi_studio TO kpi_app;

\connect kpi_studio
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO kpi_owner;
GRANT USAGE ON SCHEMA public TO kpi_app;
ALTER DEFAULT PRIVILEGES FOR ROLE kpi_owner IN SCHEMA public GRANT SELECT, INSERT ON TABLES TO kpi_app;
ALTER DEFAULT PRIVILEGES FOR ROLE kpi_owner IN SCHEMA public GRANT USAGE ON SEQUENCES TO kpi_app;

-- Business data, in its own database. Best: give the reader a few views with only the columns
-- KPIs need, instead of the real tables. Example:
--   \connect company_data
--   GRANT CONNECT ON DATABASE company_data TO kpi_reader;
--   GRANT USAGE ON SCHEMA reporting TO kpi_reader;
--   GRANT SELECT ON reporting.sales, reporting.customers TO kpi_reader;
--   ALTER ROLE kpi_reader SET default_transaction_read_only = on;
