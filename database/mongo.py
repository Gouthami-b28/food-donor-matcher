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
            "role": {"enum": ["donor", "ngo", "admin"]},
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
            "description": {"bsonType": "string"},
            "latitude": {"bsonType": ["double", "int", "null"]},
            "longitude": {"bsonType": ["double", "int", "null"]},
            "location": {"bsonType": "object"},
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
            "pickup_at": {"bsonType": ["date", "null"]},
            "expires_at": {"bsonType": "date"},
            "description": {"bsonType": "string"},
            "pickup_address": {"bsonType": "string", "minLength": 1},
            "latitude": {"bsonType": ["double", "int", "null"]},
            "longitude": {"bsonType": ["double", "int", "null"]},
            "location": {"bsonType": "object"},
            "image_name": {"bsonType": "string"},
            "notes": {"bsonType": "string"},
            "status": {"enum": ["pending", "available", "accepted", "connected", "reserved", "in_transit", "completed", "collected", "cancelled"]},
            "created_at": {"bsonType": "date"},
            "accepted_by": {"bsonType": ["int", "null"]},
            "accepted_at": {"bsonType": ["date", "null"]},
            "pickup_duration_minutes": {"bsonType": ["int", "null"]},
            "pickup_deadline": {"bsonType": ["date", "null"]},
            "collected_at": {"bsonType": ["date", "null"]},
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
        "required": ["donation_id", "ngo_id", "status", "pickup_at", "delivered_at", "updated_at"],
        "properties": {
            "_id": {"bsonType": "int"},
            "donation_id": {"bsonType": "int"},
            "donor_id": {"bsonType": "int"},
            "ngo_id": {"bsonType": "int"},
            "status": {"bsonType": "string"},
            "pickup_at": {"bsonType": ["date", "null"]},
            "delivered_at": {"bsonType": ["date", "null"]},
            "accepted_at": {"bsonType": "date"},
            "completed_at": {"bsonType": ["date", "null"]},
            "collected_at": {"bsonType": ["date", "null"]},
            "reserved_at": {"bsonType": ["date", "null"]},
            "expired_at": {"bsonType": ["date", "null"]},
            "pickup_duration_minutes": {"bsonType": ["int", "null"]},
            "pickup_deadline": {"bsonType": ["date", "null"]},
            "ngo_name": {"bsonType": "string"},
            "reservation_history": {
                "bsonType": "array",
                "items": {
                    "bsonType": "object",
                    "required": ["ngo_id", "ngo_name", "accepted_at", "pickup_duration_minutes", "pickup_deadline", "status", "changed_at"],
                    "properties": {
                        "ngo_id": {"bsonType": "int"},
                        "ngo_name": {"bsonType": "string"},
                        "accepted_at": {"bsonType": "date"},
                        "pickup_duration_minutes": {"bsonType": "int"},
                        "pickup_deadline": {"bsonType": "date"},
                        "status": {"enum": ["expired", "collected"]},
                        "changed_at": {"bsonType": "date"},
                    },
                },
            },
            "updated_at": {"bsonType": "date"},
        },
    },
    "notifications": {
        "bsonType": "object",
        "required": ["user_id", "message", "notification_type", "is_read", "created_at"],
        "properties": {
            "_id": {"bsonType": "int"},
            "user_id": {"bsonType": "int"},
            "message": {"bsonType": "string", "minLength": 1},
            "notification_type": {"bsonType": "string", "minLength": 1},
            "related_donation_id": {"bsonType": ["int", "null"]},
            "is_read": {"bsonType": "bool"},
            "created_at": {"bsonType": "date"},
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
        elif apply_validators and name in {"users", "donations", "deliveries"}:
            database.command(
                "collMod",
                name,
                validator={"$jsonSchema": schema},
                validationLevel="moderate",
            )

    database.users.create_index([("email", ASCENDING)], unique=True, name="users_email_unique")
    database.users.create_index([("role", ASCENDING), ("created_at", DESCENDING)], name="users_role_created")
    database.donors.create_index([("user_id", ASCENDING)], unique=True, name="donors_user_unique")
    database.donors.create_index([("location", GEOSPHERE)], name="donors_location_2dsphere")
    database.ngos.create_index([("user_id", ASCENDING)], unique=True, name="ngos_user_unique")
    database.ngos.create_index([("location", GEOSPHERE)], name="ngos_location_2dsphere")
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
    database.deliveries.create_index([("donor_id", ASCENDING), ("updated_at", DESCENDING)], name="deliveries_donor_updated")
    database.deliveries.create_index([("status", ASCENDING), ("pickup_deadline", ASCENDING)], name="deliveries_reservation_deadline")
    database.notifications.create_index([("user_id", ASCENDING), ("is_read", ASCENDING), ("created_at", DESCENDING)], name="notifications_user_unread_created")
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
        details = getattr(error, "details", None)
        code_name = details.get("codeName") if isinstance(details, dict) else None
        app.logger.error(
            "MongoDB startup failed: error_type=%s code=%s code_name=%s. Verify connectivity, free disk space, and database permissions.",
            type(error).__name__,
            getattr(error, "code", None),
            code_name or "unknown",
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
