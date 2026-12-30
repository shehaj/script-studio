# KPI Studio

Company KPIs as Python formulas that people can change in the browser, without a redeploy.
Every formula has versions and an approval, and every recorded value says which formula and
which data produced it.

## Try the demo

    pip install -r requirements.txt
    streamlit run app.py

It uses made-up data and no login. Pick a demo user at the top right to see each role.

## Roles

| Role | Can do |
|---|---|
| viewer | see KPIs, reports and history |
| editor | also write formulas and record values |
| approver | also approve other people's formulas, and read the audit log |

Each person also has a list of tables. They only see formulas that use those tables.

## Where things are

| Path | What it does |
|---|---|
| `app.py`, `kpi_studio/screens.py` | the screens |
| `kpi_studio/service.py` | every action, with its rights check and audit line |
| `kpi_studio/access.py`, `access.demo.toml` | people, roles, tables and allowed columns |
| `kpi_studio/data.py` | reads business data, never writes |
| `kpi_studio/models.py`, `migrations/` | the app's own tables |
| `kpi_studio/sandbox.py`, `runner_service.py` | runs formulas in isolation |
| `kpi_studio/session.py`, `config.py` | login and settings |
| `monaco_editor/` | the code editor |

## Production

1. **Database.** Set the passwords in `deploy/database.sql` and run it as a PostgreSQL administrator.
   Give `kpi_reader` access to views with only the columns KPIs need.
2. **Files.** Create a `secrets` folder (never in Git), readable by the containers' users (10001 and
   10002) and otherwise only by the person who runs them:

   | File | Content |
   |---|---|
   | `app_database_url.txt` | `postgresql+psycopg://kpi_app:PASSWORD@HOST/kpi_studio` |
   | `data_database_url.txt` | `postgresql+psycopg://kpi_reader:PASSWORD@HOST/company_data` |
   | `migration_database_url.txt` | `postgresql+psycopg://kpi_owner:PASSWORD@HOST/kpi_studio` |
   | `runner_token.txt` | the output of `openssl rand -hex 32` |
   | `access.toml` | a copy of `access.demo.toml` with the real people and tables |
   | `login.toml` | see below |

3. **Login.** Register the app with the company's identity provider and write `login.toml`:

       [auth]
       redirect_uri = "https://kpi.company.example/oauth2callback"
       cookie_secret = "the output of openssl rand -hex 32"
       client_id = "..."
       client_secret = "..."
       server_metadata_url = "https://login.microsoftonline.com/TENANT_ID/v2.0/.well-known/openid-configuration"

   With Microsoft, use the company's own tenant ID, never `common`. Otherwise people from other
   organizations could sign in with an email address they made up.
4. **Start.**

       docker compose build
       docker compose run --rm migrate
       docker compose up -d

   The app listens on `127.0.0.1:8501`. Put the company's HTTPS proxy in front of it.

Changes to `access.toml` need a restart: `docker compose restart app`.

## Tests

    pip install -r requirements-dev.txt
    pytest

Set `TEST_POSTGRES` to also test on a throwaway PostgreSQL server (see `tests/test_postgres.py`).

## Known limits

- The runner container handles all formulas, each in a new process. For very sensitive data, run it
  with a stronger container runtime such as gVisor.
- Tables are limited to 500,000 rows. Use a database view to make bigger ones smaller.
- Values are stored as floating-point numbers, so don't use them for accounting to the cent.
- There is no scheduler yet: someone has to click to record a value.
- Get a security review before connecting sensitive data.
