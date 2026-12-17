# Food Donor Matcher AI

**Share Food. Spread Hope.**

A responsive Flask + MongoDB Atlas application that connects food donors, NGOs and volunteers. It includes a role-based donation and delivery workflow, an explainable matching algorithm, database-backed impact reporting, locally stored documentary-style food and community photography, and food-safety guidance. The existing SQLite database is preserved as an untouched legacy data file.

## What works

- Donor, NGO and volunteer registration with role-specific fields and Werkzeug password hashing. Login redirects by the database-stored role; each dashboard, navigation menu and dashboard route is restricted to that role.
- Donors can publish, review and cancel available food donations. Optional photos are limited to PNG/JPG/JPEG/WEBP and 5 MB.
- NGOs can post dated food needs; donors can browse open requests and prefill a donation from a request.
- New donations are scored against registered NGO records and the recommendations are saved to MongoDB Atlas.
- NGOs can review score explanations and accept or decline their own recommendations.
- Accepted donations create volunteer tasks. Volunteers can claim one task and progress it through pickup, delivered and completed.
- Participants can follow a donation timeline; analytics and charts read live database aggregates.
- The NGO network map shows available food, donors and NGOs with shared coordinates; nearby search uses MongoDB geospatial queries.
- Administrators review recent accounts, donations and feedback from a protected dashboard. Public registration cannot create administrator accounts.
- Contact/feedback submission and general food-category safety guidance are available.
- Dashboards refresh their database status every 15 seconds while the page is visible.
- Photo cards use local JPEG assets, descriptive alt text, lazy loading and local fallbacks. Photography is illustrative stock imagery, not documentation of this project’s actual operations.

## Matching logic

The matching engine calculates a weighted score between 0 and 100:

| Signal | Weight | Scoring |
|---|---:|---|
| Food category compatibility | 30% | Full credit when the NGO accepts the category or `all`; otherwise no category credit |
| Quantity fit | 25% | Compares donation amount with the NGO's stated requirement and capacity |
| Geographic proximity | 20% | Haversine distance; score decreases linearly to zero at 100 km |
| Remaining freshness window | 15% | More time until the entered expiry (up to 48 hours) scores higher |
| Delivery availability | 10% | Checks whether at least one volunteer is currently free; status is disclosed in the reasons |

Recommendations are sorted by score and then distance. Missing coordinates receive a neutral distance score and are disclosed in the explanation. Scores prioritize review; they do not establish food safety. Food must be checked and handled under applicable local rules.

## Requirements

- Windows 10/11
- Python 3.10+ recommended
- VS Code with the Python extension
- A MongoDB Atlas cluster and a database user with permission to create collections and indexes
- Internet access for Atlas, browser fonts, Leaflet/OpenStreetMap map tiles and Chart.js

## Run in VS Code with Windows PowerShell

Open this folder in VS Code, then open **Terminal → New Terminal** (PowerShell).

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
pip install -r requirements-dev.txt
python -m flask --app app init-db
python -m flask --app app run --debug
```

Configure the root `.env` file with your Atlas URI and a strong Flask secret before starting:

```dotenv
MONGODB_URI=mongodb+srv://<database-user>:<password>@<cluster-host>/?retryWrites=true&w=majority
MONGODB_DB_NAME=food_donor_matcher
SECRET_KEY=<long-random-secret>
```

Replace the placeholders with values from your own Atlas project. Do not commit `.env` or paste its contents into source code. Add your development IP address to the Atlas network access list and grant the database user read/write access. `MONGODB_DB_NAME` is optional; the default is `food_donor_matcher`.

Open <http://127.0.0.1:5000>. The first application connection creates validated collections and indexes in Atlas; `init-db` can be run again safely. If Atlas is unavailable, the application reports a service error rather than writing to SQLite.

The original `database\food_donor_matcher.sqlite3` and its records are not deleted, changed, read, or migrated by this implementation. New app activity uses MongoDB Atlas. Existing SQLite records will not appear in the app unless you explicitly approve a separate migration.

If PowerShell blocks activation, allow it for the current terminal only:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

### Optional demo data

Seed one donor, one NGO, one volunteer and a sample donation in MongoDB Atlas. This command does not overwrite a database that already contains users.

```powershell
python -m flask --app app seed-demo
```

Demo credentials for each role:

- Donor: `donor@example.com`
- NGO: `ngo@example.com`
- Volunteer: `volunteer@example.com`
- Password for all: `DemoPass123!`

## Verify the main workflow

Run the focused integration tests from the activated virtual environment:

```powershell
python -m unittest discover -s tests -v
```

The tests use an isolated in-memory MongoDB-compatible database and cover demo login, matching, NGO acceptance, volunteer claiming, delivery status transitions, tracking, analytics, finite quantity validation, admin access and database-unavailable responses.

For a manual lecturer demo:

1. Seed data and sign in as the donor. Review the existing sample donation or add a new one with a future expiry time.
2. Sign out, sign in as the NGO, open **Smart matching**, review the explanation and accept a recommendation. NGOs can also post dated food needs from the network page.
3. Sign out, sign in as the volunteer, accept the task and advance it through **Picked up → Delivered → Completed**.
4. Open **Track donation** using the donation ID, then **Impact analytics** to see database values update.

Create the first administrator interactively; the password prompt is hidden and the public registration endpoint cannot create admin accounts:

```powershell
python -m flask --app app create-admin
```

Use a separate Atlas database for disposable demonstrations or tests. No command in this project automatically deletes data or migrates SQLite records.

## Project layout

```text
app.py                    Flask app factory, page routes and JSON API
config.py                 Application and session configuration
database\db.py            SQLite schema and connection helpers
database\mongo.py         Atlas connection, validators, indexes and ID sequences
ai\matching_engine.py     Transparent matching score and distance logic
routes\auth.py            Registration, login and logout
seed.py                   Optional demonstration records
templates\index.html      Responsive page views
static\css\app.css        Shared visual system and responsive layout
static\js\app.js          API-connected interactions and charts
static\images\            Locally stored licensed photography
tests\test_workflow.py    Focused MongoDB-backed Flask workflow tests
```

## Security and project limitations

- Set a strong, persistent `SECRET_KEY` in `.env` before deployment. If unset, the app generates an ephemeral random development key and sessions will expire when the process restarts.
- Passwords are stored as salted Werkzeug hashes, never as plaintext.
- Keep Atlas credentials in `.env`, restrict the Atlas network access list, and use HTTPS, CSRF protection, rate limiting, email verification and managed secrets before public deployment.
- Admin accounts are created through the interactive `create-admin` CLI command; never add public admin registration.
- Food safety output is general educational guidance, not inspection, certification or a guarantee. Donors and receiving organizations must comply with local requirements.
- The NGO dashboard uses Leaflet/OpenStreetMap for an interactive map of shared pickup pins; Google Maps is not configured and no Google API key is required.

## Photography sources

The local photos are illustrative stock images. They are cropped for responsive cards and retained locally so gallery rendering does not depend on third-party image hosts.

| Files | Source | License |
|---|---|---|
| `fresh-produce.jpg`, `prepared-meals.jpg`, `vegetable-bowl.jpg`, `food-preparation.jpg` | [Unsplash](https://unsplash.com/) — photo IDs `1498837167922-ddd27525d352`, `1504674900247-0877df9cc836`, `1512621776951-a57141f2eefd`, `1547592180-85f173990554` | [Unsplash License](https://unsplash.com/license) |
| `food-volunteers-1.jpg` through `food-volunteers-4.jpg` | [Pexels](https://www.pexels.com/) — photo IDs `6646917`–`6646920` | [Pexels License](https://www.pexels.com/license/) |
