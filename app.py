import os
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import Flask, abort, jsonify, redirect, render_template, request, session
from werkzeug.utils import secure_filename

from ai.matching_engine import rank_ngos
from config import Config
from database.db import get_db, init_db
from routes.auth import auth


ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_object(Config)
    if test_config:
        app.config.update(test_config)
    app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
    app.register_blueprint(auth)

    @app.cli.command("init-db")
    def init_database_command():
        init_db()
        print("Database tables are ready.")

    @app.cli.command("seed-demo")
    def seed_demo_command():
        from seed import seed_demo
        init_db()
        seed_demo()
        print("Demo accounts and sample donation added.")

    with app.app_context():
        init_db()

    def current_user():
        user_id = session.get("user_id")
        if not user_id:
            return None
        with get_db() as db:
            row = db.execute("SELECT id,name,email,role,phone FROM users WHERE id=?", (user_id,)).fetchone()
            return dict(row) if row else None

    def require_user(*roles):
        def decorator(function):
            @wraps(function)
            def wrapped(*args, **kwargs):
                user = current_user()
                if not user:
                    return jsonify(error="Please sign in to continue."), 401
                if roles and user["role"] not in roles:
                    return jsonify(error="Your account role cannot perform this action."), 403
                return function(user, *args, **kwargs)
            return wrapped
        return decorator

    @app.get("/")
    def home():
        user = current_user()
        if user:
            return redirect(f"/{user['role']}")
        return render_template("index.html", page="home", user=None)

    @app.get("/<page>")
    def pages(page):
        allowed = {"login", "signup", "donor", "ngo", "volunteer", "matching", "tracking", "analytics", "about", "contact", "safety", "profile"}
        if page not in allowed:
            abort(404)
        user = current_user()
        if page in {"login", "signup"} and user:
            return redirect(f"/{user['role']}")
        if page in {"donor", "ngo", "volunteer", "tracking", "matching", "profile"}:
            if not user:
                return redirect("/login")
            page_roles = {
                "donor": {"donor"},
                "ngo": {"ngo"},
                "volunteer": {"volunteer"},
                "matching": {"donor", "ngo"},
                "tracking": {"donor", "ngo", "volunteer"},
                "profile": {"donor", "ngo", "volunteer"},
            }
            if user["role"] not in page_roles[page]:
                return redirect(f"/{user['role']}")
        return render_template("index.html", page=page, user=user)

    @app.get("/api/me")
    def me():
        user = current_user()
        return jsonify(user=user)

    @app.get("/api/featured")
    def featured_donations():
        with get_db() as db:
            rows = db.execute(
                """SELECT id,food_name,category,quantity,unit,expires_at
                   FROM food_donations WHERE status='available'
                   AND datetime(expires_at) > CURRENT_TIMESTAMP
                   ORDER BY expires_at ASC LIMIT 3"""
            ).fetchall()
        return jsonify(donations=[dict(row) for row in rows])

    @app.post("/api/donations")
    @require_user("donor")
    def create_donation(user):
        data = request.form if request.files else (request.get_json(silent=True) or {})
        required = ("food_name", "category", "quantity", "unit", "prepared_at", "expires_at", "pickup_address")
        if any(not str(data.get(field, "")).strip() for field in required):
            return jsonify(error="Complete all required donation fields."), 400
        if str(data.get("category", "")).lower() not in {"produce", "dairy", "prepared", "bakery", "canned", "grains"}:
            return jsonify(error="Choose a supported food category."), 400
        try:
            quantity = float(data["quantity"])
            if quantity <= 0:
                raise ValueError()
        except (ValueError, TypeError):
            return jsonify(error="Quantity must be a positive number."), 400
        try:
            prepared_at = _parse_datetime(data["prepared_at"])
            expires_at = _parse_datetime(data["expires_at"])
            if expires_at <= prepared_at or expires_at <= datetime.now(timezone.utc):
                raise ValueError()
        except (ValueError, TypeError):
            return jsonify(error="Expiry must be a future time after the preparation time."), 400
        latitude = _number(data.get("latitude"))
        longitude = _number(data.get("longitude"))
        if (latitude is not None and not -90 <= latitude <= 90) or (longitude is not None and not -180 <= longitude <= 180):
            return jsonify(error="Enter valid latitude and longitude coordinates."), 400
        if (latitude is None) != (longitude is None):
            return jsonify(error="Provide both latitude and longitude, or leave both blank."), 400
        image_name = ""
        image = request.files.get("image")
        if image and image.filename:
            filename = secure_filename(image.filename)
            if "." not in filename or filename.rsplit(".", 1)[1].lower() not in ALLOWED_IMAGE_EXTENSIONS:
                return jsonify(error="Upload a PNG, JPG, JPEG, or WEBP image."), 400
            image_name = f"{user['id']}_{filename}"
            os.makedirs(app.config.get("UPLOAD_FOLDER", os.path.join(app.root_path, "static", "uploads")), exist_ok=True)
            image.save(os.path.join(app.config.get("UPLOAD_FOLDER", os.path.join(app.root_path, "static", "uploads")), image_name))
        with get_db() as db:
            donor = db.execute("SELECT latitude,longitude FROM donors WHERE user_id=?", (user["id"],)).fetchone()
            cursor = db.execute(
                """INSERT INTO food_donations
                   (donor_id,food_name,category,quantity,unit,prepared_at,expires_at,pickup_address,latitude,longitude,image_name,notes)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (user["id"], str(data["food_name"]).strip(), str(data["category"]).strip().lower(), quantity,
                 str(data["unit"]).strip(), prepared_at.isoformat(), expires_at.isoformat(),
                 str(data["pickup_address"]).strip(), latitude if latitude is not None else (donor["latitude"] if donor else None),
                 longitude if longitude is not None else (donor["longitude"] if donor else None), image_name,
                 str(data.get("notes", "")).strip()),
            )
            donation_id = cursor.lastrowid
            donation = db.execute("SELECT * FROM food_donations WHERE id=?", (donation_id,)).fetchone()
            ngos = db.execute(
                """SELECT n.*,u.name,u.email,u.phone,
                   CASE WHEN EXISTS(SELECT 1 FROM volunteers v WHERE v.available=1) THEN 1 ELSE 0 END AS delivery_available
                   FROM ngos n JOIN users u ON u.id=n.user_id"""
            ).fetchall()
            recommendations = rank_ngos(donation, ngos)
            for match in recommendations:
                db.execute(
                    "INSERT OR REPLACE INTO matches(donation_id,ngo_id,score,reasons,status) VALUES(?,?,?,?, 'recommended')",
                    (donation_id, match["user_id"], match["score"], " | ".join(match["reasons"])),
                )
        return jsonify(donation_id=donation_id, recommendations=recommendations), 201

    @app.get("/api/donations")
    @require_user("donor", "ngo", "volunteer")
    def list_donations(user):
        status = request.args.get("status", "")
        query = """SELECT d.*,u.name AS donor_name FROM food_donations d
                   JOIN users u ON u.id=d.donor_id WHERE d.status != 'cancelled'"""
        params = []
        if user and user["role"] == "donor":
            query += " AND d.donor_id=?"
            params.append(user["id"])
        elif user and user["role"] == "ngo":
            query += """ AND ((d.status='available' AND datetime(d.expires_at)>CURRENT_TIMESTAMP) OR EXISTS (
                         SELECT 1 FROM deliveries x WHERE x.donation_id=d.id AND x.ngo_id=?))"""
            params.append(user["id"])
        elif user and user["role"] == "volunteer":
            query += """ AND ((d.status='accepted' AND datetime(d.expires_at)>CURRENT_TIMESTAMP) OR EXISTS (
                         SELECT 1 FROM deliveries x WHERE x.donation_id=d.id AND x.volunteer_id=?))"""
            params.append(user["id"])
        if status:
            query += " AND d.status=?"
            params.append(status)
        query += " ORDER BY d.created_at DESC"
        with get_db() as db:
            rows = db.execute(query, params).fetchall()
        return jsonify(donations=[dict(row) for row in rows])

    @app.get("/api/locations")
    @require_user("ngo")
    def network_locations(user):
        with get_db() as db:
            rows = db.execute(
                """SELECT d.id,d.food_name,d.category,d.latitude,d.longitude,d.pickup_address
                   FROM food_donations d WHERE d.status='available'
                   AND d.latitude IS NOT NULL AND d.longitude IS NOT NULL"""
            ).fetchall()
        return jsonify(locations=[dict(row) for row in rows])

    @app.get("/api/requests")
    @require_user("donor", "ngo")
    def list_food_requests(user):
        query = """SELECT r.*,u.name AS ngo_name FROM ngo_requests r
                   JOIN users u ON u.id=r.ngo_id"""
        params = ()
        if user["role"] == "donor":
            query += " WHERE r.status='open'"
        else:
            query += " WHERE r.ngo_id=?"
            params = (user["id"],)
        query += " ORDER BY r.created_at DESC"
        with get_db() as db:
            rows = db.execute(query, params).fetchall()
        return jsonify(requests=[dict(row) for row in rows])

    @app.post("/api/requests")
    @require_user("ngo")
    def create_food_request(user):
        data = request.get_json(silent=True) or request.form
        category = str(data.get("category", "")).lower().strip()
        unit = str(data.get("unit", "")).strip()
        needed_by = str(data.get("needed_by", "")).strip()
        if category not in {"produce", "dairy", "prepared", "bakery", "canned", "grains"} or not unit or not needed_by:
            return jsonify(error="Choose a food category, quantity unit and needed-by time."), 400
        try:
            quantity = float(data.get("quantity"))
            needed_datetime = _parse_datetime(needed_by)
            if quantity <= 0 or needed_datetime <= datetime.now(timezone.utc):
                raise ValueError()
        except (ValueError, TypeError):
            return jsonify(error="Quantity must be positive and needed-by time must be in the future."), 400
        with get_db() as db:
            cursor = db.execute(
                """INSERT INTO ngo_requests(ngo_id,category,quantity,unit,needed_by,notes)
                   VALUES(?,?,?,?,?,?)""",
                (user["id"], category, quantity, unit, needed_datetime.isoformat(), str(data.get("notes", "")).strip()),
            )
        return jsonify(request_id=cursor.lastrowid, message="Food request posted to donors."), 201

    @app.delete("/api/donations/<int:donation_id>")
    @require_user("donor")
    def cancel_donation(user, donation_id):
        with get_db() as db:
            row = db.execute(
                "SELECT status FROM food_donations WHERE id=? AND donor_id=?",
                (donation_id, user["id"]),
            ).fetchone()
            if not row:
                return jsonify(error="Donation not found."), 404
            if row["status"] != "available":
                return jsonify(error="Only available donations can be cancelled."), 409
            db.execute("UPDATE food_donations SET status='cancelled' WHERE id=?", (donation_id,))
        return jsonify(message="Donation cancelled.")

    @app.get("/api/matches")
    @require_user("donor", "ngo")
    def list_matches(user):
        if user["role"] == "ngo":
            where, params = "m.ngo_id=?", [user["id"]]
        else:
            where, params = "d.donor_id=?", [user["id"]]
        with get_db() as db:
            matches = db.execute(
                f"""SELECT m.*,d.food_name,d.category,d.quantity,d.unit,d.expires_at,d.pickup_address,
                           donor.name AS donor_name,donor.email AS donor_email,donor.phone AS donor_phone,
                           ngo.name AS ngo_name,ngo.email AS ngo_email
                    FROM matches m JOIN food_donations d ON d.id=m.donation_id
                    JOIN users donor ON donor.id=d.donor_id JOIN users ngo ON ngo.id=m.ngo_id
                    WHERE {where} AND (m.status!='recommended' OR datetime(d.expires_at)>CURRENT_TIMESTAMP)
                    ORDER BY m.score DESC""", params
            ).fetchall()
        return jsonify(matches=[dict(row) for row in matches])

    @app.post("/api/matches/<int:match_id>/<action>")
    @require_user("ngo")
    def decide_match(user, match_id, action):
        if action not in {"accept", "reject"}:
            return jsonify(error="Action must be accept or reject."), 400
        with get_db() as db:
            match = db.execute(
                """SELECT m.*,d.status AS donation_status,d.expires_at FROM matches m
                   JOIN food_donations d ON d.id=m.donation_id
                   WHERE m.id=? AND m.ngo_id=?""", (match_id, user["id"])
            ).fetchone()
            if not match:
                return jsonify(error="Match not found."), 404
            if match["status"] != "recommended" or match["donation_status"] != "available":
                return jsonify(error="This donation is no longer available for a decision."), 409
            if _parse_datetime(match["expires_at"]) <= datetime.now(timezone.utc):
                return jsonify(error="This donation has expired and cannot be accepted."), 409
            if action == "reject":
                db.execute("UPDATE matches SET status='rejected' WHERE id=?", (match_id,))
                return jsonify(message="Recommendation declined.")
            db.execute("UPDATE matches SET status='accepted' WHERE id=?", (match_id,))
            db.execute("UPDATE food_donations SET status='accepted' WHERE id=?", (match["donation_id"],))
            db.execute(
                "INSERT INTO deliveries(donation_id,ngo_id) VALUES(?,?)",
                (match["donation_id"], user["id"]),
            )
        return jsonify(message="Donation accepted. It is now available for volunteer pickup.")

    @app.get("/api/deliveries")
    @require_user("ngo", "volunteer", "donor")
    def list_deliveries(user):
        clause, values = {
            "ngo": ("x.ngo_id=?", [user["id"]]),
            "volunteer": ("(x.volunteer_id=? OR x.volunteer_id IS NULL)", [user["id"]]),
            "donor": ("d.donor_id=?", [user["id"]]),
        }[user["role"]]
        with get_db() as db:
            rows = db.execute(
                f"""SELECT x.*,d.food_name,d.category,d.quantity,d.unit,d.pickup_address,d.expires_at,
                           donor.name AS donor_name,ngo.name AS ngo_name,v.name AS volunteer_name
                    FROM deliveries x JOIN food_donations d ON d.id=x.donation_id
                    JOIN users donor ON donor.id=d.donor_id JOIN users ngo ON ngo.id=x.ngo_id
                    LEFT JOIN users v ON v.id=x.volunteer_id WHERE {clause} ORDER BY x.updated_at DESC""",
                values,
            ).fetchall()
        return jsonify(deliveries=[dict(row) for row in rows])

    @app.post("/api/deliveries/<int:delivery_id>/accept")
    @require_user("volunteer")
    def accept_delivery(user, delivery_id):
        with get_db() as db:
            availability = db.execute(
                "UPDATE volunteers SET available=0 WHERE user_id=? AND available=1",
                (user["id"],),
            )
            if not availability.rowcount:
                return jsonify(error="You are unavailable or have already claimed a delivery task."), 409
            cursor = db.execute(
                """UPDATE deliveries SET volunteer_id=?,status='assigned',updated_at=CURRENT_TIMESTAMP
                   WHERE id=? AND status='awaiting_volunteer' AND volunteer_id IS NULL""",
                (user["id"], delivery_id),
            )
            if not cursor.rowcount:
                db.execute("UPDATE volunteers SET available=1 WHERE user_id=?", (user["id"],))
                return jsonify(error="This task has already been claimed or is unavailable."), 409
        return jsonify(message="Delivery task accepted.")

    @app.patch("/api/deliveries/<int:delivery_id>")
    @require_user("volunteer")
    def update_delivery(user, delivery_id):
        data = request.get_json(silent=True) or {}
        next_status = data.get("status")
        transitions = {"assigned": "picked_up", "picked_up": "delivered", "delivered": "completed"}
        if next_status not in transitions.values():
            return jsonify(error="Choose a valid next delivery status."), 400
        with get_db() as db:
            delivery = db.execute(
                "SELECT * FROM deliveries WHERE id=? AND volunteer_id=?", (delivery_id, user["id"])
            ).fetchone()
            if not delivery or transitions.get(delivery["status"]) != next_status:
                return jsonify(error="Delivery status transition is not allowed."), 409
            db.execute(
                """UPDATE deliveries SET status=?,pickup_at=CASE WHEN ?='picked_up' THEN CURRENT_TIMESTAMP ELSE pickup_at END,
                   delivered_at=CASE WHEN ? IN ('delivered','completed') THEN CURRENT_TIMESTAMP ELSE delivered_at END,
                   updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                (next_status, next_status, next_status, delivery_id),
            )
            donation_status = "in_transit" if next_status == "picked_up" else ("completed" if next_status == "completed" else "accepted")
            db.execute("UPDATE food_donations SET status=? WHERE id=(SELECT donation_id FROM deliveries WHERE id=?)",
                       (donation_status, delivery_id))
            if next_status == "completed":
                db.execute("UPDATE volunteers SET available=1 WHERE user_id=?", (user["id"],))
        return jsonify(message=f"Delivery updated to {next_status.replace('_', ' ')}.")

    @app.get("/api/tracking/<int:donation_id>")
    def tracking(donation_id):
        user = current_user()
        with get_db() as db:
            row = db.execute(
                """SELECT d.*,donor.name AS donor_name,ngo.name AS ngo_name,v.name AS volunteer_name,
                          x.status AS delivery_status,x.pickup_at,x.delivered_at,x.id AS delivery_id,
                          x.ngo_id,x.volunteer_id
                   FROM food_donations d JOIN users donor ON donor.id=d.donor_id
                   LEFT JOIN deliveries x ON x.donation_id=d.id LEFT JOIN users ngo ON ngo.id=x.ngo_id
                   LEFT JOIN users v ON v.id=x.volunteer_id WHERE d.id=?""", (donation_id,)
            ).fetchone()
        if not row:
            return jsonify(error="Donation not found."), 404
        if not user or (
            (user["role"] == "donor" and user["id"] != row["donor_id"])
            or (user["role"] == "ngo" and user["id"] != row["ngo_id"])
            or (user["role"] == "volunteer" and user["id"] != row["volunteer_id"])
        ):
            return jsonify(error="Sign in with an associated account to view tracking."), 403
        return jsonify(tracking=dict(row))

    @app.get("/api/analytics")
    def analytics():
        with get_db() as db:
            totals = db.execute(
                """SELECT COUNT(*) AS donations,
                   COALESCE(SUM(CASE WHEN status='completed' THEN quantity ELSE 0 END),0) AS completed_quantity,
                   COUNT(DISTINCT CASE WHEN status='completed' THEN donor_id END) AS donors,
                   SUM(CASE WHEN status='available' AND datetime(expires_at)>CURRENT_TIMESTAMP THEN 1 ELSE 0 END) AS available_donations
                   FROM food_donations"""
            ).fetchone()
            in_transit = db.execute(
                "SELECT COUNT(*) FROM deliveries WHERE status IN ('assigned','picked_up','delivered')"
            ).fetchone()[0]
            ngos = db.execute("SELECT COUNT(*) FROM ngos").fetchone()[0]
            volunteers = db.execute("SELECT COUNT(*) FROM volunteers WHERE available=1").fetchone()[0]
            by_category = db.execute(
                "SELECT category,COUNT(*) AS count FROM food_donations GROUP BY category ORDER BY count DESC"
            ).fetchall()
            by_status = db.execute(
                "SELECT status,COUNT(*) AS count FROM food_donations GROUP BY status ORDER BY status"
            ).fetchall()
        return jsonify(stats={**dict(totals), "ngos": ngos, "volunteers": volunteers, "in_transit": in_transit,
                              "meals_estimate": int(float(totals["completed_quantity"]) * 2)},
                       categories=[dict(r) for r in by_category], statuses=[dict(r) for r in by_status])

    @app.post("/api/feedback")
    def feedback():
        data = request.get_json(silent=True) or request.form
        name, email, message = [str(data.get(k, "")).strip() for k in ("name", "email", "message")]
        if not name or "@" not in email or len(message) < 5:
            return jsonify(error="Enter your name, a valid email, and a message of at least 5 characters."), 400
        user = current_user()
        with get_db() as db:
            db.execute("INSERT INTO feedback(user_id,name,email,message) VALUES(?,?,?,?)",
                       (user["id"] if user else None, name, email, message))
        return jsonify(message="Thanks — your message has been received."), 201

    @app.route("/api/safety", methods=["GET", "POST"])
    def safety_guidance():
        data = request.get_json(silent=True) or request.args
        category = str(data.get("category", "")).lower()
        guidance = {
            "produce": "Keep cut produce refrigerated at 4°C / 40°F or below; wash produce under running water.",
            "dairy": "Keep dairy refrigerated at 4°C / 40°F or below and transport in an insulated cooler.",
            "prepared": "Refrigerate perishable prepared food promptly; do not donate food left at room temperature for over 2 hours (1 hour above 32°C / 90°F).",
            "bakery": "Protect from moisture and pests; label common allergens and preparation time.",
            "canned": "Donate only intact, non-bulging cans within their date; discard damaged or leaking containers.",
        }
        messages = [guidance.get(category, "When in doubt, keep food at safe temperatures, label preparation and expiry times, and consult local food-safety rules.")]
        now = datetime.now(timezone.utc)
        try:
            prepared = _parse_datetime(data.get("prepared_at")) if data.get("prepared_at") else None
            expiry = _parse_datetime(data.get("expires_at")) if data.get("expires_at") else None
            if expiry and expiry <= now:
                messages.append("The entered expiry time has passed. Do not offer it as in-date food; ask a qualified local authority if uncertain.")
            if prepared and prepared > now:
                messages.append("The entered preparation time is in the future; verify the information before sharing.")
            elif prepared and now - prepared > timedelta(hours=2):
                messages.append("Preparation was over 2 hours ago. If perishable food was at room temperature during that time, do not donate it; the timestamp cannot tell us how it was stored.")
        except ValueError:
            messages.append("A preparation or expiry time could not be read. Check the entered date and time.")
        return jsonify(guidance=" ".join(messages),
                       warning="This assistant provides general guidance only and cannot certify food as safe. Follow local regulations and let the receiving organization inspect it.")

    @app.errorhandler(413)
    def too_large(_error):
        return jsonify(error="Image upload exceeds the 5 MB limit."), 413

    return app


def _number(value, fallback=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _parse_datetime(value):
    from datetime import datetime, timezone
    result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result


app = create_app()


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
