import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import mongomock
from pymongo.errors import OperationFailure

from ai.matching_engine import score_match
from app import _expire_due_reservations, create_app
from database.mongo import initialize_app_database
from seed import seed_demo


class DonationWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.mongo_client = mongomock.MongoClient()
        self.database = self.mongo_client["food_donor_matcher_test"]
        self.app = create_app({"TESTING": True, "SECRET_KEY": "test-key",
                               "MONGODB_DATABASE": self.database,
                               "MONGODB_SKIP_VALIDATORS": True})
        self.client = self.app.test_client()

    def tearDown(self):
        self.mongo_client.close()

    def register_donor(self, name="Test Donor", email="donor@example.test"):
        return self.client.post("/api/auth/register", json={
            "name": name,
            "email": email,
            "password": "strong-pass-123",
            "role": "donor",
            "phone": "555-0101",
            "address": "Market Road",
        })

    def register_ngo(self, name="Test NGO", email="ngo@example.test"):
        return self.client.post("/api/auth/register", json={
            "name": name,
            "organization_name": name,
            "email": email,
            "password": "strong-pass-456",
            "role": "ngo",
            "phone": "555-0202",
            "address": "Community Avenue",
            "description": "A local organization supporting families.",
            "food_categories": "all",
            "required_quantity": 10,
            "capacity": 100,
        })

    def create_donation(self, food_name="Fresh produce boxes", donor_id=None):
        now = datetime.now(timezone.utc)
        return self.client.post("/api/donations", json={
            "food_name": food_name,
            "description": "Fresh food packed for same-day pickup.",
            "category": "produce",
            "quantity": 12,
            "unit": "kg",
            "prepared_at": (now - timedelta(minutes=10)).isoformat(),
            "pickup_at": (now + timedelta(hours=1)).isoformat(),
            "expires_at": (now + timedelta(hours=24)).isoformat(),
            "pickup_address": "Market Road",
            "latitude": 18.5204,
            "longitude": 73.8567,
        })

    def test_deferred_database_initializes_on_first_request(self):
        app = create_app({
            "TESTING": True,
            "SECRET_KEY": "test-key",
            "MONGODB_DATABASE": self.database,
            "MONGODB_DEFER_INITIALIZATION": True,
            "MONGODB_SKIP_VALIDATORS": True,
        })
        self.assertFalse(app.extensions["mongo_initialized"])
        response = app.test_client().get("/api/featured")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(app.extensions["mongo_initialized"])

    def test_registration_rejects_duplicate_email_and_login_works(self):
        registration = {
            "name": "Repeat Donor",
            "email": "repeat@example.test",
            "password": "strong-pass-123",
            "role": "donor",
            "phone": "555-0101",
        }
        first = self.client.post("/api/auth/register", json=registration)
        duplicate = self.client.post("/api/auth/register", json=registration)
        self.assertEqual(first.status_code, 201)
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(
            self.database.users.count_documents({"email": registration["email"]}),
            1,
        )
        self.assertEqual(
            self.database.donors.count_documents({"user_id": first.json["user"]["id"]}),
            1,
        )

        self.client.post("/api/auth/logout")
        login = self.client.post("/api/auth/login", json={
            "email": registration["email"],
            "password": registration["password"],
        })
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.json["user"]["role"], "donor")

    def test_database_errors_log_safe_diagnostics(self):
        failure = OperationFailure("sensitive connection detail", 20)
        with patch("app.get_database", side_effect=failure):
            with self.assertLogs(self.app.logger.name, level="ERROR") as captured:
                response = self.client.get("/api/featured")

        self.assertEqual(response.status_code, 503)
        log_output = "\n".join(captured.output)
        self.assertIn("endpoint=featured_donations", log_output)
        self.assertIn("error_type=OperationFailure", log_output)
        self.assertIn("code=20", log_output)
        self.assertNotIn("sensitive connection detail", log_output)

    def test_database_startup_logs_safe_mongo_error_code(self):
        app = create_app({
            "TESTING": True,
            "SECRET_KEY": "test-key",
            "MONGODB_URI": "mongodb://unit-test",
            "MONGODB_DB_NAME": "food_donor_matcher_test",
            "MONGODB_DEFER_INITIALIZATION": True,
        })
        failure = OperationFailure(
            "sensitive connection detail",
            14031,
            details={"codeName": "OutOfDiskSpace"},
        )
        mongo_client = MagicMock()
        mongo_client.admin.command.return_value = {"ok": 1}
        with patch("database.mongo.MongoClient", return_value=mongo_client), \
                patch("database.mongo.initialize_database", side_effect=failure):
            with self.assertLogs(app.logger.name, level="ERROR") as captured:
                initialize_app_database(app, force=True)

        log_output = "\n".join(captured.output)
        self.assertIn("code=14031", log_output)
        self.assertIn("code_name=OutOfDiskSpace", log_output)
        self.assertNotIn("sensitive connection detail", log_output)
        mongo_client.close.assert_called_once()
        self.assertIsNone(app.extensions["mongo_database"])

    def test_seeded_acceptance_connection_and_completion(self):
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
        self.assertNotIn("donor_email", matches[0])
        self.assertNotIn("donor_phone", matches[0])
        accepted = self.client.post(
            f"/api/matches/{matches[0]['id']}/accept",
            json={"pickup_duration_minutes": 30},
        )
        self.assertEqual(accepted.status_code, 200)
        connection = self.client.get("/api/connections").json["connections"][0]
        self.assertEqual(connection["status"], "reserved")
        self.assertEqual(connection["pickup_duration_minutes"], 30)
        self.assertIsNotNone(connection["pickup_deadline"])
        self.assertEqual(connection["donor_phone"], "555-0100")
        self.assertEqual(connection["ngo_phone"], "555-0100")
        self.assertEqual(self.client.post(
            f"/api/donations/{donation_id}/accept",
            json={"pickup_duration_minutes": 15},
        ).status_code, 409)
        completed = self.client.patch(
            f"/api/connections/{connection['id']}",
            json={"status": "completed"},
        )
        self.assertEqual(completed.status_code, 200)
        self.assertEqual(self.database.donations.find_one({"_id": donation_id})["status"], "collected")
        self.assertEqual(self.database.deliveries.find_one({"_id": connection["id"]})["status"], "collected")
        self.assertEqual(self.client.get("/api/analytics").json["stats"]["donations"], 1)
        self.assertEqual(self.client.get(f"/api/tracking/{donation_id}").json["tracking"]["status"], "collected")

    def test_donor_can_register_and_create_database_match(self):
        registration = self.client.post("/api/auth/register", json={
            "name": "New Donor", "email": "new@example.com", "password": "strong-pass-123", "role": "donor",
            "phone": "555-0101", "address": "Market Road", "latitude": 18.5204, "longitude": 73.8567
        })
        self.assertEqual(registration.status_code, 201)
        created = self.create_donation()
        self.assertEqual(created.status_code, 201)
        self.assertEqual(self.database.donations.find_one({"_id": created.json["donation_id"]})["status"], "pending")
        self.assertIn("recommendations", created.json)
        self.assertEqual(created.json["recommendations"], [])
        self.assertEqual(self.client.get("/api/featured").json["donations"][0]["id"], created.json["donation_id"])
        self.assertEqual(len(self.client.get("/api/donations?q=Fresh%20produce").json["donations"]), 1)
        empty_cursor = self.database.donations.find({"_id": -1})
        with patch.object(self.database.donations, "find", return_value=empty_cursor) as find_donations:
            nearby = self.client.get("/api/donations/nearby")
        self.assertEqual(nearby.status_code, 200)
        self.assertEqual(nearby.json["donations"], [])
        self.assertEqual(
            find_donations.call_args.args[0]["location"]["$near"]["$maxDistance"],
            100_000,
        )

        ngo_registration = self.client.post("/api/auth/register", json={
            "name": "Community Kitchen", "organization_name": "Community Kitchen",
            "email": "kitchen@example.com", "password": "strong-pass-456", "role": "ngo",
            "food_categories": "produce", "required_quantity": 10, "capacity": 100,
            "phone": "555-0202", "address": "Downtown", "description": "A local kitchen serving families.",
            "latitude": 18.53, "longitude": 73.85
        })
        self.assertEqual(ngo_registration.status_code, 201)
        self.client.post("/api/auth/logout")
        self.client.post("/api/auth/login", json={"email": "new@example.com", "password": "strong-pass-123"})
        cancelled_donation = self.client.post("/api/donations", json={
            "food_name": "Donation withdrawn before acceptance", "category": "produce",
            "description": "Fresh donation withdrawn before pickup.",
            "quantity": 3, "unit": "kg",
            "prepared_at": (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(),
            "pickup_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat(),
            "pickup_address": "Market Road", "latitude": 18.5204, "longitude": 73.8567,
        })
        self.assertEqual(cancelled_donation.status_code, 201)
        recommendation = cancelled_donation.json["recommendations"][0]
        self.assertEqual(recommendation["name"], "Community Kitchen")
        self.assertNotIn("_id", recommendation)
        self.assertNotIn("email", recommendation)
        cancelled_id = cancelled_donation.json["donation_id"]
        self.assertEqual(self.client.delete(f"/api/donations/{cancelled_id}").status_code, 200)
        self.assertEqual(self.database.donations.find_one({"_id": cancelled_id})["status"], "cancelled")
        self.client.post("/api/auth/logout")
        self.client.post("/api/auth/login", json={
            "email": "kitchen@example.com", "password": "strong-pass-456",
        })
        locations = self.client.get("/api/locations").json["locations"]
        self.assertEqual({item["type"] for item in locations}, {"donation", "ngo"})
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
        accepted = self.client.post(
            f"/api/matches/{recommendations[0]['id']}/accept",
            json={"pickup_duration_minutes": 30},
        )
        self.assertEqual(accepted.status_code, 200)
        connection = self.client.get("/api/connections").json["connections"][0]
        self.assertEqual(connection["donor_phone"], "555-0101")
        self.assertEqual(self.client.patch(
            f"/api/connections/{connection['id']}",
            json={"status": "completed"},
        ).status_code, 200)
        self.assertEqual(self.client.get(f"/api/tracking/{created.json['donation_id']}").json["tracking"]["status"], "collected")
        analytics = self.client.get("/api/analytics").json["stats"]
        self.assertEqual(analytics["meals_estimate"], 24)
        self.assertEqual(analytics["available_donations"], 0)
        self.assertEqual(analytics["in_transit"], 0)
        self.assertEqual(self.database.donations.count_documents({}), 2)

    def test_direct_acceptance_is_unique_and_contacts_are_private(self):
        donor = self.register_donor()
        self.assertEqual(donor.status_code, 201)
        created = self.create_donation()
        donation_id = created.json["donation_id"]
        first_ngo = self.register_ngo(name="Green Hope NGO", email="green-hope@example.test")
        second_ngo = self.register_ngo(name="Second NGO", email="second-ngo@example.test")
        self.assertEqual(first_ngo.status_code, 201)
        self.assertEqual(second_ngo.status_code, 201)

        self.client.post("/api/auth/logout")
        self.client.post("/api/auth/login", json={
            "email": "green-hope@example.test", "password": "strong-pass-456",
        })
        available = self.client.get("/api/donations").json["donations"][0]
        self.assertNotIn("donor_email", available)
        self.assertNotIn("donor_phone", available)
        self.assertEqual(self.client.post(
            f"/api/donations/{donation_id}/accept",
            json={"pickup_duration_minutes": 15},
        ).status_code, 200)
        connection = self.client.get("/api/connections").json["connections"][0]
        self.assertEqual(connection["status"], "reserved")
        self.assertEqual(connection["ngo_name"], "Green Hope NGO")
        self.assertEqual(connection["donor_phone"], "555-0101")

        self.assertEqual(self.client.post(
            f"/api/donations/{donation_id}/accept",
            json={"pickup_duration_minutes": 30},
        ).status_code, 409)
        self.client.post("/api/auth/logout")
        self.client.post("/api/auth/login", json={
            "email": "second-ngo@example.test", "password": "strong-pass-456",
        })
        self.assertEqual(self.client.post(
            f"/api/donations/{donation_id}/accept",
            json={"pickup_duration_minutes": 30},
        ).status_code, 409)
        self.assertEqual(self.client.get("/api/connections").json["connections"], [])
        self.assertEqual(self.client.post(
            f"/api/connections/{connection['id']}/collect"
        ).status_code, 404)
        self.assertEqual(self.client.get(f"/api/tracking/{donation_id}").status_code, 403)

        self.client.post("/api/auth/logout")
        self.client.post("/api/auth/login", json={
            "email": "donor@example.test", "password": "strong-pass-123",
        })
        donor_connection = self.client.get("/api/connections").json["connections"][0]
        self.assertEqual(donor_connection["ngo_email"], "green-hope@example.test")
        self.assertEqual(donor_connection["ngo_phone"], "555-0202")
        self.assertEqual(donor_connection["ngo_address"], "Community Avenue")
        self.assertEqual(donor_connection["pickup_duration_minutes"], 15)
        self.assertEqual(donor_connection["pickup_deadline"], connection["pickup_deadline"])
        notification_list = self.client.get("/api/notifications")
        self.assertEqual(notification_list.json["unread_count"], 2)
        self.assertEqual(len(notification_list.json["notifications"]), 2)
        notification_id = notification_list.json["notifications"][0]["id"]
        self.assertEqual(self.client.post(
            f"/api/notifications/{notification_id}/read"
        ).status_code, 200)
        self.assertEqual(self.client.get("/api/notifications").json["unread_count"], 1)

        self.client.post("/api/auth/logout")
        self.register_donor(name="Other Donor", email="other-donor@example.test")
        self.assertEqual(self.client.get("/api/connections").json["connections"], [])
        self.assertEqual(self.client.get(f"/api/tracking/{donation_id}").status_code, 403)
        self.assertEqual(self.client.post(
            f"/api/notifications/{notification_id}/read"
        ).status_code, 404)

    def test_expired_reservation_is_released_and_reallocated_with_history(self):
        self.assertEqual(self.register_donor().status_code, 201)
        donation = self.create_donation()
        donation_id = donation.json["donation_id"]
        self.assertEqual(self.register_ngo(name="First NGO", email="first-ngo@example.test").status_code, 201)
        self.assertEqual(self.register_ngo(name="Second NGO", email="second-ngo@example.test").status_code, 201)

        self.client.post("/api/auth/logout")
        self.client.post("/api/auth/login", json={
            "email": "first-ngo@example.test", "password": "strong-pass-456",
        })
        accepted = self.client.post(
            f"/api/donations/{donation_id}/accept",
            json={"pickup_duration_minutes": 15},
        )
        self.assertEqual(accepted.status_code, 200)
        reservation = self.database.deliveries.find_one({"donation_id": donation_id})
        connection_id = reservation["_id"]
        self.assertEqual(reservation["pickup_duration_minutes"], 15)

        past_deadline = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.database.deliveries.update_one(
            {"_id": connection_id},
            {"$set": {"pickup_deadline": past_deadline}},
        )
        self.database.donations.update_one(
            {"_id": donation_id},
            {"$set": {"pickup_deadline": past_deadline}},
        )
        collection_after_deadline = self.client.post(
            f"/api/connections/{connection_id}/collect"
        )
        self.assertEqual(collection_after_deadline.status_code, 409)
        self.assertEqual(self.database.donations.find_one({"_id": donation_id})["status"], "available")
        expired_reservation = self.database.deliveries.find_one({"_id": connection_id})
        self.assertEqual(expired_reservation["status"], "expired")
        self.assertEqual(expired_reservation["reservation_history"][0]["status"], "expired")
        self.assertEqual(_expire_due_reservations(self.database), 0)
        self.assertEqual(self.database.notifications.count_documents({
            "related_donation_id": donation_id,
            "notification_type": "pickup_expired",
        }), 2)

        first_ngo_connections = self.client.get("/api/connections").json["connections"]
        self.assertEqual(first_ngo_connections[0]["status"], "expired")
        self.assertNotIn("donor_phone", first_ngo_connections[0])

        self.client.post("/api/auth/logout")
        self.client.post("/api/auth/login", json={
            "email": "second-ngo@example.test", "password": "strong-pass-456",
        })
        available = self.client.get("/api/donations").json["donations"]
        self.assertEqual(next(item for item in available if item["id"] == donation_id)["status"], "available")
        reaccepted = self.client.post(
            f"/api/donations/{donation_id}/accept",
            json={"pickup_duration_minutes": 45},
        )
        self.assertEqual(reaccepted.status_code, 200)
        current = self.database.deliveries.find_one({"donation_id": donation_id})
        self.assertEqual(current["_id"], connection_id)
        self.assertEqual(current["ngo_id"], self.client.get("/api/me").json["user"]["id"])
        self.assertEqual(current["status"], "reserved")
        self.assertEqual(current["pickup_duration_minutes"], 45)
        self.assertEqual(len(current["reservation_history"]), 1)

    def test_reservation_deadline_survives_app_recreation_and_collection_on_time(self):
        self.assertEqual(self.register_donor().status_code, 201)
        donation = self.create_donation()
        donation_id = donation.json["donation_id"]
        self.assertEqual(self.register_ngo().status_code, 201)
        reserved = self.client.post(
            f"/api/donations/{donation_id}/accept",
            json={"pickup_duration_minutes": 60},
        )
        self.assertEqual(reserved.status_code, 200)
        original_deadline = self.client.get("/api/connections").json["connections"][0]["pickup_deadline"]

        restarted_app = create_app({
            "TESTING": True,
            "SECRET_KEY": "test-key",
            "MONGODB_DATABASE": self.database,
            "MONGODB_SKIP_VALIDATORS": True,
        })
        restarted_client = restarted_app.test_client()
        restarted_client.post("/api/auth/login", json={
            "email": "ngo@example.test", "password": "strong-pass-456",
        })
        after_restart = restarted_client.get("/api/connections").json["connections"][0]
        self.assertEqual(after_restart["pickup_deadline"], original_deadline)
        self.assertEqual(after_restart["pickup_duration_minutes"], 60)
        self.assertEqual(after_restart["status"], "reserved")
        collected = restarted_client.post(f"/api/connections/{after_restart['id']}/collect")
        self.assertEqual(collected.status_code, 200)
        saved = self.database.deliveries.find_one({"_id": after_restart["id"]})
        self.assertEqual(saved["status"], "collected")
        self.assertIsNotNone(saved["collected_at"])

    def test_two_ngos_cannot_reserve_the_same_donation_concurrently(self):
        self.assertEqual(self.register_donor().status_code, 201)
        donation = self.create_donation()
        donation_id = donation.json["donation_id"]
        self.assertEqual(self.register_ngo(name="Concurrent NGO One", email="concurrent1@example.test").status_code, 201)
        self.assertEqual(self.register_ngo(name="Concurrent NGO Two", email="concurrent2@example.test").status_code, 201)

        clients = [self.app.test_client(), self.app.test_client()]
        for client, email in zip(clients, ["concurrent1@example.test", "concurrent2@example.test"]):
            login = client.post("/api/auth/login", json={
                "email": email, "password": "strong-pass-456",
            })
            self.assertEqual(login.status_code, 200)
        barrier = threading.Barrier(2)

        def reserve(client):
            barrier.wait(timeout=3)
            return client.post(
                f"/api/donations/{donation_id}/accept",
                json={"pickup_duration_minutes": 30},
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(reserve, clients))
        self.assertCountEqual(results, [200, 409])
        self.assertEqual(self.database.deliveries.count_documents({"donation_id": donation_id}), 1)
        self.assertEqual(self.database.donations.find_one({"_id": donation_id})["status"], "reserved")

    def test_acceptance_rejects_invalid_pickup_duration(self):
        self.assertEqual(self.register_donor().status_code, 201)
        donation = self.create_donation()
        self.assertEqual(self.register_ngo().status_code, 201)
        for duration in (None, 10, 90, "30.5", True):
            with self.subTest(duration=duration):
                response = self.client.post(
                    f"/api/donations/{donation.json['donation_id']}/accept",
                    json={"pickup_duration_minutes": duration},
                )
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.database.deliveries.count_documents({}), 0)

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

    def test_matching_engine_uses_mongodb_datetime_for_freshness(self):
        now = datetime.now(timezone.utc)
        donation = {
            "category": "produce",
            "quantity": 10,
            "latitude": None,
            "longitude": None,
            "expires_at": now + timedelta(hours=24),
        }
        ngo = {
            "food_categories": "all",
            "required_quantity": 10,
            "capacity": 100,
            "latitude": None,
            "longitude": None,
        }
        score, _, reasons = score_match(donation, ngo, now=now)
        self.assertEqual(score, 80.0)
        self.assertIn("Food has a useful remaining freshness window", reasons)

    def test_donation_and_request_quantities_must_be_finite(self):
        donor = self.client.post("/api/auth/register", json={
            "name": "Finite Donor", "email": "finite-donor@example.com",
            "password": "strong-pass-123", "role": "donor", "phone": "555-0101",
        })
        self.assertEqual(donor.status_code, 201)
        donation = {
            "food_name": "Produce", "category": "produce", "unit": "kg",
            "description": "Fresh produce prepared for pickup.",
            "prepared_at": datetime.now(timezone.utc).isoformat(),
            "pickup_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat(),
            "pickup_address": "Market Road",
        }
        for quantity in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(quantity=quantity):
                response = self.client.post("/api/donations", json={**donation, "quantity": quantity})
                self.assertEqual(response.status_code, 400)

        self.client.post("/api/auth/logout")
        ngo = self.client.post("/api/auth/register", json={
            "name": "Finite NGO", "organization_name": "Finite NGO",
            "email": "finite-ngo@example.com", "password": "strong-pass-456", "role": "ngo",
            "phone": "555-0202", "address": "Community Avenue",
            "description": "A local organization supporting families.",
        })
        self.assertEqual(ngo.status_code, 201)
        request_data = {
            "category": "produce", "unit": "kg",
            "needed_by": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        }
        for quantity in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(quantity=quantity):
                response = self.client.post("/api/requests", json={**request_data, "quantity": quantity})
                self.assertEqual(response.status_code, 400)

        self.assertEqual(self.database.donations.count_documents({}), 0)
        self.assertEqual(self.database.requests.count_documents({}), 0)

    def test_role_dashboard_access_is_limited_to_account_role(self):
        donor = self.client.post("/api/auth/register", json={
            "name": "Role Donor", "email": "role-donor@example.com",
            "password": "strong-pass-123", "role": "donor", "phone": "555-0101",
        })
        self.assertEqual(donor.status_code, 201)
        donor_page = self.client.get("/donor")
        self.assertIn(b'data-view="donor"', donor_page.data)
        self.assertNotIn(b'data-view="ngo"', donor_page.data)
        self.assertNotIn(b"Volunteer", donor_page.data)
        self.assertEqual(self.client.get("/ngo").headers["Location"], "/donor")
        self.assertEqual(self.client.get("/volunteer").status_code, 404)
        self.assertEqual(self.client.post("/api/auth/register", json={
            "name": "Rejected Role", "email": "rejected-role@example.com",
            "password": "strong-pass-789", "role": "volunteer", "phone": "555-0303",
        }).status_code, 400)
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
            "phone": "555-0202", "address": "Community Avenue",
            "description": "A local organization supporting families.",
            "food_categories": "produce", "required_quantity": 10, "capacity": 50,
        })
        self.assertEqual(ngo.status_code, 201)
        ngo_page = self.client.get("/ngo")
        self.assertIn(b'data-view="ngo"', ngo_page.data)
        self.assertNotIn(b'data-view="donor"', ngo_page.data)
        self.assertNotIn(b"Volunteer", ngo_page.data)
        self.assertEqual(self.client.get("/donor").headers["Location"], "/ngo")
        self.assertNotIn(b"Volunteer", self.client.get("/signup").data)

    def test_admin_dashboard_is_protected_and_excludes_password_hashes(self):
        registration = self.client.post("/api/auth/register", json={
            "name": "Public Admin", "email": "public-admin@example.com",
            "password": "admin-password-123", "role": "admin",
        })
        self.assertEqual(registration.status_code, 400)
        command = self.app.test_cli_runner().invoke(
            args=["create-admin"],
            input="Network Admin\nadmin@example.com\nadmin-password-123\nadmin-password-123\n",
        )
        self.assertEqual(command.exit_code, 0, command.output)
        self.assertNotIn("admin-password-123", command.output)
        self.assertEqual(self.client.get("/api/admin/dashboard").status_code, 401)
        login = self.client.post("/api/auth/login", json={
            "email": "admin@example.com", "password": "admin-password-123",
        })
        self.assertEqual(login.status_code, 200)
        self.assertEqual(self.client.get("/admin").status_code, 200)
        dashboard = self.client.get("/api/admin/dashboard")
        self.assertEqual(dashboard.status_code, 200)
        self.assertEqual(dashboard.json["users"][0]["email"], "admin@example.com")
        self.assertNotIn("password_hash", dashboard.json["users"][0])

    def test_database_unavailable_returns_service_error(self):
        app = create_app({
            "TESTING": True,
            "SECRET_KEY": "test-key",
            "MONGODB_URI": "",
        })
        response = app.test_client().get("/api/featured")
        self.assertEqual(response.status_code, 503)
        self.assertIn("MONGODB_URI", response.json["error"])


if __name__ == "__main__":
    unittest.main()
