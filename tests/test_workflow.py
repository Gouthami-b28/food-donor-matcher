import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from app import create_app
from database.db import get_db
from seed import seed_demo


class DonationWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = create_app({"TESTING": True, "SECRET_KEY": "test-key",
                               "DATABASE": self.temp.name + "\\test.sqlite3"})
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp.cleanup()

    def test_seeded_match_accept_delivery_and_analytics(self):
        with self.app.app_context():
            seed_demo()
        response = self.client.post("/api/auth/login", json={"email": "donor@example.com", "password": "DemoPass123!"})
        self.assertEqual(response.status_code, 200)
        donations = self.client.get("/api/donations").json["donations"]
        donation_id = donations[0]["id"]
        self.assertEqual(self.client.get("/api/matches").status_code, 200)
        self.client.post("/api/auth/logout")

        self.client.post("/api/auth/login", json={"email": "ngo@example.com", "password": "DemoPass123!"})
        matches = self.client.get("/api/matches").json["matches"]
        self.assertTrue(matches)
        accepted = self.client.post(f"/api/matches/{matches[0]['id']}/accept")
        self.assertEqual(accepted.status_code, 200)
        self.client.post("/api/auth/logout")

        self.client.post("/api/auth/login", json={"email": "volunteer@example.com", "password": "DemoPass123!"})
        delivery = self.client.get("/api/deliveries").json["deliveries"][0]
        self.assertEqual(self.client.post(f"/api/deliveries/{delivery['id']}/accept").status_code, 200)
        for status in ("picked_up", "delivered", "completed"):
            result = self.client.patch(f"/api/deliveries/{delivery['id']}", json={"status": status})
            self.assertEqual(result.status_code, 200)
        self.assertEqual(self.client.get("/api/analytics").json["stats"]["donations"], 1)
        self.assertEqual(self.client.get(f"/api/tracking/{donation_id}").json["tracking"]["status"], "completed")

    def test_donor_can_register_and_create_database_match(self):
        registration = self.client.post("/api/auth/register", json={
            "name": "New Donor", "email": "new@example.com", "password": "strong-pass-123", "role": "donor",
            "address": "Market Road", "latitude": 18.5204, "longitude": 73.8567
        })
        self.assertEqual(registration.status_code, 201)
        created = self.client.post("/api/donations", json={
            "food_name": "Fresh produce boxes", "category": "produce", "quantity": 12, "unit": "kg",
            "prepared_at": datetime.now(timezone.utc).isoformat(),
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat(),
            "pickup_address": "Market Road", "latitude": 18.5204, "longitude": 73.8567
        })
        self.assertEqual(created.status_code, 201)
        self.assertIn("recommendations", created.json)
        self.assertEqual(created.json["recommendations"], [])
        self.assertEqual(self.client.get("/api/featured").json["donations"][0]["id"], created.json["donation_id"])

        ngo_registration = self.client.post("/api/auth/register", json={
            "name": "Community Kitchen", "organization_name": "Community Kitchen",
            "email": "kitchen@example.com", "password": "strong-pass-456", "role": "ngo",
            "food_categories": "produce", "required_quantity": 10, "capacity": 100,
            "address": "Downtown", "latitude": 18.53, "longitude": 73.85
        })
        self.assertEqual(ngo_registration.status_code, 201)
        request_response = self.client.post("/api/requests", json={
            "category": "produce", "quantity": 8, "unit": "kg",
            "needed_by": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
            "notes": "Fresh produce for the community kitchen"
        })
        self.assertEqual(request_response.status_code, 201)
        self.assertEqual(len(self.client.get("/api/requests").json["requests"]), 1)
        recommendations = self.client.get("/api/matches").json["matches"]
        self.assertEqual(len(recommendations), 1)
        self.assertGreater(recommendations[0]["score"], 70)
        accepted = self.client.post(f"/api/matches/{recommendations[0]['id']}/accept")
        self.assertEqual(accepted.status_code, 200)

        volunteer_registration = self.client.post("/api/auth/register", json={
            "name": "Delivery Volunteer", "email": "helper@example.com",
            "password": "strong-pass-789", "role": "volunteer"
        })
        self.assertEqual(volunteer_registration.status_code, 201)
        delivery = self.client.get("/api/deliveries").json["deliveries"][0]
        self.assertEqual(self.client.post(f"/api/deliveries/{delivery['id']}/accept").status_code, 200)
        for status in ("picked_up", "delivered", "completed"):
            self.assertEqual(
                self.client.patch(f"/api/deliveries/{delivery['id']}", json={"status": status}).status_code,
                200,
            )
        self.assertEqual(self.client.get(f"/api/tracking/{created.json['donation_id']}").json["tracking"]["status"], "completed")
        analytics = self.client.get("/api/analytics").json["stats"]
        self.assertEqual(analytics["meals_estimate"], 24)
        self.assertEqual(analytics["available_donations"], 0)
        self.assertEqual(analytics["in_transit"], 0)
        with self.app.app_context():
            with get_db() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM food_donations").fetchone()[0], 1)

    def test_auth_validation_and_food_safety_warning(self):
        self.assertEqual(self.client.get("/api/donations").status_code, 401)
        self.assertEqual(self.client.post("/api/auth/register", json={
            "name": "Weak Password", "email": "weak@example.com", "password": "short", "role": "donor"
        }).status_code, 400)
        result = self.client.post("/api/safety", json={
            "category": "prepared",
            "prepared_at": (datetime.now(timezone.utc) - timedelta(hours=4)).isoformat(),
            "expires_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        })
        self.assertEqual(result.status_code, 200)
        self.assertIn("expiry time has passed", result.json["guidance"])
        self.assertIn("cannot certify food as safe", result.json["warning"])

    def test_role_dashboard_access_is_limited_to_account_role(self):
        donor = self.client.post("/api/auth/register", json={
            "name": "Role Donor", "email": "role-donor@example.com",
            "password": "strong-pass-123", "role": "donor",
        })
        self.assertEqual(donor.status_code, 201)
        donor_page = self.client.get("/donor")
        self.assertIn(b'data-view="donor"', donor_page.data)
        self.assertNotIn(b'data-view="ngo"', donor_page.data)
        self.assertNotIn(b'data-view="volunteer"', donor_page.data)
        self.assertEqual(self.client.get("/ngo").headers["Location"], "/donor")
        self.assertEqual(self.client.get("/volunteer").headers["Location"], "/donor")
        self.assertEqual(self.client.post("/api/requests", json={}).status_code, 403)
        self.assertIn(b"role-donor@example.com", self.client.get("/profile").data)

        self.client.post("/api/auth/logout")
        login = self.client.post("/api/auth/login", json={
            "email": "role-donor@example.com", "password": "strong-pass-123", "role": "ngo",
        })
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.json["user"]["role"], "donor")
        self.client.post("/api/auth/logout")
        self.assertEqual(self.client.get("/donor").headers["Location"], "/login")
        self.assertEqual(self.client.get("/profile").headers["Location"], "/login")

        self.assertEqual(self.client.post("/api/auth/register", json={
            "name": "Missing Organization", "email": "missing-ngo@example.com",
            "password": "strong-pass-456", "role": "ngo",
        }).status_code, 400)
        ngo = self.client.post("/api/auth/register", json={
            "name": "Role NGO", "organization_name": "Role NGO Kitchen",
            "email": "role-ngo@example.com", "password": "strong-pass-456", "role": "ngo",
            "food_categories": "produce", "required_quantity": 10, "capacity": 50,
        })
        self.assertEqual(ngo.status_code, 201)
        ngo_page = self.client.get("/ngo")
        self.assertIn(b'data-view="ngo"', ngo_page.data)
        self.assertNotIn(b'data-view="donor"', ngo_page.data)
        self.assertNotIn(b'data-view="volunteer"', ngo_page.data)
        self.assertEqual(self.client.get("/donor").headers["Location"], "/ngo")

        self.client.post("/api/auth/logout")
        volunteer = self.client.post("/api/auth/register", json={
            "name": "Role Volunteer", "email": "role-volunteer@example.com",
            "password": "strong-pass-789", "role": "volunteer",
        })
        self.assertEqual(volunteer.status_code, 201)
        volunteer_page = self.client.get("/volunteer")
        self.assertIn(b'data-view="volunteer"', volunteer_page.data)
        self.assertNotIn(b'data-view="donor"', volunteer_page.data)
        self.assertNotIn(b'data-view="ngo"', volunteer_page.data)
        self.assertEqual(self.client.get("/matching").headers["Location"], "/volunteer")


if __name__ == "__main__":
    unittest.main()
