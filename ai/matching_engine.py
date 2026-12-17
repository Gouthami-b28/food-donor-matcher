from datetime import datetime, timezone
from math import asin, cos, radians, sin, sqrt


def distance_km(lat1, lon1, lat2, lon2):
    if None in (lat1, lon1, lat2, lon2):
        return None
    radius = 6371
    d_lat = radians(lat2 - lat1)
    d_lon = radians(lon2 - lon1)
    value = sin(d_lat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(d_lon / 2) ** 2
    return radius * 2 * asin(sqrt(value))


def score_match(donation, ngo, now=None):
    """Return a transparent weighted score (0-100), distance and reason list."""
    now = now or datetime.now(timezone.utc)
    categories = [item.strip().lower() for item in ngo["food_categories"].split(",")]
    category_ok = "all" in categories or donation["category"].lower() in categories
    category_score = 1.0 if category_ok else 0.0

    desired = max(float(ngo["required_quantity"]), 1.0)
    capacity = max(float(ngo["capacity"]), 1.0)
    quantity_ratio = float(donation["quantity"]) / desired
    quantity_score = min(quantity_ratio, 1.0) if quantity_ratio < 1 else max(0.5, 1 - (quantity_ratio - 1) / capacity)

    distance = distance_km(
        donation["latitude"], donation["longitude"], ngo["latitude"], ngo["longitude"]
    )
    distance_score = 0.5 if distance is None else max(0.0, 1 - distance / 100)

    try:
        raw_expiry = donation["expires_at"]
        expiry = raw_expiry if isinstance(raw_expiry, datetime) else datetime.fromisoformat(
            str(raw_expiry).replace("Z", "+00:00")
        )
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        hours_left = (expiry - now).total_seconds() / 3600
    except (ValueError, TypeError):
        hours_left = 0
    freshness_score = max(0.0, min(1.0, hours_left / 48))

    available = dict(ngo).get("delivery_available")
    delivery_score = 0.5 if available is None else float(bool(available))

    score = 100 * (
        0.30 * category_score
        + 0.25 * quantity_score
        + 0.20 * distance_score
        + 0.15 * freshness_score
        + 0.10 * delivery_score
    )
    reasons = [
        "Category is compatible" if category_ok else "Category is not on the NGO's preference list",
        "Quantity aligns with the NGO's stated need"
        if quantity_ratio >= 0.5
        else "Donation is below the NGO's stated quantity need",
        f"About {distance:.1f} km away" if distance is not None else "Distance unavailable; location can be added",
        "Food has a useful remaining freshness window"
        if freshness_score >= 0.5
        else "Short or expired freshness window; verify before accepting",
        "A volunteer is currently available for delivery"
        if delivery_score == 1
        else "No volunteer is currently available; delivery availability may change",
    ]
    return round(score, 1), None if distance is None else round(distance, 1), reasons


def rank_ngos(donation, ngos):
    ranked = []
    for ngo in ngos:
        score, distance, reasons = score_match(donation, ngo)
        ranked.append({**dict(ngo), "score": score, "distance_km": distance, "reasons": reasons})
    return sorted(
        ranked,
        key=lambda item: (
            -item["score"],
            item["distance_km"] if item["distance_km"] is not None else float("inf"),
        ),
    )
