import math
import os
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import wraps

import click
from flask import Flask, abort, jsonify, redirect, render_template, request, session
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
DONATION_STATUSES = {"available", "accepted", "in_transit", "completed", "cancelled"}


class MatchConflict(Exception):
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
        app.logger.error("MongoDB request failed (%s).", type(error).__name__)
        return jsonify(error="The database service is temporarily unavailable. Please try again."), 503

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
        if not user:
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
            "login", "signup", "donor", "ngo", "volunteer", "admin", "matching",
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
            "volunteer": {"volunteer"},
            "admin": {"admin"},
            "matching": {"donor", "ngo"},
            "tracking": {"donor", "ngo", "volunteer"},
            "profile": {"donor", "ngo", "volunteer", "admin"},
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
            {"status": "available", "expires_at": {"$gt": datetime.now(timezone.utc)}},
            {"food_name": 1, "category": 1, "quantity": 1, "unit": 1, "expires_at": 1},
        ).sort("expires_at", 1).limit(3)
        return jsonify(donations=[as_json(row) for row in rows])

    @app.post("/api/donations")
    @require_user("donor")
    def create_donation(user):
        data = _request_data()
        required = ("food_name", "category", "quantity", "unit", "prepared_at", "expires_at", "pickup_address")
        if any(not str(data.get(field, "")).strip() for field in required):
            return jsonify(error="Complete all required donation fields."), 400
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
            expires_at = _parse_datetime(data["expires_at"])
            if expires_at <= prepared_at or expires_at <= datetime.now(timezone.utc):
                raise ValueError()
        except (ValueError, TypeError):
            return jsonify(error="Expiry must be a future time after the preparation time."), 400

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
            "expires_at": expires_at,
            "pickup_address": str(data["pickup_address"]).strip(),
            "latitude": latitude,
            "longitude": longitude,
            "image_name": image_name,
            "notes": str(data.get("notes", "")).strip(),
            "status": "available",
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
        public_recommendations = [
            {
                key: match[key]
                for key in ("name", "score", "distance_km", "reasons")
            }
            for match in recommendations
        ]
        return jsonify(donation_id=donation_id, recommendations=public_recommendations), 201

    @app.get("/api/donations")
    @require_user("donor", "ngo", "volunteer")
    def list_donations(user):
        database = get_database()
        query = {"status": {"$ne": "cancelled"}}
        status = request.args.get("status", "")
        if status:
            if status not in DONATION_STATUSES:
                return jsonify(error="Choose a valid donation status."), 400
            query["status"] = status
        now = datetime.now(timezone.utc)
        if user["role"] == "donor":
            query["donor_id"] = user["id"]
        elif user["role"] == "ngo":
            delivery_ids = [item["donation_id"] for item in database.deliveries.find({"ngo_id": user["id"]}, {"donation_id": 1})]
            query["$or"] = [
                {"status": "available", "expires_at": {"$gt": now}},
                {"_id": {"$in": delivery_ids}},
            ]
        else:
            delivery_ids = [
                item["donation_id"]
                for item in database.deliveries.find({"volunteer_id": user["id"]}, {"donation_id": 1})
            ]
            query["$or"] = [
                {"status": "accepted", "expires_at": {"$gt": now}},
                {"_id": {"$in": delivery_ids}},
            ]
        category = request.args.get("category", "").strip().lower()
        if category:
            if category not in FOOD_CATEGORIES:
                return jsonify(error="Choose a supported food category."), 400
            query["category"] = category
        term = request.args.get("q", "").strip()
        if term:
            query["$and"] = [
                {"$or": [
                    {"food_name": {"$regex": re.escape(term), "$options": "i"}},
                    {"pickup_address": {"$regex": re.escape(term), "$options": "i"}},
                    {"donor_name": {"$regex": re.escape(term), "$options": "i"}},
                ]}
            ]
        donations = list(database.donations.find(query).sort("created_at", -1).limit(200))
        return jsonify(donations=[as_json(donation) for donation in donations])

    @app.get("/api/donations/nearby")
    @require_user("donor", "ngo", "volunteer")
    def nearby_donations(user):
        database = get_database()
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
            "status": "available",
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
        return jsonify(donations=[as_json(row) for row in rows])

    @app.get("/api/locations")
    @require_user("ngo")
    def network_locations(user):
        database = get_database()
        locations = []
        donations = database.donations.find({
            "status": "available",
            "latitude": {"$ne": None},
            "longitude": {"$ne": None},
        })
        locations.extend({
            "type": "donation",
            "name": item["food_name"],
            "category": item["category"],
            "latitude": item["latitude"],
            "longitude": item["longitude"],
            "pickup_address": item["pickup_address"],
        } for item in donations)
        for profile in database.donors.find({"latitude": {"$ne": None}, "longitude": {"$ne": None}}):
            account = database.users.find_one({"_id": profile["user_id"]}, {"name": 1})
            if account:
                locations.append({
                    "type": "donor", "name": account["name"], "category": "",
                    "latitude": profile["latitude"], "longitude": profile["longitude"],
                    "pickup_address": profile.get("address", ""),
                })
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
            {"_id": donation_id, "donor_id": user["id"], "status": "available"},
            {"$set": {"status": "cancelled"}},
        )
        if result.modified_count:
            return jsonify(message="Donation cancelled.")
        donation = database.donations.find_one({"_id": donation_id, "donor_id": user["id"]})
        if not donation:
            return jsonify(error="Donation not found."), 404
        return jsonify(error="Only available donations can be cancelled."), 409

    @app.get("/api/matches")
    @require_user("donor", "ngo")
    def list_matches(user):
        database = get_database()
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
                donation["status"] != "available"
                or _parse_datetime(donation["expires_at"]) <= datetime.now(timezone.utc)
            ):
                continue
            donor = database.users.find_one({"_id": donation["donor_id"]})
            ngo = database.users.find_one({"_id": match["ngo_id"]})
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
                "donor_email": (donor or {}).get("email", ""),
                "donor_phone": (donor or {}).get("phone", ""),
                "ngo_name": (ngo or {}).get("name", ""),
                "ngo_email": (ngo or {}).get("email", ""),
            })
            results.append(item)
        return jsonify(matches=results)

    @app.post("/api/matches/<int:match_id>/<action>")
    @require_user("ngo")
    def decide_match(user, match_id, action):
        if action not in {"accept", "reject"}:
            return jsonify(error="Action must be accept or reject."), 400
        database = get_database()
        try:
            with transaction(database) as mongo_session:
                match = database.matches.find_one(
                    {"_id": match_id, "ngo_id": user["id"]},
                    session=mongo_session,
                )
                if not match:
                    return jsonify(error="Match not found."), 404
                donation = database.donations.find_one(
                    {"_id": match["donation_id"]},
                    session=mongo_session,
                )
                if (match["status"] != "recommended" or not donation
                        or donation["status"] != "available"
                        or _parse_datetime(donation["expires_at"]) <= datetime.now(timezone.utc)):
                    return jsonify(error="This donation is no longer available for a decision."), 409
                if action == "reject":
                    database.matches.update_one(
                        {"_id": match_id, "status": "recommended"},
                        {"$set": {"status": "rejected"}},
                        session=mongo_session,
                    )
                    return jsonify(message="Recommendation declined.")
                donation_result = database.donations.update_one(
                    {"_id": donation["_id"], "status": "available"},
                    {"$set": {"status": "accepted"}},
                    session=mongo_session,
                )
                if not donation_result.modified_count:
                    raise MatchConflict()
                match_result = database.matches.update_one(
                    {"_id": match_id, "status": "recommended"},
                    {"$set": {"status": "accepted"}},
                    session=mongo_session,
                )
                if not match_result.modified_count:
                    database.donations.update_one(
                        {"_id": donation["_id"], "status": "accepted"},
                        {"$set": {"status": "available"}},
                        session=mongo_session,
                    )
                    raise MatchConflict()
                delivery_id = next_id(database, "deliveries", mongo_session)
                database.deliveries.insert_one(
                    {
                        "_id": delivery_id,
                        "donation_id": donation["_id"],
                        "ngo_id": user["id"],
                        "volunteer_id": None,
                        "status": "awaiting_volunteer",
                        "pickup_at": None,
                        "delivered_at": None,
                        "updated_at": datetime.now(timezone.utc),
                    },
                    session=mongo_session,
                )
        except MatchConflict:
            return jsonify(error="This donation is no longer available for a decision."), 409
        return jsonify(message="Donation accepted. It is now available for volunteer pickup.")

    @app.get("/api/deliveries")
    @require_user("ngo", "volunteer", "donor")
    def list_deliveries(user):
        database = get_database()
        if user["role"] == "ngo":
            query = {"ngo_id": user["id"]}
        elif user["role"] == "volunteer":
            query = {"$or": [{"volunteer_id": user["id"]}, {"volunteer_id": None}]}
        else:
            donation_ids = [
                item["_id"] for item in database.donations.find({"donor_id": user["id"]}, {"_id": 1})
            ]
            query = {"donation_id": {"$in": donation_ids}}
        results = []
        for delivery in database.deliveries.find(query).sort("updated_at", -1).limit(200):
            donation = database.donations.find_one({"_id": delivery["donation_id"]})
            if not donation:
                continue
            donor = database.users.find_one({"_id": donation["donor_id"]})
            ngo = database.users.find_one({"_id": delivery["ngo_id"]})
            volunteer = database.users.find_one({"_id": delivery["volunteer_id"]}) if delivery["volunteer_id"] else None
            item = as_json(delivery)
            item.update({
                "food_name": donation["food_name"],
                "category": donation["category"],
                "quantity": donation["quantity"],
                "unit": donation["unit"],
                "pickup_address": donation["pickup_address"],
                "expires_at": _iso(donation["expires_at"]),
                "donor_name": (donor or {}).get("name", ""),
                "ngo_name": (ngo or {}).get("name", ""),
                "volunteer_name": (volunteer or {}).get("name", ""),
            })
            results.append(item)
        return jsonify(deliveries=results)

    @app.post("/api/deliveries/<int:delivery_id>/accept")
    @require_user("volunteer")
    def accept_delivery(user, delivery_id):
        database = get_database()
        with transaction(database) as mongo_session:
            volunteer = database.volunteers.find_one_and_update(
                {"user_id": user["id"], "available": True},
                {"$set": {"available": False}},
                return_document=False,
                session=mongo_session,
            )
            if not volunteer:
                return jsonify(error="You are unavailable or have already claimed a delivery task."), 409
            result = database.deliveries.update_one(
                {
                    "_id": delivery_id,
                    "status": "awaiting_volunteer",
                    "volunteer_id": None,
                },
                {
                    "$set": {
                        "volunteer_id": user["id"],
                        "status": "assigned",
                        "updated_at": datetime.now(timezone.utc),
                    }
                },
                session=mongo_session,
            )
            if not result.modified_count:
                database.volunteers.update_one(
                    {"user_id": user["id"]},
                    {"$set": {"available": True}},
                    session=mongo_session,
                )
                return jsonify(error="This task has already been claimed or is unavailable."), 409
        return jsonify(message="Delivery task accepted.")

    @app.patch("/api/deliveries/<int:delivery_id>")
    @require_user("volunteer")
    def update_delivery(user, delivery_id):
        data = _request_data()
        next_status = data.get("status")
        transitions = {"assigned": "picked_up", "picked_up": "delivered", "delivered": "completed"}
        if next_status not in transitions.values():
            return jsonify(error="Choose a valid next delivery status."), 400
        database = get_database()
        with transaction(database) as mongo_session:
            delivery = database.deliveries.find_one(
                {"_id": delivery_id, "volunteer_id": user["id"]},
                session=mongo_session,
            )
            if not delivery or transitions.get(delivery["status"]) != next_status:
                return jsonify(error="Delivery status transition is not allowed."), 409
            now = datetime.now(timezone.utc)
            updates = {"status": next_status, "updated_at": now}
            if next_status == "picked_up":
                updates["pickup_at"] = now
            elif next_status in {"delivered", "completed"}:
                updates["delivered_at"] = now
            result = database.deliveries.update_one(
                {"_id": delivery_id, "status": delivery["status"], "volunteer_id": user["id"]},
                {"$set": updates},
                session=mongo_session,
            )
            if not result.modified_count:
                return jsonify(error="Delivery status transition is not allowed."), 409
            donation_status = "in_transit" if next_status == "picked_up" else (
                "completed" if next_status == "completed" else "accepted"
            )
            database.donations.update_one(
                {"_id": delivery["donation_id"]},
                {"$set": {"status": donation_status}},
                session=mongo_session,
            )
            if next_status == "completed":
                database.volunteers.update_one(
                    {"user_id": user["id"]},
                    {"$set": {"available": True}},
                    session=mongo_session,
                )
        return jsonify(message=f"Delivery updated to {next_status.replace('_', ' ')}.")

    @app.get("/api/tracking/<int:donation_id>")
    def tracking(donation_id):
        user = current_user()
        database = get_database()
        donation = database.donations.find_one({"_id": donation_id})
        if not donation:
            return jsonify(error="Donation not found."), 404
        delivery = database.deliveries.find_one({"donation_id": donation_id})
        if not user or (
            (user["role"] == "donor" and user["id"] != donation["donor_id"])
            or (user["role"] == "ngo" and (not delivery or user["id"] != delivery["ngo_id"]))
            or (user["role"] == "volunteer" and (not delivery or user["id"] != delivery["volunteer_id"]))
            or user["role"] == "admin"
        ):
            return jsonify(error="Sign in with an associated account to view tracking."), 403
        donor = database.users.find_one({"_id": donation["donor_id"]})
        ngo = database.users.find_one({"_id": delivery["ngo_id"]}) if delivery else None
        volunteer = database.users.find_one({"_id": delivery["volunteer_id"]}) if delivery and delivery["volunteer_id"] else None
        result = as_json(donation)
        result.update({
            "donor_name": (donor or {}).get("name", ""),
            "ngo_name": (ngo or {}).get("name"),
            "volunteer_name": (volunteer or {}).get("name"),
            "delivery_status": (delivery or {}).get("status"),
            "pickup_at": _iso((delivery or {}).get("pickup_at")),
            "delivered_at": _iso((delivery or {}).get("delivered_at")),
            "delivery_id": (delivery or {}).get("_id"),
            "ngo_id": (delivery or {}).get("ngo_id"),
            "volunteer_id": (delivery or {}).get("volunteer_id"),
        })
        return jsonify(tracking=result)

    @app.get("/api/analytics")
    def analytics():
        database = get_database()
        donations = list(database.donations.find({}, {"category": 1, "status": 1, "quantity": 1, "donor_id": 1}))
        completed = [item for item in donations if item["status"] == "completed"]
        completed_quantity = sum(float(item["quantity"]) for item in completed)
        available = database.donations.count_documents({
            "status": "available",
            "expires_at": {"$gt": datetime.now(timezone.utc)},
        })
        in_transit = database.deliveries.count_documents({
            "status": {"$in": ["assigned", "picked_up", "delivered"]},
        })
        categories = Counter(item["category"] for item in donations)
        statuses = Counter(item["status"] for item in donations)
        stats = {
            "donations": len(donations),
            "completed_quantity": completed_quantity,
            "donors": len({item["donor_id"] for item in completed}),
            "available_donations": available,
            "ngos": database.ngos.count_documents({}),
            "volunteers": database.volunteers.count_documents({"available": True}),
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
            {},
            {"name": 1, "email": 1, "role": 1, "created_at": 1},
        ).sort("created_at", -1).limit(10):
            latest_users.append(as_json(document))
        latest_donations = []
        for document in database.donations.find({}).sort("created_at", -1).limit(10):
            latest_donations.append(as_json(document))
        latest_feedback = [
            as_json(document)
            for document in database.feedback.find({}).sort("created_at", -1).limit(10)
        ]
        return jsonify(
            stats={
                "users": database.users.count_documents({}),
                "donations": database.donations.count_documents({}),
                "open_requests": database.requests.count_documents({"status": "open"}),
                "active_deliveries": database.deliveries.count_documents({
                    "status": {"$in": ["awaiting_volunteer", "assigned", "picked_up", "delivered"]},
                }),
            },
            users=latest_users,
            donations=latest_donations,
            feedback=latest_feedback,
        )

    @app.errorhandler(413)
    def too_large(_error):
        return jsonify(error="Image upload exceeds the 5 MB limit."), 413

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
    delivery_available = database.volunteers.count_documents({"available": True}, session=mongo_session) > 0
    for profile in database.ngos.find({}, session=mongo_session):
        account = database.users.find_one({"_id": profile["user_id"]}, session=mongo_session)
        if not account:
            continue
        ngos.append({
            **profile,
            "user_id": profile["user_id"],
            "name": account["name"],
            "email": account["email"],
            "phone": account.get("phone", ""),
            "delivery_available": delivery_available,
        })
    return ngos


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


app = create_app({"MONGODB_DEFER_INITIALIZATION": True})


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
