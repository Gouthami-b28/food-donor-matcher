# Food Donor Matcher AI

**Share Food. Spread Hope.**

A responsive Flask + MongoDB application that connects food donors directly with NGOs. It includes role-based donation and acceptance workflows, private connection details, database-backed notifications and impact reporting, locally stored community photography, and food-safety guidance. The existing SQLite database file is preserved as legacy data.

## What works

- Donor and NGO registration with role-specific profiles, required contact information and Werkzeug password hashing. Public registration accepts only these two roles; each dashboard and route is restricted by role.
- Donors can publish, review and cancel available food donations. Optional photos are limited to PNG/JPG/JPEG/WEBP and 5 MB.
- NGOs can post dated food needs; donors can browse open requests and prefill a donation from a request.
- New donations are scored against registered NGO records and recommendations are saved to MongoDB.
- NGOs select a 15, 30, 45, 60 or 120 minute pickup window when accepting a donation. The reservation deadline is stored in MongoDB and shown as a shared countdown on both dashboards.
- Atomic reservation updates prevent two NGOs from accepting the same donation. A server-side worker checks expired deadlines every five seconds, releases food back to the available list, notifies both parties and preserves each attempt in the existing `deliveries.reservation_history` field.
- Only the NGO holding the active reservation can confirm collection, and only before its deadline. Collection time is recorded; expired food can be reserved by another NGO with a new pickup window.
- Private phone, email and NGO address details are returned only to connected accounts. Both dashboards show current reservation state, deadline and collection details.
- Participants can follow a donation timeline; unread notifications and analytics read the live database.
- The NGO network map shows available food, donors and NGOs with shared coordinates; nearby search uses MongoDB geospatial queries.
- Administrators review recent accounts, donations and feedback from a protected dashboard. Public registration cannot create administrator accounts.
- Contact/feedback submission and general food-category safety guidance are available.
- Dashboards refresh their database status every 15 seconds while the page is visible.
- Photo cards use local JPEG assets, descriptive alt text, lazy loading and local fallbacks. Photography is illustrative stock imagery, not documentation of this project’s actual operations.

## Matching logic

The matching engine calculates a weighted score between 0 and 100:

| Signal | Weight | Scoring |
|---|---:|---|
| Food category compatibility | 35% | Full credit when the NGO accepts the category or `all`; otherwise no category credit |
| Quantity fit | 25% | Compares donation amount with the NGO's stated requirement and capacity |
| Geographic proximity | 20% | Haversine distance; score decreases linearly to zero at 100 km |
| Remaining freshness window | 20% | More time until the entered expiry (up to 48 hours) scores higher |

Recommendations are sorted by score and then distance. Missing coordinates receive a neutral distance score and are disclosed in the explanation. Scores prioritize review; they do not establish food safety. Food must be checked and handled under applicable local rules.

## Requirements

- Windows 10/11
- Python 3.10+ recommended
- VS Code with the Python extension
- A MongoDB Atlas cluster, or local MongoDB configured as a replica set (transactions are used by multi-document workflows)
- Keep sufficient free disk space for MongoDB to write reservations, notifications and indexes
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

Configure the root `.env` file with your MongoDB URI and a strong Flask secret before starting. For local MongoDB:

```dotenv
MONGODB_URI=mongodb://127.0.0.1:27017/food_donor_matcher?replicaSet=rs0
MONGODB_DB_NAME=food_donor_matcher
SECRET_KEY=<long-random-secret>
```

For Atlas, use the URI from your own Atlas project:

```dotenv
MONGODB_URI=mongodb+srv://<database-user>:<password>@<cluster-host>/?retryWrites=true&w=majority
MONGODB_DB_NAME=food_donor_matcher
SECRET_KEY=<long-random-secret>
```

Replace the placeholders with values from your own Atlas project. Do not commit `.env` or paste its contents into source code. Add your development IP address to the Atlas network access list and grant the database user read/write access plus permission to modify collection validators for the one-time schema update. `MONGODB_DB_NAME` is optional; the default is `food_donor_matcher`.

The app uses MongoDB multi-document transactions for account registration and other workflows. A standalone local `mongod` does not support transactions. To use a local server, add this top-level section to the `mongod.cfg` used by the MongoDB Windows service, preserving the existing `storage.dbPath`:

```yaml
replication:
  replSetName: rs0
```

Restart the MongoDB service from an elevated PowerShell, then initialize the single-node replica set once:

```powershell
Restart-Service MongoDB
.\.venv\Scripts\python.exe -c "from pymongo import MongoClient; client = MongoClient('mongodb://127.0.0.1:27017/?directConnection=true'); print(client.admin.command('replSetInitiate', {'_id': 'rs0', 'members': [{'_id': 0, 'host': 'localhost:27017'}]})); client.close()"
```

This keeps MongoDB's existing data directory; it does not migrate or delete application records. After initialization, the app URI can use `replicaSet=rs0` as shown above.

Open <http://127.0.0.1:5000>. The first application connection creates validated collections and indexes in the configured MongoDB database; `init-db` can be run again safely. If MongoDB is unavailable, the application reports a service error rather than writing to SQLite.

The original `database\food_donor_matcher.sqlite3` and its records are not deleted, changed, or migrated. New app activity uses the configured MongoDB database. Existing SQLite records will not appear in the app unless you explicitly approve a separate migration.

If PowerShell blocks activation, allow it for the current terminal only:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

### Optional demo data

Seed one donor, one NGO and a sample donation in the configured MongoDB database. This command does not overwrite a database that already contains users.

```powershell
python -m flask --app app seed-demo
```

Demo credentials:

- Donor: `donor@example.com`
- NGO: `ngo@example.com`
- Password for all: `DemoPass123!`

## Verify the main workflow

Run the focused integration tests from the activated virtual environment:

```powershell
python -m unittest discover -s tests -v
```

The tests use an isolated in-memory MongoDB-compatible database and cover donor/NGO registration and login, pickup deadlines, on-time collection, automatic expiry and reallocation, reservation history, concurrent acceptance, contact privacy, notifications, tracking, analytics, validation, admin access and database-unavailable responses.

For a manual lecturer demo:

1. Seed data and sign in as the donor. Review the existing sample donation or add a new one with a future expiry time.
2. Sign out, sign in as the NGO, review available donations and accept one. The connection and private contact details are created for both accounts.
3. Check notifications and the donor/NGO connection panels. The NGO can confirm collection before its selected deadline.
4. Open **Track donation** using the donation ID, then **Impact analytics** to see the status update.
5. To demonstrate reallocation, reserve a separate test donation with one NGO, wait for its deadline to pass, and confirm that another NGO can reserve it.

When an NGO accepts food, choose its expected pickup window in the popup. The server stores the exact deadline; if it passes without collection, the donation automatically returns to available for other NGOs. This continues after browser refreshes and is recovered when Flask starts again.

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
