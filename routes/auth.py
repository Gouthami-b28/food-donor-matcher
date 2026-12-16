import math
import sqlite3

from flask import Blueprint, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from ai.matching_engine import rank_ngos
from database.db import get_db

auth = Blueprint("auth", __name__, url_prefix="/api/auth")
ROLES = {"donor", "ngo", "volunteer"}


@auth.post("/register")
def register():
    data = request.get_json(silent=True) or request.form
    name = str(data.get("name", "")).strip()
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    role = str(data.get("role", ""))
    if not name or "@" not in email or len(password) < 8 or role not in ROLES:
        return jsonify(error="Provide a name, valid email, role, and password (at least 8 characters)."), 400
    organization_name = str(data.get("organization_name", "")).strip()
    food_categories = str(data.get("food_categories", "all")).strip().lower()
    if role == "ngo":
        if not organization_name:
            return jsonify(error="Enter your organization name."), 400
        if food_categories not in {"all", "produce", "dairy", "prepared", "bakery", "canned", "grains"}:
            return jsonify(error="Choose a supported food category."), 400
        try:
            required_quantity = float(data.get("required_quantity") or 1)
            capacity = float(data.get("capacity") or 100)
            if not math.isfinite(required_quantity) or not math.isfinite(capacity) or required_quantity <= 0 or capacity <= 0:
                raise ValueError()
        except (TypeError, ValueError):
            return jsonify(error="Required quantity and capacity must be positive numbers."), 400
    try:
        lat = _coordinate(data.get("latitude"), 90)
        lon = _coordinate(data.get("longitude"), 180)
    except ValueError:
        return jsonify(error="Enter valid latitude and longitude coordinates."), 400
    if (lat is None) != (lon is None):
        return jsonify(error="Provide both latitude and longitude, or leave both blank."), 400
    with get_db() as db:
        try:
            cursor = db.execute(
                "INSERT INTO users(name,email,password_hash,role,phone) VALUES(?,?,?,?,?)",
                (name, email, generate_password_hash(password), role, str(data.get("phone", "")).strip()),
            )
        except sqlite3.IntegrityError as exc:
            if "UNIQUE" in str(exc):
                return jsonify(error="An account with this email already exists."), 409
            raise
        user_id = cursor.lastrowid
        address = str(data.get("address", "")).strip()
        if role == "donor":
            db.execute("INSERT INTO donors(user_id,address,latitude,longitude) VALUES(?,?,?,?)", (user_id, address, lat, lon))
        elif role == "ngo":
            db.execute(
                """INSERT INTO ngos(user_id,organization_name,food_categories,required_quantity,capacity,address,latitude,longitude)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (user_id, organization_name, food_categories, required_quantity, capacity, address, lat, lon),
            )
            ngo = db.execute(
                """SELECT n.*,u.name,u.email,u.phone,
                   CASE WHEN EXISTS(SELECT 1 FROM volunteers v WHERE v.available=1) THEN 1 ELSE 0 END AS delivery_available
                   FROM ngos n JOIN users u ON u.id=n.user_id WHERE n.user_id=?""",
                (user_id,),
            ).fetchone()
            donations = db.execute(
                "SELECT * FROM food_donations WHERE status='available' AND datetime(expires_at)>CURRENT_TIMESTAMP"
            ).fetchall()
            for donation in donations:
                match = rank_ngos(donation, [ngo])[0]
                db.execute(
                    "INSERT OR IGNORE INTO matches(donation_id,ngo_id,score,reasons) VALUES(?,?,?,?)",
                    (donation["id"], user_id, match["score"], " | ".join(match["reasons"])),
                )
        else:
            db.execute("INSERT INTO volunteers(user_id) VALUES(?)", (user_id,))
        session.clear()
        session["user_id"] = user_id
    return jsonify(user={"id": user_id, "name": name, "role": role}), 201


@auth.post("/login")
def login():
    data = request.get_json(silent=True) or request.form
    email, password = str(data.get("email", "")).strip().lower(), str(data.get("password", ""))
    with get_db() as db:
        user = db.execute("SELECT id,name,email,password_hash,role FROM users WHERE email=?", (email,)).fetchone()
    if not user or not check_password_hash(user["password_hash"], password):
        return jsonify(error="Email or password is incorrect."), 401
    session.clear()
    session["user_id"] = user["id"]
    session.permanent = str(data.get("remember", "")).lower() in {"1", "true", "on", "yes"}
    return jsonify(user={"id": user["id"], "name": user["name"], "role": user["role"]})


@auth.post("/logout")
def logout():
    session.clear()
    return jsonify(message="Signed out.")


def _coordinate(value, max_abs):
    if value in (None, ""):
        return None
    try:
        number = float(value)
        if -max_abs <= number <= max_abs:
            return number
        raise ValueError()
    except (TypeError, ValueError):
        raise ValueError("Invalid coordinate.")


def _positive(value, default):
    try:
        value = float(value)
        return value if value > 0 else default
    except (TypeError, ValueError):
        return default
