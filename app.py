import math
import os
import re
import threading
from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import wraps

import click
from flask import Flask, abort, jsonify, redirect, render_template, request, session
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash

from ai.matching_engine import rank_ngos
from config import Config
from database.mongo import (
    MongoUnavailable,
    as_json,
    get_database,
    initialize_app_database,
    initialize_database,
    next_id,
    transaction,
)
from routes.auth import auth


ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}
FOOD_CATEGORIES = {"produce", "dairy", "prepared", "bakery", "canned", "grains"}
DONATION_STATUSES = {
    "pending", "available", "accepted", "connected", "reserved",
    "completed", "collected", "cancelled",
}
PICKUP_DURATIONS_MINUTES = {15, 30, 45, 60, 120}
RESERVATION_EXPIRY_POLL_SECONDS = 5


class MatchConflict(Exception):
    pass


class PickupWindowConflict(Exception):
    pass


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_object(Config)
    if test_config:
        app.config.update(test_config)
    app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
    app.register_blueprint(auth)
    initialize_app_database(app)

    @app.errorhandler(MongoUnavailable)
    def mongo_unavailable(error):
        return jsonify(error=str(error)), 503

    @app.errorhandler(PyMongoError)
    def mongo_error(error):
        details = getattr(error, "details", None)
        code_name = details.get("codeName") if isinstance(details, dict) else None
        app.logger.error(
            "MongoDB request failed: endpoint=%s error_type=%s code=%s code_name=%s",
            request.endpoint or "unknown",
            type(error).__name__,
            getattr(error, "code", None),
            code_name or "unknown",
        )
        return jsonify(error="The database service is temporarily unavailable. Please try again."), 503

    @app.errorhandler(MatchConflict)
    def reservation_conflict(_error):
        return jsonify(error="The donation reservation changed. Refresh and try again."), 409

    @app.cli.command("init-db")
    def init_database_command():
        try:
            initialize_database(_command_database())
        except PyMongoError as error:
            raise click.ClickException("MongoDB initialization failed. Verify Atlas connectivity and database permissions.") from error
        click.echo("MongoDB collections and indexes are ready. Existing SQLite data was not changed.")

    @app.cli.command("create-admin")
    def create_admin_command():
        name = click.prompt("Administrator name").strip()
        email = click.prompt("Administrator email").strip().lower()
        password = click.prompt("Administrator password", hide_input=True, confirmation_prompt=True)
        if not name or "@" not in email or len(password) < 12:
            raise click.ClickException("Enter a name, valid email, and password with at least 12 characters.")
        database = _command_database()
        if database.users.find_one({"email": email}):
            raise click.ClickException("That email already belongs to an account.")
        user_id = next_id(database, "users")
        try:
            database.users.insert_one(
                {
                    "_id": user_id,
                    "name": name,
                    "email": email,
                    "password_hash": generate_password_hash(password),
                    "role": "admin",
                    "phone": "",
                    "created_at": datetime.now(timezone.utc),
                }
            )
        except DuplicateKeyError as error:
            raise click.ClickException("That email already belongs to an account.") from error
        click.echo("Administrator account created.")

    def current_user():
        user_id = session.get("user_id")
        if user_id is None:
            return None
        user = get_database().users.find_one({"_id": user_id})
        if not user or user.get("role") not in {"donor", "ngo", "admin"}:
            session.clear()
            return None
        return {
            "id": user["_id"],
            "name": user["name"],
            "email": user["email"],
            "role": user["role"],
            "phone": user.get("phone", ""),
        }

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
        allowed = {
            "login", "signup", "donor", "ngo", "admin", "matching",
            "tracking", "analytics", "about", "contact", "safety", "profile",
        }
        if page not in allowed:
            abort(404)
        user = current_user()
        if page in {"login", "signup"} and user:
            return redirect(f"/{user['role']}")
        page_roles = {
            "donor": {"donor"},
            "ngo": {"ngo"},
            "admin": {"admin"},
            "matching": {"donor", "ngo"},
            "tracking": {"donor", "ngo"},
            "profile": {"donor", "ngo", "admin"},
        }
        if page in page_roles and (not user or user["role"] not in page_roles[page]):
            return redirect(f"/{user['role']}" if user else "/login")
        return render_template("index.html", page=page, user=user)

    @app.get("/api/me")
    def me():
        return jsonify(user=current_user())

    @app.get("/api/featured")
    def featured_donations():
        rows = get_database().donations.find(
            {"status": {"$in": ["pending", "available"]}, "expires_at": {"$gt": datetime.now(timezone.utc)}},
            {"food_name": 1, "category": 1, "quantity": 1, "unit": 1, "expires_at": 1},
        ).sort("expires_at", 1).limit(3)
        return jsonify(donations=[as_json(row) for row in rows])

    @app.post("/api/donations")
    @require_user("donor")
    def create_donation(user):
        data = _request_data()
        required = (
            "food_name", "description", "category", "quantity", "unit",
            "prepared_at", "pickup_at", "expires_at", "pickup_address",
        )
        if any(not str(data.get(field, "")).strip() for field in required):
            return jsonify(error="Complete all required donation fields."), 400
        description = str(data["description"]).strip()
        if len(description) > 2000:
            return jsonify(error="Food description must be 2000 characters or fewer."), 400
        category = str(data["category"]).strip().lower()
        if category not in FOOD_CATEGORIES:
            return jsonify(error="Choose a supported food category."), 400
        try:
            quantity = float(data["quantity"])
            if not math.isfinite(quantity) or quantity <= 0:
                raise ValueError()
        except (ValueError, TypeError):
            return jsonify(error="Quantity must be a positive number."), 400
        try:
            prepared_at = _parse_datetime(data["prepared_at"])
            pickup_at = _parse_datetime(data["pickup_at"])
            expires_at = _parse_datetime(data["expires_at"])
            now = datetime.now(timezone.utc)
            if (expires_at <= prepared_at or pickup_at < now
                    or pickup_at < prepared_at or pickup_at >= expires_at
                    or expires_at <= now):
                raise ValueError()
        except (ValueError, TypeError):
            return jsonify(error="Choose a future pickup time after preparation and before expiry."), 400

        latitude = _number(data.get("latitude"))
        longitude = _number(data.get("longitude"))
        if ((latitude is not None and (not math.isfinite(latitude) or not -90 <= latitude <= 90))
                or (longitude is not None and (not math.isfinite(longitude) or not -180 <= longitude <= 180))):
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
            upload_folder = app.config.get("UPLOAD_FOLDER", os.path.join(app.root_path, "static", "uploads"))
            os.makedirs(upload_folder, exist_ok=True)
            image.save(os.path.join(upload_folder, image_name))

        database = get_database()
        donor = database.donors.find_one({"user_id": user["id"]}) or {}
        latitude = latitude if latitude is not None else donor.get("latitude")
        longitude = longitude if longitude is not None else donor.get("longitude")
        now = datetime.now(timezone.utc)
        donation = {
            "donor_id": user["id"],
            "donor_name": user["name"],
            "food_name": str(data["food_name"]).strip(),
            "category": category,
            "quantity": quantity,
            "unit": str(data["unit"]).strip(),
            "prepared_at": prepared_at,
            "pickup_at": pickup_at,
            "expires_at": expires_at,
            "pickup_address": str(data["pickup_address"]).strip(),
            "latitude": latitude,
            "longitude": longitude,
            "image_name": image_name,
            "description": description,
            "notes": str(data.get("notes", "")).strip(),
            "status": "pending",
            "created_at": now,
        }
        if latitude is not None and longitude is not None:
            donation["location"] = _point(latitude, longitude)

        with transaction(database) as mongo_session:
            donation_id = next_id(database, "donations", mongo_session)
            donation["_id"] = donation_id
            database.donations.insert_one(donation, session=mongo_session)
            ngos = _matching_ngos(database, mongo_session)
            recommendations = rank_ngos(donation, ngos)
            if recommendations:
                matches = [
                    {
                        "_id": next_id(database, "matches", mongo_session),
                        "donation_id": donation_id,
                        "ngo_id": match["user_id"],
                        "score": match["score"],
                        "reasons": " | ".join(match["reasons"]),
                        "status": "recommended",
                        "created_at": now,
                    }
                    for match in recommendations
                ]
                database.matches.insert_many(matches, session=mongo_session)
            for ngo_account in database.users.find({"role": "ngo"}, {"_id": 1}, session=mongo_session):
                _insert_notification(
                    database,
                    ngo_account["_id"],
                    f"New food donation available: {donation['food_name']}.",
                    "new_donation",
                    donation_id,
                    mongo_session,
                    now,
                )
        public_recommendations = [
            {
                key: match[key]
                for key in ("name", "score", "distance_km", "reasons")
            }
            for match in recommendations
        ]
        return jsonify(donation_id=donation_id, recommendations=public_recommendations), 201

    @app.get("/api/donations")
    @require_user("donor", "ngo")
    def list_donations(user):
        database = get_database()
        _expire_due_reservations(database)
        now = datetime.now(timezone.utc)
        conditions = []
        status = request.args.get("status", "")
        if status:
            if status not in DONATION_STATUSES:
                return jsonify(error="Choose a valid donation status."), 400
            status_values = {
                "pending": ["pending", "available"],
                "available": ["pending", "available"],
                "accepted": ["accepted", "reserved"],
                "reserved": ["reserved"],
                "connected": ["accepted", "connected", "in_transit", "reserved"],
                "completed": ["completed", "collected"],
                "collected": ["collected", "completed"],
                "cancelled": ["cancelled"],
            }[status]
            conditions.append({"status": {"$in": status_values}})
        else:
            conditions.append({"status": {"$ne": "cancelled"}})
        if user["role"] == "donor":
            conditions.append({"donor_id": user["id"]})
        else:
            delivery_ids = [
                item["donation_id"]
                for item in database.deliveries.find({"ngo_id": user["id"]}, {"donation_id": 1})
            ]
            if status == "pending":
                conditions.append({"expires_at": {"$gt": now}})
            elif status:
                conditions.append({"_id": {"$in": delivery_ids}})
            else:
                conditions.append({"$or": [
                    {"status": {"$in": ["pending", "available"]}, "expires_at": {"$gt": now}},
                    {"_id": {"$in": delivery_ids}},
                ]})
        category = request.args.get("category", "").strip().lower()
        if category:
            if category not in FOOD_CATEGORIES:
                return jsonify(error="Choose a supported food category."), 400
            conditions.append({"category": category})
        term = request.args.get("q", "").strip()
        if term:
            conditions.append({"$or": [
                    {"food_name": {"$regex": re.escape(term), "$options": "i"}},
                    {"pickup_address": {"$regex": re.escape(term), "$options": "i"}},
                    {"donor_name": {"$regex": re.escape(term), "$options": "i"}},
                ]})
        query = conditions[0] if len(conditions) == 1 else {"$and": conditions}
        donations = list(database.donations.find(query).sort("created_at", -1).limit(200))
        return jsonify(donations=[_donation_json(donation) for donation in donations])

    @app.get("/api/donations/nearby")
    @require_user("donor", "ngo")
    def nearby_donations(user):
        database = get_database()
        _expire_due_reservations(database)
        latitude = _number(request.args.get("latitude"))
        longitude = _number(request.args.get("longitude"))
        if latitude is None and longitude is None:
            profile_collection = {
                "donor": database.donors,
                "ngo": database.ngos,
            }.get(user["role"])
            profile = profile_collection.find_one({"user_id": user["id"]}) if profile_collection else None
            if profile:
                latitude, longitude = profile.get("latitude"), profile.get("longitude")
        if (latitude is None or longitude is None
                or not math.isfinite(latitude) or not math.isfinite(longitude)
                or not -90 <= latitude <= 90 or not -180 <= longitude <= 180):
            return jsonify(error="Provide valid latitude and longitude coordinates to search nearby."), 400
        try:
            radius_km = float(request.args.get("radius_km", "100"))
            if not math.isfinite(radius_km) or not 0 < radius_km <= 500:
                raise ValueError()
        except (ValueError, TypeError):
            return jsonify(error="Radius must be greater than 0 and no more than 500 km."), 400
        query = {
            "status": {"$in": ["pending", "available"]},
            "expires_at": {"$gt": datetime.now(timezone.utc)},
            "location": {
                "$near": {
                    "$geometry": _point(latitude, longitude),
                    "$maxDistance": radius_km * 1000,
                }
            },
        }
        category = request.args.get("category", "").strip().lower()
        if category:
            if category not in FOOD_CATEGORIES:
                return jsonify(error="Choose a supported food category."), 400
            query["category"] = category
        term = request.args.get("q", "").strip()
        if term:
            query["$and"] = [{
                "$or": [
                    {"food_name": {"$regex": re.escape(term), "$options": "i"}},
                    {"pickup_address": {"$regex": re.escape(term), "$options": "i"}},
                    {"donor_name": {"$regex": re.escape(term), "$options": "i"}},
                ]
            }]
        rows = database.donations.find(query).limit(200)
        return jsonify(donations=[_donation_json(row) for row in rows])

    @app.get("/api/locations")
    @require_user("ngo")
    def network_locations(user):
        database = get_database()
        locations = []
        donations = database.donations.find({
            "status": {"$in": ["pending", "available"]},
            "latitude": {"$ne": None},
            "longitude": {"$ne": None},
            "expires_at": {"$gt": datetime.now(timezone.utc)},
        })
        locations.extend({
            "type": "donation",
            "name": item["food_name"],
            "category": item["category"],
            "latitude": item["latitude"],
            "longitude": item["longitude"],
            "pickup_address": item["pickup_address"],
        } for item in donations)
        for profile in database.ngos.find({"latitude": {"$ne": None}, "longitude": {"$ne": None}}):
            account = database.users.find_one({"_id": profile["user_id"]}, {"name": 1})
            if account:
                locations.append({
                    "type": "ngo", "name": profile["organization_name"] or account["name"], "category": "",
                    "latitude": profile["latitude"], "longitude": profile["longitude"],
                    "pickup_address": profile.get("address", ""),
                })
        return jsonify(locations=locations)

    @app.get("/api/requests")
    @require_user("donor", "ngo")
    def list_food_requests(user):
        database = get_database()
        query = {"status": "open"} if user["role"] == "donor" else {"ngo_id": user["id"]}
        rows = database.requests.find(query).sort("created_at", -1).limit(200)
        requests_list = []
        for row in rows:
            organization = database.ngos.find_one({"user_id": row["ngo_id"]})
            account = database.users.find_one({"_id": row["ngo_id"]})
            item = as_json(row)
            item["ngo_name"] = (organization or {}).get("organization_name") or (account or {}).get("name", "")
            requests_list.append(item)
        return jsonify(requests=requests_list)

    @app.post("/api/requests")
    @require_user("ngo")
    def create_food_request(user):
        data = _request_data()
        category = str(data.get("category", "")).lower().strip()
        unit = str(data.get("unit", "")).strip()
        needed_by = str(data.get("needed_by", "")).strip()
        if category not in FOOD_CATEGORIES or not unit or not needed_by:
            return jsonify(error="Choose a food category, quantity unit and needed-by time."), 400
        try:
            quantity = float(data.get("quantity"))
            needed_datetime = _parse_datetime(needed_by)
            if not math.isfinite(quantity) or quantity <= 0 or needed_datetime <= datetime.now(timezone.utc):
                raise ValueError()
        except (ValueError, TypeError):
            return jsonify(error="Quantity must be positive and needed-by time must be in the future."), 400
        database = get_database()
        request_id = next_id(database, "requests")
        database.requests.insert_one({
            "_id": request_id,
            "ngo_id": user["id"],
            "category": category,
            "quantity": quantity,
            "unit": unit,
            "needed_by": needed_datetime,
            "notes": str(data.get("notes", "")).strip(),
            "status": "open",
            "created_at": datetime.now(timezone.utc),
        })
        return jsonify(request_id=request_id, message="Food request posted to donors."), 201

    @app.delete("/api/donations/<int:donation_id>")
    @require_user("donor")
    def cancel_donation(user, donation_id):
        database = get_database()
        result = database.donations.update_one(
            {"_id": donation_id, "donor_id": user["id"], "status": {"$in": ["pending", "available"]}},
            {"$set": {"status": "cancelled"}},
        )
        if result.modified_count:
            return jsonify(message="Donation cancelled.")
        donation = database.donations.find_one({"_id": donation_id, "donor_id": user["id"]})
        if not donation:
            return jsonify(error="Donation not found."), 404
        return jsonify(error="Only pending donations can be cancelled."), 409

    @app.get("/api/matches")
    @require_user("donor", "ngo")
    def list_matches(user):
        database = get_database()
        _expire_due_reservations(database)
        query = {"ngo_id": user["id"]} if user["role"] == "ngo" else {}
        if user["role"] == "donor":
            donation_ids = [
                item["_id"] for item in database.donations.find({"donor_id": user["id"]}, {"_id": 1})
            ]
            query["donation_id"] = {"$in": donation_ids}
        results = []
        for match in database.matches.find(query).sort("score", -1).limit(200):
            donation = database.donations.find_one({"_id": match["donation_id"]})
            if not donation:
                continue
            if match["status"] == "recommended" and (
                donation["status"] not in {"pending", "available"}
                or _parse_datetime(donation["expires_at"]) <= datetime.now(timezone.utc)
            ):
                continue
            donor = database.users.find_one({"_id": donation["donor_id"]})
            ngo = database.users.find_one({"_id": match["ngo_id"]})
            ngo_profile = database.ngos.find_one({"user_id": match["ngo_id"]}) or {}
            connection = database.deliveries.find_one({
                "donation_id": donation["_id"],
                "ngo_id": match["ngo_id"],
            })
            connection_is_active = connection and _connection_status(connection) != "expired"
            item = as_json(match)
            item.update({
                "donation_id": donation["_id"],
                "food_name": donation["food_name"],
                "category": donation["category"],
                "quantity": donation["quantity"],
                "unit": donation["unit"],
                "expires_at": _iso(donation["expires_at"]),
                "pickup_address": donation["pickup_address"],
                "donor_name": (donor or {}).get("name", ""),
                "ngo_name": (
                    (connection or {}).get("ngo_name")
                    or ngo_profile.get("organization_name")
                    or (ngo or {}).get("name", "")
                ),
            })
            if connection:
                item["connection_status"] = _connection_status(connection)
                item["accepted_at"] = _iso(
                    connection.get("accepted_at") or connection.get("updated_at")
                )
                item["pickup_duration_minutes"] = connection.get("pickup_duration_minutes")
                item["pickup_deadline"] = _iso(connection.get("pickup_deadline"))
                if connection_is_active and user["role"] == "ngo" and user["id"] == match["ngo_id"]:
                    item.update({
                        "donor_email": (donor or {}).get("email", ""),
                        "donor_phone": (donor or {}).get("phone", ""),
                    })
                elif connection_is_active and user["role"] == "donor" and user["id"] == donation["donor_id"]:
                    item.update({
                        "ngo_email": (ngo or {}).get("email", ""),
                        "ngo_phone": (ngo or {}).get("phone", ""),
                        "ngo_address": ngo_profile.get("address", ""),
                    })
            results.append(item)
        return jsonify(matches=results)

    @app.post("/api/matches/<int:match_id>/<action>")
    @require_user("ngo")
    def decide_match(user, match_id, action):
        if action not in {"accept", "reject"}:
            return jsonify(error="Action must be accept or reject."), 400
        database = get_database()
        _expire_due_reservations(database)
        pickup_duration_minutes = None
        if action == "accept":
            pickup_duration_minutes = _pickup_duration_minutes(_request_data())
            if pickup_duration_minutes is None:
                return jsonify(error="Choose a pickup time of 15, 30, 45, 60 or 120 minutes."), 400
        try:
            with transaction(database) as mongo_session:
                match = database.matches.find_one(
                    {"_id": match_id, "ngo_id": user["id"]},
                    session=mongo_session,
                )
                if not match:
                    return jsonify(error="Match not found."), 404
                if match["status"] != "recommended":
                    return jsonify(error="This donation is no longer available for a decision."), 409
                if action == "reject":
                    database.matches.update_one(
                        {"_id": match_id, "status": "recommended"},
                        {"$set": {"status": "rejected"}},
                        session=mongo_session,
                    )
                    return jsonify(message="Recommendation declined.")
                _accept_donation(
                    database,
                    match["donation_id"],
                    user,
                    pickup_duration_minutes,
                    mongo_session,
                    match_id,
                )
        except PickupWindowConflict:
            return jsonify(error="That pickup window extends past the food expiry. Choose a shorter time."), 409
        except MatchConflict:
            return jsonify(error="This donation is no longer available for a decision."), 409
        except DuplicateKeyError:
            return jsonify(error="This donation has already been accepted."), 409
        except PyMongoError as error:
            if _is_transaction_conflict(error):
                return jsonify(error="Another NGO reserved this donation first."), 409
            raise
        return jsonify(message="Donation accepted and connection created.")

    @app.post("/api/donations/<int:donation_id>/accept")
    @require_user("ngo")
    def accept_donation(user, donation_id):
        database = get_database()
        _expire_due_reservations(database)
        if not database.donations.find_one({"_id": donation_id}):
            return jsonify(error="Donation not found."), 404
        pickup_duration_minutes = _pickup_duration_minutes(_request_data())
        if pickup_duration_minutes is None:
            return jsonify(error="Choose a pickup time of 15, 30, 45, 60 or 120 minutes."), 400
        try:
            with transaction(database) as mongo_session:
                _accept_donation(
                    database, donation_id, user, pickup_duration_minutes, mongo_session
                )
        except PickupWindowConflict:
            return jsonify(error="That pickup window extends past the food expiry. Choose a shorter time."), 409
        except MatchConflict:
            return jsonify(error="This donation is no longer available for acceptance."), 409
        except DuplicateKeyError:
            return jsonify(error="This donation has already been accepted."), 409
        except PyMongoError as error:
            if _is_transaction_conflict(error):
                return jsonify(error="Another NGO reserved this donation first."), 409
            raise
        return jsonify(message="Donation accepted and connection created.")

    @app.get("/api/connections")
    @app.get("/api/deliveries")
    @require_user("ngo", "donor")
    def list_connections(user):
        database = get_database()
        _expire_due_reservations(database)
        if user["role"] == "ngo":
            query = {"ngo_id": user["id"]}
        else:
            donation_ids = [
                item["_id"] for item in database.donations.find(
                    {"donor_id": user["id"]}, {"_id": 1}
                )
            ]
            query = {"$or": [
                {"donor_id": user["id"]},
                {"donation_id": {"$in": donation_ids}},
            ]}
        results = []
        for connection in database.deliveries.find(query).sort("updated_at", -1).limit(200):
            donation = database.donations.find_one({"_id": connection["donation_id"]})
            if not donation:
                continue
            donor = database.users.find_one({"_id": donation["donor_id"]})
            ngo = database.users.find_one({"_id": connection["ngo_id"]})
            ngo_profile = database.ngos.find_one({"user_id": connection["ngo_id"]}) or {}
            item = as_json(connection)
            current_status = _connection_status(connection)
            private_contacts_visible = current_status != "expired"
            item.update({
                "donation_id": donation["_id"],
                "donation_status": _donation_status(donation),
                "food_name": donation["food_name"],
                "category": donation["category"],
                "quantity": donation["quantity"],
                "unit": donation["unit"],
                "description": donation.get("description", donation.get("notes", "")),
                "pickup_address": donation["pickup_address"],
                "image_name": donation.get("image_name", ""),
                "expires_at": _iso(donation["expires_at"]),
                "available_pickup_at": _iso(donation.get("pickup_at")),
                "donor_name": (donor or {}).get("name", ""),
                "ngo_name": (ngo or {}).get("name", ""),
                "ngo_address": ngo_profile.get("address", ""),
                "ngo_description": ngo_profile.get("description", ""),
                "status": current_status,
                "accepted_at": _iso(
                    connection.get("accepted_at")
                    or donation.get("accepted_at")
                    or connection.get("created_at")
                    or connection.get("updated_at")
                ),
                "completed_at": _iso(
                    connection.get("completed_at") or connection.get("delivered_at")
                ),
                "collected_at": _iso(connection.get("collected_at")),
                "pickup_duration_minutes": connection.get("pickup_duration_minutes"),
                "pickup_deadline": _iso(connection.get("pickup_deadline")),
                "reservation_history": connection.get("reservation_history", []),
            })
            if private_contacts_visible:
                item.update({
                    "donor_email": (donor or {}).get("email", ""),
                    "donor_phone": (donor or {}).get("phone", ""),
                    "ngo_email": (ngo or {}).get("email", ""),
                    "ngo_phone": (ngo or {}).get("phone", ""),
                })
            results.append(item)
        return jsonify(connections=results)

    @app.post("/api/connections/<int:connection_id>/collect")
    @app.patch("/api/connections/<int:connection_id>")
    @app.patch("/api/deliveries/<int:connection_id>")
    @require_user("ngo")
    def update_connection(user, connection_id):
        if request.method != "POST" and _request_data().get("status") not in {"completed", "collected"}:
            return jsonify(error="The only available connection update is completed."), 400
        database = get_database()
        _expire_due_reservations(database)
        now = datetime.now(timezone.utc)
        with transaction(database) as mongo_session:
            connection = database.deliveries.find_one(
                {"_id": connection_id, "ngo_id": user["id"]},
                session=mongo_session,
            )
            if not connection:
                return jsonify(error="Connection not found."), 404
            connection_status = _connection_status(connection)
            if connection_status in {"collected", "completed"}:
                return jsonify(error="This donation has already been collected."), 409
            is_reservation = connection_status == "reserved"
            deadline = connection.get("pickup_deadline")
            if is_reservation and (not deadline or _parse_datetime(deadline) <= now):
                return jsonify(error="The pickup deadline has passed; this reservation has expired."), 409
            donation = database.donations.find_one(
                {"_id": connection["donation_id"]},
                session=mongo_session,
            )
            eligible_statuses = {"reserved"} if is_reservation else {"accepted", "connected", "in_transit"}
            if not donation or donation["status"] not in eligible_statuses:
                return jsonify(error="The donation is not in an active connection."), 409
            new_status = "collected" if is_reservation else "completed"
            collection_history = _reservation_history_entry(connection, new_status, now)
            result = database.deliveries.update_one(
                {
                    "_id": connection_id,
                    "ngo_id": user["id"],
                    "status": connection["status"],
                    **({"pickup_deadline": {"$gt": now}} if is_reservation else {}),
                },
                {
                    "$set": {
                        "status": new_status,
                        "collected_at": now,
                        "completed_at": now,
                        "delivered_at": now,
                        "updated_at": now,
                    },
                    "$push": {"reservation_history": collection_history},
                },
                session=mongo_session,
            )
            if not result.modified_count:
                return jsonify(error="The pickup deadline passed or reservation changed; refresh and try again."), 409
            donation_update = database.donations.update_one(
                {
                    "_id": donation["_id"],
                    "status": donation["status"],
                    **({"accepted_by": user["id"], "pickup_deadline": {"$gt": now}} if is_reservation else {}),
                },
                {"$set": {
                    "status": new_status,
                    "collected_at": now,
                    "completed_at": now,
                }},
                session=mongo_session,
            )
            if not donation_update.modified_count:
                raise MatchConflict()
            donor_id = connection.get("donor_id", donation["donor_id"])
            _insert_notification(
                database,
                donor_id,
                "Food handover completed and marked collected.",
                "handover_collected",
                donation["_id"],
                mongo_session,
                now,
            )
            _insert_notification(
                database,
                user["id"],
                "Food collection confirmed successfully.",
                "donation_collected",
                donation["_id"],
                mongo_session,
                now,
            )
        return jsonify(message="Food collection confirmed.")

    @app.get("/api/notifications")
    @require_user("donor", "ngo")
    def list_notifications(user):
        database = get_database()
        notifications = [
            as_json(item)
            for item in database.notifications.find({"user_id": user["id"]})
            .sort("created_at", -1)
            .limit(50)
        ]
        unread_count = database.notifications.count_documents({
            "user_id": user["id"],
            "is_read": False,
        })
        return jsonify(notifications=notifications, unread_count=unread_count)

    @app.post("/api/notifications/<int:notification_id>/read")
    @require_user("donor", "ngo")
    def mark_notification_read(user, notification_id):
        database = get_database()
        result = database.notifications.update_one(
            {"_id": notification_id, "user_id": user["id"], "is_read": False},
            {"$set": {"is_read": True}},
        )
        if not result.matched_count and not database.notifications.find_one({
            "_id": notification_id,
            "user_id": user["id"],
            "is_read": True,
        }):
            return jsonify(error="Notification not found."), 404
        return jsonify(message="Notification marked as read.")

    @app.get("/api/dashboard/stats")
    @require_user("donor", "ngo")
    def dashboard_stats(user):
        database = get_database()
        _expire_due_reservations(database)
        if user["role"] == "donor":
            donations = list(database.donations.find(
                {"donor_id": user["id"]},
                {"status": 1},
            ))
            statuses = [_donation_status(item) for item in donations]
            return jsonify(stats={
                "total_donations": len(donations),
                "pending_donations": statuses.count("pending") + statuses.count("available"),
                "accepted_donations": statuses.count("accepted") + statuses.count("reserved") + statuses.count("connected"),
                "completed_donations": statuses.count("completed") + statuses.count("collected"),
            })
        connections = list(database.deliveries.find({"ngo_id": user["id"]}, {"status": 1}))
        available_food = database.donations.count_documents({
            "status": {"$in": ["pending", "available"]},
            "expires_at": {"$gt": datetime.now(timezone.utc)},
        })
        return jsonify(stats={
            "available_food": available_food,
            "accepted_donations": sum(_connection_status(item) in {"reserved", "connected"} for item in connections),
            "pending_requests": database.requests.count_documents({"ngo_id": user["id"], "status": "open"}),
            "completed_collections": sum(_connection_status(item) in {"completed", "collected"} for item in connections),
        })

    @app.get("/api/tracking/<int:donation_id>")
    def tracking(donation_id):
        user = current_user()
        database = get_database()
        _expire_due_reservations(database)
        donation = database.donations.find_one({"_id": donation_id})
        if not donation:
            return jsonify(error="Donation not found."), 404
        connection = database.deliveries.find_one({"donation_id": donation_id})
        if not user or user["role"] not in {"donor", "ngo"} or (
            (user["role"] == "donor" and user["id"] != donation["donor_id"])
            or (user["role"] == "ngo" and (
                not connection
                or user["id"] != connection["ngo_id"]
                or _connection_status(connection) == "expired"
            ))
        ):
            return jsonify(error="Sign in with an associated account to view tracking."), 403
        donor = database.users.find_one({"_id": donation["donor_id"]})
        ngo = database.users.find_one({"_id": connection["ngo_id"]}) if connection else None
        ngo_profile = database.ngos.find_one({"user_id": connection["ngo_id"]}) if connection else None
        result = _donation_json(donation)
        active_connection = connection and _connection_status(connection) != "expired"
        result.update({
            "donor_name": (donor or {}).get("name", ""),
            "ngo_name": (
                (connection or {}).get("ngo_name")
                or (ngo_profile or {}).get("organization_name")
                or (ngo or {}).get("name")
            ),
            "connection_status": _connection_status(connection) if connection else None,
            "accepted_at": _iso(
                (connection or {}).get("accepted_at")
                or (connection or {}).get("updated_at")
            ),
            "completed_at": _iso(
                (connection or {}).get("completed_at")
                or (connection or {}).get("delivered_at")
            ),
            "ngo_address": (ngo_profile or {}).get("address", ""),
            "donor_phone": (donor or {}).get("phone", "") if active_connection else "",
            "ngo_phone": (ngo or {}).get("phone", "") if active_connection else "",
            "pickup_duration_minutes": (connection or {}).get("pickup_duration_minutes"),
            "pickup_deadline": _iso((connection or {}).get("pickup_deadline")),
            "collected_at": _iso((connection or {}).get("collected_at")),
        })
        return jsonify(tracking=result)

    @app.get("/api/analytics")
    def analytics():
        database = get_database()
        donations = list(database.donations.find({}, {"category": 1, "status": 1, "quantity": 1, "donor_id": 1}))
        completed = [item for item in donations if _donation_status(item) in {"completed", "collected"}]
        completed_quantity = sum(float(item["quantity"]) for item in completed)
        available = database.donations.count_documents({
            "status": {"$in": ["pending", "available"]},
            "expires_at": {"$gt": datetime.now(timezone.utc)},
        })
        in_transit = database.deliveries.count_documents({
            "status": {"$nin": ["completed", "collected", "expired"]},
        })
        categories = Counter(item["category"] for item in donations)
        statuses = Counter(_donation_status(item) for item in donations)
        stats = {
            "donations": len(donations),
            "completed_quantity": completed_quantity,
            "donors": len({item["donor_id"] for item in completed}),
            "available_donations": available,
            "ngos": database.ngos.count_documents({}),
            "in_transit": in_transit,
            "meals_estimate": int(completed_quantity * 2),
        }
        return jsonify(
            stats=stats,
            categories=[{"category": key, "count": value} for key, value in categories.most_common()],
            statuses=[{"status": key, "count": value} for key, value in sorted(statuses.items())],
        )

    @app.post("/api/feedback")
    def feedback():
        data = _request_data()
        name, email, message = [str(data.get(key, "")).strip() for key in ("name", "email", "message")]
        if not name or "@" not in email or len(message) < 5:
            return jsonify(error="Enter your name, a valid email, and a message of at least 5 characters."), 400
        user = current_user()
        database = get_database()
        feedback_id = next_id(database, "feedback")
        database.feedback.insert_one({
            "_id": feedback_id,
            "user_id": user["id"] if user else None,
            "name": name,
            "email": email,
            "message": message,
            "created_at": datetime.now(timezone.utc),
        })
        return jsonify(message="Thanks — your message has been received."), 201

    @app.post("/api/safety")
    @app.get("/api/safety")
    def safety_guidance():
        data = _request_data() if request.method == "POST" else request.args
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
        except (ValueError, TypeError):
            messages.append("A preparation or expiry time could not be read. Check the entered date and time.")
        return jsonify(
            guidance=" ".join(messages),
            warning="This assistant provides general guidance only and cannot certify food as safe. Follow local regulations and let the receiving organization inspect it.",
        )

    @app.get("/api/admin/dashboard")
    @require_user("admin")
    def admin_dashboard(user):
        database = get_database()
        latest_users = []
        for document in database.users.find(
            {"role": {"$in": ["donor", "ngo", "admin"]}},
            {"name": 1, "email": 1, "role": 1, "created_at": 1},
        ).sort("created_at", -1).limit(10):
            latest_users.append(as_json(document))
        latest_donations = []
        for document in database.donations.find({}).sort("created_at", -1).limit(10):
            latest_donations.append(_donation_json(document))
        latest_feedback = [
            as_json(document)
            for document in database.feedback.find({}).sort("created_at", -1).limit(10)
        ]
        return jsonify(
            stats={
                "users": database.users.count_documents({"role": {"$in": ["donor", "ngo", "admin"]}}),
                "donations": database.donations.count_documents({}),
                "open_requests": database.requests.count_documents({"status": "open"}),
                "active_deliveries": database.deliveries.count_documents({"status": {"$ne": "completed"}}),
            },
            users=latest_users,
            donations=latest_donations,
            feedback=latest_feedback,
        )

    @app.errorhandler(413)
    def too_large(_error):
        return jsonify(error="Image upload exceeds the 5 MB limit."), 413

    _start_reservation_expiry_worker(app)
    return app


def _request_data():
    if request.files:
        return request.form
    value = request.get_json(silent=True)
    return value if isinstance(value, dict) else {}


def _command_database():
    try:
        return get_database()
    except MongoUnavailable as error:
        raise click.ClickException(str(error)) from error
    except PyMongoError as error:
        raise click.ClickException("MongoDB is unavailable. Verify Atlas connectivity and database permissions.") from error


def _matching_ngos(database, mongo_session=None):
    ngos = []
    for profile in database.ngos.find({}, session=mongo_session):
        account = database.users.find_one({"_id": profile["user_id"]}, session=mongo_session)
        if not account:
            continue
        ngos.append({
            **profile,
            "user_id": profile["user_id"],
            "name": account["name"],
        })
    return ngos


def _insert_notification(database, user_id, message, notification_type, donation_id, mongo_session, created_at):
    database.notifications.insert_one({
        "_id": next_id(database, "notifications", mongo_session),
        "user_id": user_id,
        "message": message,
        "notification_type": notification_type,
        "related_donation_id": donation_id,
        "is_read": False,
        "created_at": created_at,
    }, session=mongo_session)


def _pickup_duration_minutes(data):
    value = data.get("pickup_duration_minutes")
    if isinstance(value, bool):
        return None
    try:
        duration = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return duration if duration in PICKUP_DURATIONS_MINUTES else None


def _is_transaction_conflict(error):
    has_error_label = getattr(error, "has_error_label", None)
    return (
        getattr(error, "code", None) in {112, 251}
        or (callable(has_error_label) and has_error_label("TransientTransactionError"))
    )


def _reservation_history_entry(connection, status, changed_at):
    return {
        "ngo_id": connection.get("ngo_id"),
        "ngo_name": connection.get("ngo_name", ""),
        "accepted_at": connection.get("accepted_at") or changed_at,
        "pickup_duration_minutes": connection.get("pickup_duration_minutes"),
        "pickup_deadline": connection.get("pickup_deadline"),
        "status": status,
        "changed_at": changed_at,
    }


def _expire_due_reservations(database, now=None):
    now = now or datetime.now(timezone.utc)
    candidates = list(database.deliveries.find(
        {"status": "reserved", "pickup_deadline": {"$lte": now}},
        {"_id": 1},
    ).limit(100))
    expired_count = 0
    for candidate in candidates:
        try:
            if _expire_one_reservation(database, candidate["_id"], now):
                expired_count += 1
        except PyMongoError as error:
            if _is_transaction_conflict(error):
                continue
            raise
    return expired_count


def _expire_one_reservation(database, reservation_id, now):
    with transaction(database) as mongo_session:
        reservation_snapshot = database.deliveries.find_one(
            {
                "_id": reservation_id,
                "status": "reserved",
                "pickup_deadline": {"$lte": now},
            },
            session=mongo_session,
        )
        if not reservation_snapshot:
            return False
        reservation = database.deliveries.find_one_and_update(
            {
                "_id": reservation_id,
                "status": "reserved",
                "pickup_deadline": {"$lte": now},
            },
            {
                "$set": {"status": "expired", "expired_at": now, "updated_at": now},
                "$push": {
                    "reservation_history": _reservation_history_entry(
                        reservation_snapshot, "expired", now
                    ),
                },
            },
            session=mongo_session,
            return_document=ReturnDocument.AFTER,
        )
        if not reservation:
            return False
        donation_update = database.donations.update_one(
            {
                "_id": reservation["donation_id"],
                "status": "reserved",
                "accepted_by": reservation["ngo_id"],
                "pickup_deadline": {"$lte": now},
            },
            {
                "$set": {"status": "available"},
                "$unset": {
                    "accepted_by": "",
                    "accepted_at": "",
                    "pickup_duration_minutes": "",
                    "pickup_deadline": "",
                },
            },
            session=mongo_session,
        )
        if not donation_update.modified_count:
            raise MatchConflict()

        database.matches.update_many(
            {
                "donation_id": reservation["donation_id"],
                "status": {"$in": ["accepted", "rejected"]},
            },
            {"$set": {"status": "recommended"}},
            session=mongo_session,
        )
        donor_id = reservation["donor_id"]
        ngo_id = reservation["ngo_id"]
        donation = database.donations.find_one(
            {"_id": reservation["donation_id"]},
            session=mongo_session,
        )
        ngo_profile = database.ngos.find_one({"user_id": ngo_id}, session=mongo_session) or {}
        ngo_name = reservation.get("ngo_name") or ngo_profile.get("organization_name", "the NGO")
        _insert_notification(
            database,
            donor_id,
            f"The pickup deadline with {ngo_name} expired. This donation is available to other NGOs again.",
            "pickup_expired",
            reservation["donation_id"],
            mongo_session,
            now,
        )
        _insert_notification(
            database,
            ngo_id,
            f"The pickup deadline expired for {donation['food_name']}. The donation has been released to other NGOs.",
            "pickup_expired",
            reservation["donation_id"],
            mongo_session,
            now,
        )
        return True


def _reservation_expiry_worker(app, database, stop_event):
    with app.app_context():
        while not stop_event.is_set():
            try:
                _expire_due_reservations(database)
            except PyMongoError as error:
                app.logger.error(
                    "Reservation expiry worker failed: error_type=%s code=%s",
                    type(error).__name__,
                    getattr(error, "code", None),
                )
            except MatchConflict:
                app.logger.error("Reservation expiry could not release an inconsistent donation record.")
            if stop_event.wait(RESERVATION_EXPIRY_POLL_SECONDS):
                break


def _start_reservation_expiry_worker(app):
    if app.config.get("TESTING") or app.extensions.get("reservation_expiry_thread"):
        return
    database = app.extensions.get("mongo_database")
    if database is None:
        return
    stop_event = threading.Event()
    worker = threading.Thread(
        target=_reservation_expiry_worker,
        args=(app, database, stop_event),
        name="food-donation-reservation-expiry",
        daemon=True,
    )
    app.extensions["reservation_expiry_stop_event"] = stop_event
    app.extensions["reservation_expiry_thread"] = worker
    worker.start()


def _accept_donation(
    database, donation_id, ngo_user, pickup_duration_minutes, mongo_session, match_id=None
):
    now = datetime.now(timezone.utc)
    donation = database.donations.find_one({"_id": donation_id}, session=mongo_session)
    if (not donation or donation.get("status") not in {"pending", "available"}
            or _parse_datetime(donation["expires_at"]) <= now):
        raise MatchConflict()

    pickup_deadline = now + timedelta(minutes=pickup_duration_minutes)
    if _parse_datetime(donation["expires_at"]) <= pickup_deadline:
        raise PickupWindowConflict()
    reserved_donation = database.donations.find_one_and_update(
        {
            "_id": donation_id,
            "status": donation["status"],
            "expires_at": {"$gt": pickup_deadline},
        },
        {"$set": {
            "status": "reserved",
            "accepted_by": ngo_user["id"],
            "accepted_at": now,
            "pickup_duration_minutes": pickup_duration_minutes,
            "pickup_deadline": pickup_deadline,
        }},
        session=mongo_session,
        return_document=ReturnDocument.AFTER,
    )
    if not reserved_donation:
        raise MatchConflict()

    ngo_profile = database.ngos.find_one({"user_id": ngo_user["id"]}, session=mongo_session) or {}
    ngo_name = ngo_profile.get("organization_name") or ngo_user["name"]
    reservation_fields = {
        "donation_id": donation_id,
        "donor_id": donation["donor_id"],
        "ngo_id": ngo_user["id"],
        "ngo_name": ngo_name,
        "status": "reserved",
        "pickup_at": donation.get("pickup_at"),
        "delivered_at": None,
        "accepted_at": now,
        "reserved_at": now,
        "pickup_duration_minutes": pickup_duration_minutes,
        "pickup_deadline": pickup_deadline,
        "completed_at": None,
        "collected_at": None,
        "updated_at": now,
    }
    existing_reservation = database.deliveries.find_one(
        {"donation_id": donation_id}, session=mongo_session
    )
    if existing_reservation:
        if existing_reservation.get("status") != "expired":
            raise MatchConflict()
        updated_reservation = database.deliveries.update_one(
            {"_id": existing_reservation["_id"], "status": "expired"},
            {
                "$set": reservation_fields,
                "$unset": {"expired_at": ""},
            },
            session=mongo_session,
        )
        if not updated_reservation.modified_count:
            raise MatchConflict()
    else:
        database.deliveries.insert_one({
            "_id": next_id(database, "deliveries", mongo_session),
            **reservation_fields,
        }, session=mongo_session)

    if match_id is not None:
        match_result = database.matches.update_one(
            {"_id": match_id, "ngo_id": ngo_user["id"], "status": "recommended"},
            {"$set": {"status": "accepted"}},
            session=mongo_session,
        )
        if not match_result.modified_count:
            raise MatchConflict()
    else:
        database.matches.update_one(
            {"donation_id": donation_id, "ngo_id": ngo_user["id"], "status": "recommended"},
            {"$set": {"status": "accepted"}},
            session=mongo_session,
        )
    database.matches.update_many(
        {"donation_id": donation_id, "ngo_id": {"$ne": ngo_user["id"]}, "status": "recommended"},
        {"$set": {"status": "rejected"}},
        session=mongo_session,
    )

    _insert_notification(
        database,
        donation["donor_id"],
        f"Good news! {ngo_name} reserved your food and plans to collect it within {pickup_duration_minutes} minutes.",
        "donation_reserved",
        donation_id,
        mongo_session,
        now,
    )
    _insert_notification(
        database,
        donation["donor_id"],
        f"Your food donation is now connected with {ngo_name}.",
        "donation_connected",
        donation_id,
        mongo_session,
        now,
    )
    _insert_notification(
        database,
        ngo_user["id"],
        f"{donation['food_name']} is reserved for you. Collect it by {_iso(pickup_deadline)}.",
        "donation_reserved",
        donation_id,
        mongo_session,
        now,
    )


def _donation_status(donation):
    status = donation.get("status", "pending")
    if status == "in_transit":
        return "connected"
    if status == "completed":
        return "collected"
    return status


def _donation_json(donation):
    result = as_json(donation)
    result["status"] = _donation_status(donation)
    result["description"] = donation.get("description", donation.get("notes", ""))
    result["image"] = donation.get("image_name", "")
    return result


def _connection_status(connection):
    if not connection:
        return "connected"
    status = connection.get("status", "connected")
    if status == "completed":
        return "collected"
    return status


def _number(value, fallback=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _point(latitude, longitude):
    return {"type": "Point", "coordinates": [longitude, latitude]}


def _parse_datetime(value):
    if isinstance(value, datetime):
        result = value
    else:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def _iso(value):
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


app = create_app({"MONGODB_DEFER_INITIALIZATION": False})


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
