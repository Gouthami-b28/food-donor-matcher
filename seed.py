from datetime import datetime, timedelta, timezone

from werkzeug.security import generate_password_hash

from ai.matching_engine import score_match
from database.mongo import get_database, next_id


def seed_demo():
    database = get_database()
    if database.users.count_documents({}):
        return
    accounts = [
        ("Asha Patel", "donor@example.com", "donor"),
        ("Hope Community Kitchen", "ngo@example.com", "ngo"),
    ]
    now = datetime.now(timezone.utc)
    user_ids = {}
    for name, email, role in accounts:
        user_id = next_id(database, "users")
        user_ids[role] = user_id
        database.users.insert_one({
            "_id": user_id,
            "name": name,
            "email": email,
            "password_hash": generate_password_hash("DemoPass123!"),
            "role": role,
            "phone": "555-0100",
            "created_at": now,
        })

    point = {"type": "Point", "coordinates": [73.8567, 18.5204]}
    database.donors.insert_one({
        "user_id": user_ids["donor"],
        "address": "Central Kitchen, Pune",
        "latitude": 18.5204,
        "longitude": 73.8567,
        "location": point,
    })
    database.ngos.insert_one({
        "user_id": user_ids["ngo"],
        "organization_name": "Hope Community Kitchen",
        "description": "A neighborhood kitchen providing fresh meals to local families.",
        "food_categories": "all",
        "required_quantity": 20,
        "capacity": 100,
        "address": "Shivajinagar, Pune",
        "latitude": 18.5308,
        "longitude": 73.8475,
        "location": {"type": "Point", "coordinates": [73.8475, 18.5308]},
    })
    donation_id = next_id(database, "donations")
    donation = {
        "_id": donation_id,
        "donor_id": user_ids["donor"],
        "donor_name": "Asha Patel",
        "food_name": "Fresh vegetable meal boxes",
        "category": "prepared",
        "quantity": 30,
        "unit": "meals",
        "prepared_at": now,
        "pickup_at": now,
        "expires_at": now + timedelta(hours=12),
        "pickup_address": "Central Kitchen, Pune",
        "latitude": 18.5204,
        "longitude": 73.8567,
        "location": point,
        "image_name": "",
        "notes": "Demo donation — confirm handling details at pickup.",
        "description": "Freshly prepared vegetable meal boxes for local families.",
        "status": "pending",
        "created_at": now,
    }
    database.donations.insert_one(donation)
    ngo = {
        "food_categories": "all",
        "required_quantity": 20,
        "capacity": 100,
        "latitude": 18.5308,
        "longitude": 73.8475,
    }
    score, _, reasons = score_match(donation, ngo)
    database.matches.insert_one({
        "_id": next_id(database, "matches"),
        "donation_id": donation_id,
        "ngo_id": user_ids["ngo"],
        "score": score,
        "reasons": " | ".join(reasons),
        "status": "recommended",
        "created_at": now,
    })
