from datetime import datetime, timedelta, timezone

from werkzeug.security import generate_password_hash

from ai.matching_engine import score_match
from database.db import get_db


def seed_demo():
    with get_db() as db:
        if db.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
            return
        accounts = [
            ("Asha Patel", "donor@example.com", "donor", "Central Kitchen", "Pune"),
            ("Hope Community Kitchen", "ngo@example.com", "ngo", "all", "Pune"),
            ("Ravi Kumar", "volunteer@example.com", "volunteer", "", "Pune"),
        ]
        ids = {}
        for name, email, role, _, _ in accounts:
            cursor = db.execute(
                "INSERT INTO users(name,email,password_hash,role,phone) VALUES(?,?,?,?,?)",
                (name, email, generate_password_hash("DemoPass123!"), role, "555-0100"),
            )
            ids[role] = cursor.lastrowid
        db.execute("INSERT INTO donors(user_id,address,latitude,longitude) VALUES(?,?,?,?)",
                   (ids["donor"], "Central Kitchen, Pune", 18.5204, 73.8567))
        db.execute("""INSERT INTO ngos(user_id,organization_name,food_categories,required_quantity,capacity,address,latitude,longitude)
                      VALUES(?,?,?,?,?,?,?,?)""",
                   (ids["ngo"], "Hope Community Kitchen", "all", 20, 100, "Shivajinagar, Pune", 18.5308, 73.8475))
        db.execute("INSERT INTO volunteers(user_id) VALUES(?)", (ids["volunteer"],))
        now = datetime.now(timezone.utc)
        cursor = db.execute(
            """INSERT INTO food_donations
               (donor_id,food_name,category,quantity,unit,prepared_at,expires_at,pickup_address,latitude,longitude,notes)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (ids["donor"], "Fresh vegetable meal boxes", "prepared", 30, "meals",
             now.isoformat(), (now + timedelta(hours=12)).isoformat(),
             "Central Kitchen, Pune", 18.5204, 73.8567, "Demo donation — confirm handling details at pickup."),
        )
        donation = db.execute("SELECT * FROM food_donations WHERE id=?", (cursor.lastrowid,)).fetchone()
        ngo = db.execute(
            """SELECT n.*,CASE WHEN EXISTS(SELECT 1 FROM volunteers v WHERE v.available=1)
               THEN 1 ELSE 0 END AS delivery_available FROM ngos n WHERE n.user_id=?""",
            (ids["ngo"],),
        ).fetchone()
        score, _, reasons = score_match(donation, ngo)
        db.execute("INSERT INTO matches(donation_id,ngo_id,score,reasons) VALUES(?,?,?,?)",
                   (cursor.lastrowid, ids["ngo"], score, " | ".join(reasons)))
