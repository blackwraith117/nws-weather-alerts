import json
import os
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from urllib.request import Request, urlopen

LOCATIONS = [
    {"name": "San Diego, CA", "lat": 32.7157, "lon": -117.1611, "freeze_f": 36, "wind_mph": 30},
    {"name": "Nashville, TN", "lat": 36.1627, "lon": -86.7816, "freeze_f": 32, "wind_mph": 30},
    {"name": "Castle Rock, CO", "lat": 39.3722, "lon": -104.8561, "freeze_f": 32, "wind_mph": 35},
]

STATE_FILE = Path("state.json")
USER_AGENT = os.environ.get("NWS_USER_AGENT", "(PersonalWeatherMonitor, contact@example.com)")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASS = os.environ.get("SMTP_PASS", "")
EMAIL_TO = os.environ.get("EMAIL_TO", "")


def fetch_json(url: str) -> dict:
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json"})
    with urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"sent_alerts": [], "sent_thresholds": {}}


def save_state(state: dict) -> None:
    state["sent_alerts"] = state["sent_alerts"][-200:]
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def send_ntfy(title: str, body: str, urgent: bool = False) -> None:
    if not NTFY_TOPIC:
        return
    headers = {
        "Title": title,
        "Priority": "high" if urgent else "default",
        "Tags": "warning" if urgent else "cloud",
    }
    req = Request(
        f"https://ntfy.sh/{NTFY_TOPIC}",
        data=body.encode("utf-8"),
        headers=headers,
        method="POST",
    )
    urlopen(req, timeout=15).read()


def send_email(subject: str, body: str) -> None:
    if not (SMTP_USER and SMTP_PASS and EMAIL_TO):
        return
    msg = EmailMessage()
    msg["From"] = SMTP_USER
    msg["To"] = EMAIL_TO
    msg["Subject"] = subject
    msg.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as server:
        server.login(SMTP_USER, SMTP_PASS)
        server.send_message(msg)


def parse_wind_mph(wind_str: str) -> int:
    nums = [int(tok) for tok in wind_str.replace("mph", "").split() if tok.isdigit()]
    return max(nums) if nums else 0


def main() -> None:
    if os.environ.get("FORCE_TEST", "").lower() == "true":
        test_title = "[TEST] NWS Weather Alerts Pipeline"
        test_body = (
            "End-to-end test for San Diego, CA; Nashville, TN; and Castle Rock, CO. "
            "If you see this in ntfy and Gmail, secrets and SMTP are working."
        )
        send_ntfy(test_title, test_body, urgent=False)
        send_email(test_title, test_body)
        return

    state = load_state()
    sent_alerts = set(state.get("sent_alerts", []))
    sent_thresholds = state.get("sent_thresholds", {})
    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    new_notifications = []

    for loc in LOCATIONS:
        name = loc["name"]
        lat, lon = loc["lat"], loc["lon"]

        alerts_data = fetch_json(f"https://api.weather.gov/alerts/active?point={lat},{lon}")
        for feat in alerts_data.get("features", []):
            alert_id = feat.get("id")
            if not alert_id or alert_id in sent_alerts:
                continue
            props = feat.get("properties", {})
            event = props.get("event", "Weather Alert")
            severity = props.get("severity", "Unknown")
            headline = props.get("headline", event)
            description = props.get("description", "")
            expires = props.get("expires", "N/A")

            urgent = severity in {"Extreme", "Severe"}
            new_notifications.append({
                "title": f"[{name}] {event}",
                "body": f"{headline}\nSeverity: {severity}\nExpires: {expires}\n\n{description}",
                "urgent": urgent,
            })
            sent_alerts.add(alert_id)

        points_data = fetch_json(f"https://api.weather.gov/points/{lat},{lon}")
        hourly_url = points_data["properties"]["forecastHourly"]
        hourly_data = fetch_json(hourly_url)
        periods = hourly_data.get("properties", {}).get("periods", [])[:24]

        min_temp = min((p["temperature"] for p in periods), default=999)
        max_wind = max((parse_wind_mph(p.get("windSpeed", "")) for p in periods), default=0)

        city_key = f"{name}:{today_utc}"
        if min_temp <= loc["freeze_f"] and not sent_thresholds.get(f"{city_key}:freeze"):
            new_notifications.append({
                "title": f"[{name}] Cold/Freeze Threshold ({min_temp}F)",
                "body": f"Forecast low in the next 24h is {min_temp}F (threshold: {loc['freeze_f']}F).",
                "urgent": min_temp <= 32,
            })
            sent_thresholds[f"{city_key}:freeze"] = True

        if max_wind >= loc["wind_mph"] and not sent_thresholds.get(f"{city_key}:wind"):
            new_notifications.append({
                "title": f"[{name}] High Wind Threshold ({max_wind} mph)",
                "body": f"Forecast peak wind in the next 24h is {max_wind} mph (threshold: {loc['wind_mph']} mph).",
                "urgent": max_wind >= 40,
            })
            sent_thresholds[f"{city_key}:wind"] = True

    if new_notifications:
        for item in new_notifications:
            send_ntfy(item["title"], item["body"][:3500], urgent=item["urgent"])

        combined_subject = (
            new_notifications[0]["title"]
            if len(new_notifications) == 1
            else f"Weather Alerts ({len(new_notifications)} triggers)"
        )
        combined_body = "\n\n" + ("=" * 50 + "\n\n").join(
            f"{n['title']}\n{n['body']}" for n in new_notifications
        )
        send_email(combined_subject, combined_body.strip())

    state["sent_alerts"] = list(sent_alerts)
    state["sent_thresholds"] = sent_thresholds
    save_state(state)


if __name__ == "__main__":
    main()
