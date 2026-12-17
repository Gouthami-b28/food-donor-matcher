from contextlib import contextmanager
from datetime import timezone

from flask import current_app
from pymongo import ASCENDING, DESCENDING, GEOSPHERE, MongoClient, ReturnDocument
from pymongo.errors import PyMongoError


class MongoUnavailable(RuntimeError):
    pass


COLLECTION_VALIDATORS = {
    "users": {
        "bsonType": "object",
        "required": ["name", "email", "password_hash", "role", "phone", "created_at"],
        "properties": {
            "_id": {"bsonType": "int"},
            "name": {"bsonType": "string", "minLength": 1},
            "email": {"bsonType": "string", "minLength": 3},
            "password_hash": {"bsonType": "string", "minLength": 1},
            "role": {"enum": ["donor", "ngo", "volunteer", "admin"]},
            "phone": {"bsonType": "string"},
            "created_at": {"bsonType": "date"},
        },
    },
    "donors": {
        "bsonType": "object",
        "required": ["user_id", "address"],
        "properties": {
            "user_id": {"bsonType": "int"},
            "address": {"bsonType": "string"},
            "latitude": {"bsonType": ["double", "int", "null"]},
            "longitude": {"bsonType": ["double", "int", "null"]},
            "location": {"bsonType": "object"},
        },
    },
    "ngos": {
        "bsonType": "object",
        "required": ["user_id", "organization_name", "food_categories", "required_quantity", "capacity", "address"],
        "properties": {
            "user_id": {"bsonType": "int"},
            "organization_name": {"bsonType": "string", "minLength": 1},
            "food_categories": {"bsonType": "string", "minLength": 1},
            "required_quantity": {"bsonType": ["double", "int"]},
            "capacity": {"bsonType": ["double", "int"]},
            "address": {"bsonType": "string"},
            "latitude": {"bsonType": ["double", "int", "null"]},
            "longitude": {"bsonType": ["double", "int", "null"]},
            "location": {"bsonType": "object"},
        },
    },
    "volunteers": {
        "bsonType": "object",
        "required": ["user_id", "available"],
        "properties": {
            "user_id": {"bsonType": "int"},
            "available": {"bsonType": "bool"},
        },
    },
    "donations": {
        "bsonType": "object",
        "required": [
            "donor_id", "food_name", "category", "quantity", "unit", "prepared_at",
            "expires_at", "pickup_address", "image_name", "notes", "status", "created_at",
        ],
        "properties": {
            "_id": {"bsonType": "int"},
            "donor_id": {"bsonType": "int"},
            "food_name": {"bsonType": "string", "minLength": 1},
            "category": {"enum": ["produce", "dairy", "prepared", "bakery", "canned", "grains"]},
            "quantity": {"bsonType": ["double", "int"]},
            "unit": {"bsonType": "string", "minLength": 1},
            "prepared_at": {"bsonType": "date"},
            "expires_at": {"bsonType": "date"},
            "pickup_address": {"bsonType": "string", "minLength": 1},
            "latitude": {"bsonType": ["double", "int", "null"]},
            "longitude": {"bsonType": ["double", "int", "null"]},
            "location": {"bsonType": "object"},
            "image_name": {"bsonType": "string"},
            "notes": {"bsonType": "string"},
            "status": {"enum": ["available", "accepted", "in_transit", "completed", "cancelled"]},
            "created_at": {"bsonType": "date"},
        },
    },
    "requests": {
        "bsonType": "object",
        "required": ["ngo_id", "category", "quantity", "unit", "needed_by", "notes", "status", "created_at"],
        "properties": {
            "_id": {"bsonType": "int"},
            "ngo_id": {"bsonType": "int"},
            "category": {"enum": ["produce", "dairy", "prepared", "bakery", "canned", "grains"]},
            "quantity": {"bsonType": ["double", "int"]},
            "unit": {"bsonType": "string", "minLength": 1},
            "needed_by": {"bsonType": "date"},
            "notes": {"bsonType": "string"},
            "status": {"enum": ["open", "fulfilled", "closed"]},
            "created_at": {"bsonType": "date"},
        },
    },
    "matches": {
        "bsonType": "object",
        "required": ["donation_id", "ngo_id", "score", "reasons", "status", "created_at"],
        "properties": {
            "_id": {"bsonType": "int"},
            "donation_id": {"bsonType": "int"},
            "ngo_id": {"bsonType": "int"},
            "score": {"bsonType": ["double", "int"], "minimum": 0, "maximum": 100},
            "reasons": {"bsonType": "string"},
            "status": {"enum": ["recommended", "accepted", "rejected"]},
            "created_at": {"bsonType": "date"},
        },
    },
    "deliveries": {
        "bsonType": "object",
        "required": ["donation_id", "ngo_id", "volunteer_id", "status", "pickup_at", "delivered_at", "updated_at"],
        "properties": {
            "_id": {"bsonType": "int"},
            "donation_id": {"bsonType": "int"},
            "ngo_id": {"bsonType": "int"},
            "volunteer_id": {"bsonType": ["int", "null"]},
            "status": {"enum": ["awaiting_volunteer", "assigned", "picked_up", "delivered", "completed"]},
            "pickup_at": {"bsonType": ["date", "null"]},
            "delivered_at": {"bsonType": ["date", "null"]},
            "updated_at": {"bsonType": "date"},
        },
    },
    "feedback": {
        "bsonType": "object",
        "required": ["user_id", "name", "email", "message", "created_at"],
        "properties": {
            "_id": {"bsonType": "int"},
            "user_id": {"bsonType": ["int", "null"]},
            "name": {"bsonType": "string", "minLength": 1},
            "email": {"bsonType": "string", "minLength": 3},
            "message": {"bsonType": "string", "minLength": 5},
            "created_at": {"bsonType": "date"},
        },
    },
    "counters": {
        "bsonType": "object",
        "required": ["seq"],
        "properties": {"seq": {"bsonType": "int", "minimum": 0}},
    },
}


def initialize_database(database, apply_validators=True):
    existing = set(database.list_collection_names())
    for name, schema in COLLECTION_VALIDATORS.items():
        if name not in existing:
            options = {"validator": {"$jsonSchema": schema}} if apply_validators else {}
            database.create_collection(name, **options)

    database.users.create_index([("email", ASCENDING)], unique=True, name="users_email_unique")
    database.users.create_index([("role", ASCENDING), ("created_at", DESCENDING)], name="users_role_created")
    database.donors.create_index([("user_id", ASCENDING)], unique=True, name="donors_user_unique")
    database.donors.create_index([("location", GEOSPHERE)], name="donors_location_2dsphere")
    database.ngos.create_index([("user_id", ASCENDING)], unique=True, name="ngos_user_unique")
    database.ngos.create_index([("location", GEOSPHERE)], name="ngos_location_2dsphere")
    database.volunteers.create_index([("user_id", ASCENDING)], unique=True, name="volunteers_user_unique")
    database.volunteers.create_index([("available", ASCENDING)], name="volunteers_available")
    database.donations.create_index([("donor_id", ASCENDING), ("created_at", DESCENDING)], name="donations_donor_created")
    database.donations.create_index([("status", ASCENDING), ("expires_at", ASCENDING)], name="donations_status_expiry")
    database.donations.create_index([("category", ASCENDING), ("status", ASCENDING)], name="donations_category_status")
    database.donations.create_index([("location", GEOSPHERE)], name="donations_location_2dsphere")
    database.requests.create_index([("ngo_id", ASCENDING), ("created_at", DESCENDING)], name="requests_ngo_created")
    database.requests.create_index([("status", ASCENDING), ("needed_by", ASCENDING)], name="requests_status_needed")
    database.matches.create_index([("donation_id", ASCENDING), ("ngo_id", ASCENDING)], unique=True, name="matches_donation_ngo_unique")
    database.matches.create_index([("ngo_id", ASCENDING), ("status", ASCENDING), ("score", DESCENDING)], name="matches_ngo_score")
    database.deliveries.create_index([("donation_id", ASCENDING)], unique=True, name="deliveries_donation_unique")
    database.deliveries.create_index([("ngo_id", ASCENDING), ("updated_at", DESCENDING)], name="deliveries_ngo_updated")
    database.deliveries.create_index([("volunteer_id", ASCENDING), ("status", ASCENDING)], name="deliveries_volunteer_status")
    database.feedback.create_index([("created_at", DESCENDING)], name="feedback_created")


def initialize_app_database(app, force=False):
    if app.config.get("MONGODB_DEFER_INITIALIZATION") and not force:
        app.extensions["mongo_initialized"] = False
        app.extensions["mongo_database"] = None
        app.extensions["mongo_client"] = None
        return

    injected_database = app.config.get("MONGODB_DATABASE")
    if injected_database is not None:
        try:
            initialize_database(
                injected_database,
                apply_validators=not app.config.get("MONGODB_SKIP_VALIDATORS", False),
            )
        except PyMongoError:
            app.logger.error("MongoDB test database initialization failed.")
            app.extensions["mongo_database"] = None
            app.extensions["mongo_initialized"] = True
            return
        app.extensions["mongo_database"] = injected_database
        app.extensions["mongo_client"] = None
        app.extensions["mongo_initialized"] = True
        return

    uri = app.config.get("MONGODB_URI", "").strip()
    if not uri:
        app.logger.warning("MongoDB is not configured. Set MONGODB_URI in the project root .env file.")
        app.extensions["mongo_database"] = None
        app.extensions["mongo_client"] = None
        app.extensions["mongo_initialized"] = True
        return

    client = None
    try:
        client = MongoClient(
            uri,
            serverSelectionTimeoutMS=app.config["MONGODB_SERVER_SELECTION_TIMEOUT_MS"],
            connectTimeoutMS=app.config["MONGODB_CONNECT_TIMEOUT_MS"],
            appname="FoodDonorMatcher",
        )
        client.admin.command("ping")
        database_name = app.config.get("MONGODB_DB_NAME", "").strip()
        database = (
            client[database_name]
            if database_name
            else client.get_default_database(default="food_donor_matcher")
        )
        initialize_database(database)
    except (PyMongoError, ValueError, TypeError) as error:
        if client is not None:
            client.close()
        app.logger.error(
            "MongoDB startup failed (%s). Verify MONGODB_URI, Atlas network access, and database-user permissions.",
            type(error).__name__,
        )
        app.extensions["mongo_database"] = None
        app.extensions["mongo_client"] = None
        app.extensions["mongo_initialized"] = True
        return

    app.extensions["mongo_database"] = database
    app.extensions["mongo_client"] = client
    app.extensions["mongo_initialized"] = True


def get_database():
    if not current_app.extensions.get("mongo_initialized", False):
        initialize_app_database(current_app, force=True)
    database = current_app.extensions.get("mongo_database")
    if database is None:
        raise MongoUnavailable(
            "MongoDB is not configured or reachable. Check MONGODB_URI, Atlas network access, and database-user permissions."
        )
    return database


def next_id(database, sequence_name, session=None):
    result = database.counters.find_one_and_update(
        {"_id": sequence_name},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
        session=session,
    )
    return result["seq"]


@contextmanager
def transaction(database):
    try:
        session = database.client.start_session()
    except (NotImplementedError, AttributeError):
        yield None
        return
    with session:
        with session.start_transaction():
            yield session


def as_json(document):
    if document is None:
        return None
    result = dict(document)
    result["id"] = result.pop("_id")
    for key, value in result.items():
        if hasattr(value, "isoformat"):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            result[key] = value.isoformat()
    return result
