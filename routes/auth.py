import math
from datetime import datetime, timezone

from flask import Blueprint, jsonify, request, session as user_session
from pymongo.errors import DuplicateKeyError
from werkzeug.security import check_password_hash, generate_password_hash

from ai.matching_engine import rank_ngos
from database.mongo import get_database, next_id, transaction

auth = Blueprint("auth", __name__, url_prefix="/api/auth")
ROLES = {"donor", "ngo"}
CATEGORIES = {"all", "produce", "dairy", "prepared", "bakery", "canned", "grains"}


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
    organization_description = str(data.get("description", "")).strip()
    phone = str(data.get("phone", "")).strip()
    address = str(data.get("address", "")).strip()
    if len(phone) < 7 or len(phone) > 32 or sum(character.isdigit() for character in phone) < 7:
        return jsonify(error="Enter a valid contact phone number."), 400
    food_categories = str(data.get("food_categories", "all")).strip().lower()
    required_quantity = 1.0
    capacity = 100.0
    if role == "ngo":
        if not organization_name or not address or not organization_description:
            return jsonify(error="Enter your organization name, address, and description."), 400
        if len(organization_description) > 2000:
            return jsonify(error="Organization description must be 2000 characters or fewer."), 400
        if food_categories not in CATEGORIES:
            return jsonify(error="Choose a supported food category."), 400
        try:
            required_quantity = float(data.get("required_quantity") or 1)
            capacity = float(data.get("capacity") or 100)
            if not math.isfinite(required_quantity) or not math.isfinite(capacity) or min(required_quantity, capacity) <= 0:
                raise ValueError()
        except (TypeError, ValueError):
            return jsonify(error="Required quantity and capacity must be positive numbers."), 400

    try:
        latitude = _coordinate(data.get("latitude"), 90)
        longitude = _coordinate(data.get("longitude"), 180)
    except ValueError:
        return jsonify(error="Enter valid latitude and longitude coordinates."), 400
    if (latitude is None) != (longitude is None):
        return jsonify(error="Provide both latitude and longitude, or leave both blank."), 400

    database = get_database()
    now = datetime.now(timezone.utc)
    location = _point(latitude, longitude)
    user = {
        "name": name,
        "email": email,
        "password_hash": generate_password_hash(password),
        "role": role,
        "phone": phone,
        "created_at": now,
    }

    try:
        with transaction(database) as mongo_session:
            user_id = next_id(database, "users", mongo_session)
            user["_id"] = user_id
            database.users.insert_one(user, session=mongo_session)
            if role == "donor":
                profile = {"user_id": user_id, "address": address, "latitude": latitude, "longitude": longitude}
                if location:
                    profile["location"] = location
                database.donors.insert_one(profile, session=mongo_session)
            elif role == "ngo":
                profile = {
                    "user_id": user_id,
                    "organization_name": organization_name,
                    "description": organization_description,
                    "food_categories": food_categories,
                    "required_quantity": required_quantity,
                    "capacity": capacity,
                    "address": address,
                    "latitude": latitude,
                    "longitude": longitude,
                }
                if location:
                    profile["location"] = location
                database.ngos.insert_one(profile, session=mongo_session)
                ngo = {**profile, "user_id": user_id, "name": name}
                donations = database.donations.find(
                    {"status": {"$in": ["pending", "available"]}, "expires_at": {"$gt": now}},
                    session=mongo_session,
                )
                for donation in donations:
                    match = rank_ngos(donation, [ngo])[0]
                    database.matches.insert_one(
                        {
                            "_id": next_id(database, "matches", mongo_session),
                            "donation_id": donation["_id"],
                            "ngo_id": user_id,
                            "score": match["score"],
                            "reasons": " | ".join(match["reasons"]),
                            "status": "recommended",
                            "created_at": now,
                        },
                        session=mongo_session,
                    )
    except DuplicateKeyError:
        return jsonify(error="An account with this email already exists."), 409

    user_session.clear()
    user_session["user_id"] = user_id
    return jsonify(user={"id": user_id, "name": name, "role": role}), 201


@auth.post("/login")
def login():
    data = request.get_json(silent=True) or request.form
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    user = get_database().users.find_one({"email": email})
    if (not user or user.get("role") not in {"donor", "ngo", "admin"}
            or not check_password_hash(user["password_hash"], password)):
        return jsonify(error="Email or password is incorrect."), 401
    user_session.clear()
    user_session["user_id"] = user["_id"]
    user_session.permanent = str(data.get("remember", "")).lower() in {"1", "true", "on", "yes"}
    return jsonify(user={"id": user["_id"], "name": user["name"], "role": user["role"]})


@auth.post("/logout")
def logout():
    user_session.clear()
    return jsonify(message="Signed out.")


def _coordinate(value, max_abs):
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError("Invalid coordinate.") from error
    if not math.isfinite(number) or not -max_abs <= number <= max_abs:
        raise ValueError("Invalid coordinate.")
    return number


def _point(latitude, longitude):
    if latitude is None or longitude is None:
        return None
    return {"type": "Point", "coordinates": [longitude, latitude]}
