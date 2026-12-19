import json
import os
import smtplib
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

# Shared rule sets per region (keeps LOCATIONS clean and easy to edit)
CA_RULES = {
    "brief_freeze_f": 34,          # Any dip <= 34F (rare coastal/inland check)
    "sustained_freeze_f": None,    # Disabled
    "sustained_freeze_hours": 0,
    "pipe_drip_f": None,           # Disabled
    "pipe_drip_hours": 0,
    "heat_f": 95,                  # Trigger strictly above 95F
    "wind_mph": 45,                # Santa Ana / fence & older-roof risk
    "rain_24h_in": 0.50,
    "rain_6h_in": 0.25,
    "rain_pop_pct": 50,
    "nws_events": {
        "Red Flag Warning",
        "High Wind Warning",
        "Flash Flood Warning",
        "Flood Warning",
        "Extreme Heat Warning",
    },
}

CO_RULES = {
    "brief_freeze_f": None,        # Routine overnight dips ignored
    "sustained_freeze_f": 32,      # 16 consecutive hours <= 32F
    "sustained_freeze_hours": 16,
    "pipe_drip_f": 20,             # 3 consecutive hours <= 20F
    "pipe_drip_hours": 3,
    "heat_f": 95,                  # Trigger strictly above 95F
    "wind_mph": 55,                # Front Range damage-grade gusts
    "rain_24h_in": 0.50,
    "rain_6h_in": 0.25,
    "rain_pop_pct": 50,
    "nws_events": {
        "Severe Thunderstorm Warning",
        "Tornado Warning",
        "High Wind Warning",
        "Winter Storm Warning",
        "Flash Flood Warning",
        "Extreme Heat Warning",
    },
}

TN_RULES = {
    "brief_freeze_f": None,        # Rely on duration rules
    "sustained_freeze_f": 32,      # 12 consecutive hours <= 32F
    "sustained_freeze_hours": 12,
    "pipe_drip_f": 20,             # 3 consecutive hours <= 20F
    "pipe_drip_hours": 3,
    "heat_f": 95,                  # Trigger strictly above 95F
    "wind_mph": 45,                # Shingle/limb/fence risk
    "rain_24h_in": 0.50,
    "rain_6h_in": 0.25,
    "rain_pop_pct": 50,
    "nws_events": {
        "Severe Thunderstorm Warning",
        "Tornado Warning",
        "High Wind Warning",
        "Ice Storm Warning",
        "Flash Flood Warning",
        "Flood Warning",
        "Extreme Heat Warning",
    },
}

LOCATIONS = [
    # San Diego County, CA
    {"name": "Kensington", "lat": 32.7667, "lon": -117.1062, **CA_RULES},
    {"name": "Matagual",   "lat": 33.1879, "lon": -117.2536, **CA_RULES},
    {"name": "Sarbonne",   "lat": 33.1959, "lon": -117.3414, **CA_RULES},
    # Castle Rock, CO
    {"name": "Summerhill", "lat": 39.3904, "lon": -104.8293, **CO_RULES},
    {"name": "Oakcrest",   "lat": 39.3580, "lon": -104.8394, **CO_RULES},
    # Middle Tennessee, TN
    {"name": "Cloister",   "lat": 35.8486, "lon": -86.4940,  **TN_RULES},
    {"name": "Masters",    "lat": 35.9544, "lon": -86.5806,  **TN_RULES},
    {"name": "Sutherland", "lat": 35.7851, "lon": -86.8964,  **TN_RULES},
    {"name": "Perkins",    "lat": 35.9099, "lon": -86.8829,  **TN_RULES},
    {"name": "Kentucky",   "lat": 36.1567, "lon": -86.8546,  **TN_RULES},
    {"name": "Wilclay",    "lat": 36.1449, "lon": -86.8740,  **TN_RULES},
]

NWS_EVENT_META = {
    "Red Flag Warning": {
        "label": "WILDFIRE RISK: Clear 5-ft perimeter & close vents",
        "action": "Clear dry debris from gutters/5-ft perimeter, close vents/windows, and verify access.",
        "urgent": True,
    },
    "Severe Thunderstorm Warning": {
        "label": "SEVERE STORM/HAIL: Post-storm roof inspection",
        "action": "Expect damaging gusts (58+ mph) and/or hail. Inspect shingles, gutters, and siding afterward.",
        "urgent": True,
    },
    "Tornado Warning": {
        "label": "TORNADO WARNING: Structural damage risk",
        "action": "Immediate safety hazard; perform full exterior/roof/fence inspection once all-clear.",
        "urgent": True,
    },
    "High Wind Warning": {
        "label": "HIGH WIND WARNING: Roof/siding/fence risk",
        "action": "Secure loose yard items; inspect shingles, fascia, siding, and fences after peak gusts.",
        "urgent": True,
    },
    "Winter Storm Warning": {
        "label": "WINTER STORM: Heavy snow/load & access risk",
        "action": "Monitor roof/gutter snow loads, walkways, and heating reliability.",
        "urgent": True,
    },
    "Ice Storm Warning": {
        "label": "ICE STORM: Power-loss & pipe-freeze risk",
        "action": "Downed limbs/power outages can kill indoor heat. Remind tenants on safe backup/drip steps.",
        "urgent": True,
    },
    "Flash Flood Warning": {
        "label": "FLASH FLOOD WARNING: Water intrusion risk",
        "action": "Check drainage, downspouts, basements/crawlspaces, and site grading after storm.",
        "urgent": True,
    },
    "Flood Warning": {
        "label": "FLOOD WARNING: Check drainage & low areas",
        "action": "Monitor runoff around foundations, retaining walls, and crawlspaces.",
        "urgent": True,
    },
    "Extreme Heat Warning": {
        "label": "EXTREME HEAT: Peak HVAC load alert",
        "action": "High AC strain. Remind tenants to keep filters clean, blinds closed, and report weak cooling.",
        "urgent": True,
    },
}

STATE_FILE = Path("state.json")
PT_TZ = ZoneInfo("America/Los_Angeles")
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
    state["sent_alerts"] = state["sent_alerts"][-500:]
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def send_ntfy(title: str, body: str, urgent: bool = False) -> None:
    if not NTFY_TOPIC:
        return
    headers = {
        "Title": title,
        "Priority": "high" if urgent else "default",
        "Tags": "warning" if urgent else "house",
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


def max_consecutive_at_or_below(temps: list[float], threshold_f: float) -> int:
    best = current = 0
    for t in temps:
        if t <= threshold_f:
            current += 1
            best = max(best, current)
        else:
            current = 0
    return best


def get_24h_qpf_inches(grid_url: str) -> tuple[float, float]:
    """Return (total_24h_inches, max_block_inches) from NWS forecastGridData."""
    grid_data = fetch_json(grid_url)
    qpf_values = (
        grid_data.get("properties", {})
        .get("quantitativePrecipitation", {})
        .get("values", [])
    )
    now_utc = datetime.now(timezone.utc)
    cutoff_utc = now_utc + timedelta(hours=24)

    total_mm = 0.0
    max_block_mm = 0.0
    for entry in qpf_values:
        valid_time = entry.get("validTime", "")
        mm = entry.get("value")
        if not valid_time or mm is None:
            continue
        start_str = valid_time.split("/")[0]
        start_dt = datetime.fromisoformat(start_str.replace("Z", "+00:00"))
        if now_utc - timedelta(hours=6) <= start_dt <= cutoff_utc:
            total_mm += float(mm)
            max_block_mm = max(max_block_mm, float(mm))

    return round(total_mm / 25.4, 2), round(max_block_mm / 25.4, 2)


def main() -> None:
    if os.environ.get("FORCE_TEST", "").lower() == "true":
        test_title = "[TEST] NWS Weather Alerts Pipeline (11 Properties)"
        test_body = (
            "End-to-end test across CA, CO, and TN properties. "
            "If you see this in ntfy and Gmail, secrets and SMTP are working."
        )
        send_ntfy(test_title, test_body, urgent=False)
        send_email(test_title, test_body)
        return

    state = load_state()
    sent_alerts = set(state.get("sent_alerts", []))
    sent_thresholds = state.get("sent_thresholds", {})
    today_pt = datetime.now(PT_TZ).strftime("%Y-%m-%d")

    grouped = defaultdict(lambda: {"action": "", "urgent": False, "entries": []})

    for loc in LOCATIONS:
        name = loc["name"]
        lat, lon = loc["lat"], loc["lon"]
        prop_key = f"{name}:{today_pt}"

        # 1) Official NWS alerts allowed for this property
        alerts_data = fetch_json(f"https://api.weather.gov/alerts/active?point={lat},{lon}")
        matched_alerts = 0
        for feat in alerts_data.get("features", []):
            alert_id = feat.get("id")
            dedup_id = f"{name}:{alert_id}"
            props = feat.get("properties", {})
            event = props.get("event", "")
            if not alert_id or event not in loc["nws_events"]:
                continue
            meta = NWS_EVENT_META.get(event)
            if not meta:
                continue

            matched_alerts += 1
            if dedup_id in sent_alerts:
                continue

            params = props.get("parameters", {})
            hail_list = params.get("maxHailSize", [])
            wind_list = params.get("maxWindGust", [])
            hail_info = f"Max Hail: {hail_list[0]} in" if hail_list else ""
            wind_info = f"Max Gust: {wind_list[0]}" if wind_list else ""
            param_line = " | ".join(x for x in (hail_info, wind_info) if x)

            label = meta["label"]
            if event == "Severe Thunderstorm Warning" and hail_list:
                label = f"HAIL/STORM ({hail_list[0]}\"): Post-storm roof inspection"

            headline = props.get("headline", event)
            expires = props.get("expires", "N/A")
            detail = f"- {name}: {headline} (Expires: {expires})"
            if param_line:
                detail += f"\n  [{param_line}]"

            bucket = grouped[label]
            bucket["action"] = meta["action"]
            bucket["urgent"] = bucket["urgent"] or meta["urgent"]
            bucket["entries"].append((name, detail))
            sent_alerts.add(dedup_id)

        # 2) Next 24-hour forecast numeric & duration thresholds
        points_data = fetch_json(f"https://api.weather.gov/points/{lat},{lon}")
        props_pt = points_data.get("properties", {})
        hourly_data = fetch_json(props_pt["forecastHourly"])
        periods = hourly_data.get("properties", {}).get("periods", [])[:24]

        temps = [p["temperature"] for p in periods if isinstance(p.get("temperature"), (int, float))]
        min_temp = min(temps, default=999)
        max_temp = max(temps, default=-999)
        max_wind = max((parse_wind_mph(p.get("windSpeed", "")) for p in periods), default=0)
        max_pop = max(
            ((p.get("probabilityOfPrecipitation") or {}).get("value") or 0 for p in periods),
            default=0,
        )

        grid_url = props_pt.get("forecastGridData")
        qpf_24h_in, qpf_6h_in = get_24h_qpf_inches(grid_url) if grid_url else (0.0, 0.0)

        cold_streak = max_consecutive_at_or_below(temps, loc["pipe_drip_f"]) if loc["pipe_drip_f"] is not None else 0
        freeze_streak = (
            max_consecutive_at_or_below(temps, loc["sustained_freeze_f"])
            if loc["sustained_freeze_f"] is not None
            else 0
        )

        print(
            f"[SUMMARY] {name:<10} | T={min_temp}..{max_temp}F | <=20h={cold_streak} | "
            f"<=32h={freeze_streak} | Wind={max_wind}mph | QPF={qpf_24h_in:.2f}in(6h:{qpf_6h_in:.2f}) | "
            f"PoP={max_pop}% | NWS={matched_alerts}"
        )

        if loc["pipe_drip_f"] is not None and cold_streak >= loc["pipe_drip_hours"]:
            if not sent_thresholds.get(f"{prop_key}:pipe_drip"):
                label = "PIPE-DRIP FREEZE: Open cabinets & drip faucets"
                bucket = grouped[label]
                bucket["action"] = "Open under-sink cabinets, run a slow drip, and keep indoor heat >= 55F."
                bucket["urgent"] = True
                bucket["entries"].append((name, f"- {name}: <= {loc['pipe_drip_f']}F for {cold_streak}h (low: {min_temp}F)"))
                sent_thresholds[f"{prop_key}:pipe_drip"] = True

        if loc["sustained_freeze_f"] is not None and freeze_streak >= loc["sustained_freeze_hours"]:
            if not sent_thresholds.get(f"{prop_key}:sustained_freeze"):
                label = "SUSTAINED FREEZE: Disconnect hoses & check crawlspace"
                bucket = grouped[label]
                bucket["action"] = "Confirm exterior garden hoses are disconnected and check crawlspace/exposed lines."
                bucket["entries"].append((name, f"- {name}: <= {loc['sustained_freeze_f']}F for {freeze_streak}h (low: {min_temp}F)"))
                sent_thresholds[f"{prop_key}:sustained_freeze"] = True

        if loc["brief_freeze_f"] is not None and min_temp <= loc["brief_freeze_f"]:
            if not sent_thresholds.get(f"{prop_key}:brief_freeze"):
                label = "COLD DIP: Check exterior spigots & plants"
                bucket = grouped[label]
                bucket["action"] = "Verify outdoor spigots and exposed lines are protected."
                bucket["entries"].append((name, f"- {name}: low {min_temp}F (threshold: <= {loc['brief_freeze_f']}F)"))
                sent_thresholds[f"{prop_key}:brief_freeze"] = True

        if loc["heat_f"] is not None and max_temp > loc["heat_f"]:
            if not sent_thresholds.get(f"{prop_key}:heat"):
                label = "HVAC STRESS: Check filters & pre-cool"
                bucket = grouped[label]
                bucket["action"] = "Expect heavy AC load—remind tenants to keep filters clean and pre-cool early."
                bucket["entries"].append((name, f"- {name}: high {max_temp}F (threshold: > {loc['heat_f']}F)"))
                sent_thresholds[f"{prop_key}:heat"] = True

        if loc["wind_mph"] is not None and max_wind >= loc["wind_mph"]:
            if not sent_thresholds.get(f"{prop_key}:wind"):
                label = "HIGH WIND: Inspect fences/roof & secure yard"
                bucket = grouped[label]
                bucket["action"] = "Secure loose yard/patio items; plan post-wind check on shingles, siding, and fences."
                bucket["urgent"] = bucket["urgent"] or (max_wind >= 55)
                bucket["entries"].append((name, f"- {name}: peak {max_wind} mph (threshold: >= {loc['wind_mph']} mph)"))
                sent_thresholds[f"{prop_key}:wind"] = True

        qpf_met = qpf_24h_in >= loc["rain_24h_in"] or qpf_6h_in >= loc["rain_6h_in"]
        pop_met = max_pop >= loc["rain_pop_pct"]
        if qpf_met and pop_met and not sent_thresholds.get(f"{prop_key}:rain_prep"):
            label = "GUTTER PREP: Clear gutters & downspouts"
            bucket = grouped[label]
            bucket["action"] = "Clear leaves/debris from gutters and check downspout discharge before rain hits."
            bucket["entries"].append(
                (name, f"- {name}: 24h QPF {qpf_24h_in:.2f} in (peak block {qpf_6h_in:.2f} in), PoP {max_pop}%")
            )
            sent_thresholds[f"{prop_key}:rain_prep"] = True

    new_notifications = []
    for label, bucket in grouped.items():
        prop_names = ", ".join(dict.fromkeys(p for p, _ in bucket["entries"]))
        details = "\n".join(d for _, d in bucket["entries"])
        title = f"[{prop_names}] {label}"
        body = f"Action: {bucket['action']}\n\nAffected Properties:\n{details}"
        new_notifications.append({"title": title, "body": body, "urgent": bucket["urgent"]})

    if new_notifications:
        for item in new_notifications:
            send_ntfy(item["title"], item["body"][:3500], urgent=item["urgent"])

        combined_subject = (
            new_notifications[0]["title"]
            if len(new_notifications) == 1
            else f"Property Weather Alerts ({len(new_notifications)} active groups)"
        )
        combined_body = ("\n\n" + "=" * 50 + "\n\n").join(
            f"{n['title']}\n{n['body']}" for n in new_notifications
        )
        send_email(combined_subject, combined_body.strip())

    state["sent_alerts"] = list(sent_alerts)
    state["sent_thresholds"] = sent_thresholds
    save_state(state)


if __name__ == "__main__":
    main()
