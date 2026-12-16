"""AI-Powered Weather Agent with Smart Travel Guidance & Automated Email Notifications.

A console-based Python application that:
1. Detects exact location via coordinates or Open-Meteo geocoding.
2. Fetches real-time weather and forecasts from Open-Meteo (Metric units).
3. Generates grounded travel guidance using the Groq LLM API.
4. Builds and previews a professional, emoji-free, table-based HTML email.
5. Sends notifications via Gmail SMTP with explicit user confirmation.
6. Supports both daily (HH:MM) and interval-based scheduled notifications.
"""

from __future__ import annotations

import getpass
import html
import logging
import os
import re
import smtplib
import time
from dataclasses import dataclass, field
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any, Optional

import requests
import schedule
from dotenv import load_dotenv
from groq import APIConnectionError, APIError, AuthenticationError, Groq, RateLimitError

# ---------------------------------------------------------------------------
# Logging Configuration (never log sensitive credentials)
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("weather_agent")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
GMAIL_SMTP_HOST = "smtp.gmail.com"
GMAIL_SMTP_PORT = 587
REQUEST_TIMEOUT_SECONDS = 15
DEFAULT_GROQ_MODEL = "llama-3.3-70b-versatile"

EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")

WMO_WEATHER_CODES: dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Slight snowfall",
    73: "Moderate snowfall",
    75: "Heavy snowfall",
    77: "Snow grains",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Slight snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------
@dataclass
class LocationInfo:
    """Validated geographic location."""

    name: str
    latitude: float
    longitude: float
    country: str = ""
    admin1: str = ""

    def display_label(self) -> str:
        """Return a clean human-readable location label."""
        parts = [self.name]
        if self.admin1:
            parts.append(self.admin1)
        if self.country:
            parts.append(self.country)
        return ", ".join(parts)


@dataclass
class WeatherReport:
    """Validated weather data retrieved from Open-Meteo."""

    location: LocationInfo
    fetched_at: str
    timezone: str
    temperature_c: float
    feels_like_c: Optional[float]
    humidity_pct: Optional[int]
    rain_probability_pct: Optional[int]
    wind_speed_kmh: float
    condition: str
    sunrise: Optional[str]
    sunset: Optional[str]
    hourly_windows: list[dict[str, Any]] = field(default_factory=list)
    daily_forecast: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class AppConfig:
    """Runtime configuration loaded from .env and interactive user input."""

    groq_api_key: str = ""
    groq_model: str = DEFAULT_GROQ_MODEL
    sender_email: str = ""
    gmail_app_password: str = ""
    receiver_emails: list[str] = field(default_factory=list)
    location: Optional[LocationInfo] = None
    last_weather: Optional[WeatherReport] = None
    last_recommendations: str = ""
    last_sent_slot: str = ""


# ---------------------------------------------------------------------------
# Validation & Formatting Helpers
# ---------------------------------------------------------------------------
def is_valid_email(address: str) -> bool:
    """Validate basic email address format."""
    return bool(EMAIL_REGEX.match(address.strip()))


def parse_email_list(raw: str) -> tuple[list[str], list[str]]:
    """Parse comma-separated emails into (valid_emails, invalid_emails)."""
    valid: list[str] = []
    invalid: list[str] = []
    for item in raw.split(","):
        cleaned = item.strip()
        if not cleaned:
            continue
        if is_valid_email(cleaned):
            if cleaned not in valid:
                valid.append(cleaned)
        else:
            invalid.append(cleaned)
    return valid, invalid


def validate_coordinates(lat_str: str, lon_str: str) -> tuple[bool, Optional[float], Optional[float], str]:
    """Validate latitude (-90..90) and longitude (-180..180)."""
    try:
        lat = float(lat_str.strip())
        lon = float(lon_str.strip())
    except ValueError:
        return False, None, None, "Latitude and Longitude must be valid decimal numbers."

    if not (-90.0 <= lat <= 90.0):
        return False, None, None, "Latitude must be between -90.0 and 90.0."
    if not (-180.0 <= lon <= 180.0):
        return False, None, None, "Longitude must be between -180.0 and 180.0."
    return True, round(lat, 6), round(lon, 6), ""


def mask_secret(value: str) -> str:
    """Return a masked representation of a secret for safe console display."""
    if not value:
        return "Not configured"
    if len(value) <= 4:
        return "****"
    return f"{'*' * (len(value) - 4)}{value[-4:]}"


def prompt_confirmation(question: str) -> bool:
    """Ask the user for an explicit yes/no confirmation."""
    while True:
        answer = input(f"\n{question} (y/n): ").strip().lower()
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        print("Please enter 'y' for yes or 'n' for no.")


def print_header(title: str) -> None:
    """Print a clean section divider."""
    line = "=" * 68
    print(f"\n{line}\n  {title}\n{line}")


def format_iso_time(iso_str: Optional[str]) -> str:
    """Format an ISO datetime string to HH:MM or readable date-time."""
    if not iso_str:
        return "N/A"
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.strftime("%H:%M")
    except ValueError:
        return iso_str


# ---------------------------------------------------------------------------
# Environment Configuration
# ---------------------------------------------------------------------------
def load_env_config() -> AppConfig:
    """Load configuration from .env without ever inventing a location."""
    load_dotenv()
    config = AppConfig(
        groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
        groq_model=os.getenv("GROQ_MODEL", DEFAULT_GROQ_MODEL).strip() or DEFAULT_GROQ_MODEL,
        sender_email=os.getenv("SENDER_EMAIL", "").strip(),
        gmail_app_password=os.getenv("GMAIL_APP_PASSWORD", "").strip(),
    )

    raw_receivers = os.getenv("RECEIVER_EMAILS", "").strip()
    if raw_receivers:
        valid_emails, _ = parse_email_list(raw_receivers)
        config.receiver_emails = valid_emails

    env_lat = os.getenv("DEFAULT_LATITUDE", "").strip()
    env_lon = os.getenv("DEFAULT_LONGITUDE", "").strip()
    env_name = os.getenv("DEFAULT_LOCATION_NAME", "").strip()
    if env_lat and env_lon:
        ok, lat, lon, _ = validate_coordinates(env_lat, env_lon)
        if ok and lat is not None and lon is not None:
            config.location = LocationInfo(
                name=env_name or f"Custom Coordinates ({lat}, {lon})",
                latitude=lat,
                longitude=lon,
            )

    return config


# ---------------------------------------------------------------------------
# Geocoding & Location Detection
# ---------------------------------------------------------------------------
def search_location_by_name(query: str, count: int = 5) -> list[LocationInfo]:
    """Search locations using the Open-Meteo Geocoding API."""
    cleaned = query.strip()
    if not cleaned:
        raise ValueError("Location name cannot be empty.")

    params = {
        "name": cleaned,
        "count": count,
        "language": "en",
        "format": "json",
    }
    response = requests.get(OPEN_METEO_GEOCODING_URL, params=params, timeout=REQUEST_TIMEOUT_SECONDS)
    response.raise_for_status()
    payload = response.json()

    results = payload.get("results") or []
    locations: list[LocationInfo] = []
    for item in results:
        lat = item.get("latitude")
        lon = item.get("longitude")
        name = item.get("name")
        if lat is None or lon is None or not name:
            continue
        locations.append(
            LocationInfo(
                name=str(name),
                latitude=round(float(lat), 6),
                longitude=round(float(lon), 6),
                country=str(item.get("country", "") or ""),
                admin1=str(item.get("admin1", "") or ""),
            )
        )
    return locations


def configure_location_interactive(config: AppConfig) -> None:
    """Interactive menu for configuring exact location via coordinates or geocoding."""
    print_header("LOCATION CONFIGURATION")
    if config.location:
        print(
            f"Current location: {config.location.display_label()} "
            f"(Lat: {config.location.latitude}, Lon: {config.location.longitude})"
        )
    else:
        print("No location configured yet.")

    print("\nChoose how to set your exact location:")
    print("  1. Search by city or place name (Geocoding)")
    print("  2. Enter exact Latitude and Longitude")
    print("  3. Back to main menu")

    choice = input("\nSelect an option (1-3): ").strip()
    if choice == "1":
        query = input("Enter city or place name (e.g., Bengaluru, London, Tokyo): ").strip()
        if not query:
            print("Error: Location name cannot be empty.")
            return
        try:
            matches = search_location_by_name(query)
        except requests.RequestException as exc:
            print(f"Network error while searching location: {exc}")
            return
        except ValueError as exc:
            print(f"Input error: {exc}")
            return

        if not matches:
            print(f"No matching locations found for '{query}'. Please try a different name or enter coordinates.")
            return

        print("\nMatching Locations:")
        for idx, loc in enumerate(matches, start=1):
            print(f"  {idx}. {loc.display_label()}  [Lat: {loc.latitude}, Lon: {loc.longitude}]")

        selection = input(f"\nSelect a location (1-{len(matches)}) or 0 to cancel: ").strip()
        if selection == "0":
            print("Location update cancelled.")
            return
        try:
            idx = int(selection)
            if not (1 <= idx <= len(matches)):
                raise ValueError
        except ValueError:
            print("Invalid selection. Location was not changed.")
            return

        selected = matches[idx - 1]
        config.location = selected
        config.last_weather = None
        config.last_recommendations = ""
        print(
            f"\nLocation set to: {selected.display_label()} "
            f"(Latitude: {selected.latitude}, Longitude: {selected.longitude})"
        )

    elif choice == "2":
        lat_str = input("Enter Latitude (-90 to 90): ").strip()
        lon_str = input("Enter Longitude (-180 to 180): ").strip()
        ok, lat, lon, err = validate_coordinates(lat_str, lon_str)
        if not ok or lat is None or lon is None:
            print(f"Invalid coordinates: {err}")
            return

        label = input("Enter a location label (optional, press Enter to use coordinates): ").strip()
        config.location = LocationInfo(
            name=label or f"Coordinates ({lat}, {lon})",
            latitude=lat,
            longitude=lon,
        )
        config.last_weather = None
        config.last_recommendations = ""
        print(
            f"\nLocation set to: {config.location.display_label()} "
            f"(Latitude: {lat}, Longitude: {lon})"
        )

    elif choice == "3":
        return
    else:
        print("Invalid option. Returning to main menu.")


# ---------------------------------------------------------------------------
# Weather Data Integration (Open-Meteo, Metric)
# ---------------------------------------------------------------------------
def describe_weather_code(code: Optional[int]) -> str:
    """Convert a WMO weather code into a readable description."""
    if code is None:
        return "Unknown"
    return WMO_WEATHER_CODES.get(int(code), f"Weather code {code}")


def fetch_weather_data(location: LocationInfo) -> WeatherReport:
    """Fetch and validate real-time weather and forecast from Open-Meteo."""
    params = {
        "latitude": location.latitude,
        "longitude": location.longitude,
        "current": (
            "temperature_2m,relative_humidity_2m,apparent_temperature,"
            "precipitation_probability,weather_code,wind_speed_10m"
        ),
        "hourly": "temperature_2m,precipitation_probability,weather_code,wind_speed_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset",
        "timezone": "auto",
        "forecast_days": 3,
        "temperature_unit": "celsius",
        "wind_speed_unit": "kmh",
    }

    response = requests.get(OPEN_METEO_FORECAST_URL, params=params, timeout=REQUEST_TIMEOUT_SECONDS)
    response.raise_for_status()
    data = response.json()

    if "error" in data and data["error"]:
        reason = data.get("reason", "Unknown Open-Meteo API error")
        raise ValueError(f"Open-Meteo returned an error: {reason}")

    current = data.get("current")
    if not isinstance(current, dict) or current.get("temperature_2m") is None:
        raise ValueError("Weather API response is missing current temperature data.")

    daily = data.get("daily") or {}
    hourly = data.get("hourly") or {}

    # Sunrise / Sunset for today
    sunrises = daily.get("sunrise") or []
    sunsets = daily.get("sunset") or []
    sunrise = format_iso_time(sunrises[0]) if sunrises else None
    sunset = format_iso_time(sunsets[0]) if sunsets else None

    # Rain probability: prefer current, fallback to today's daily max if unavailable
    rain_prob = current.get("precipitation_probability")
    if rain_prob is None:
        daily_probs = daily.get("precipitation_probability_max") or []
        if daily_probs and daily_probs[0] is not None:
            rain_prob = int(daily_probs[0])
    else:
        rain_prob = int(rain_prob)

    # Upcoming 12-hour windows (every 3 hours from current time)
    hourly_windows: list[dict[str, Any]] = []
    h_times = hourly.get("time") or []
    h_temps = hourly.get("temperature_2m") or []
    h_probs = hourly.get("precipitation_probability") or []
    h_codes = hourly.get("weather_code") or []
    h_winds = hourly.get("wind_speed_10m") or []

    now_iso = current.get("time", "")
    start_idx = 0
    if now_iso and now_iso in h_times:
        start_idx = h_times.index(now_iso)
    elif now_iso:
        hour_prefix = now_iso[:13]
        for idx, t in enumerate(h_times):
            if str(t).startswith(hour_prefix):
                start_idx = idx
                break

    for offset in range(0, 13, 3):
        idx = start_idx + offset
        if idx < len(h_times):
            hourly_windows.append(
                {
                    "time": format_iso_time(h_times[idx]),
                    "temp_c": h_temps[idx] if idx < len(h_temps) else None,
                    "rain_prob_pct": h_probs[idx] if idx < len(h_probs) else None,
                    "wind_kmh": h_winds[idx] if idx < len(h_winds) else None,
                    "condition": describe_weather_code(h_codes[idx] if idx < len(h_codes) else None),
                }
            )

    # 3-day forecast
    daily_forecast: list[dict[str, Any]] = []
    d_dates = daily.get("time") or []
    d_codes = daily.get("weather_code") or []
    d_tmax = daily.get("temperature_2m_max") or []
    d_tmin = daily.get("temperature_2m_min") or []
    d_rain = daily.get("precipitation_probability_max") or []

    for i, day_str in enumerate(d_dates):
        daily_forecast.append(
            {
                "date": day_str,
                "condition": describe_weather_code(d_codes[i] if i < len(d_codes) else None),
                "temp_max_c": d_tmax[i] if i < len(d_tmax) else None,
                "temp_min_c": d_tmin[i] if i < len(d_tmin) else None,
                "rain_prob_max_pct": d_rain[i] if i < len(d_rain) else None,
            }
        )

    feels_like = current.get("apparent_temperature")
    humidity = current.get("relative_humidity_2m")

    return WeatherReport(
        location=location,
        fetched_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        timezone=str(data.get("timezone", "local")),
        temperature_c=float(current["temperature_2m"]),
        feels_like_c=float(feels_like) if feels_like is not None else None,
        humidity_pct=int(humidity) if humidity is not None else None,
        rain_probability_pct=rain_prob,
        wind_speed_kmh=float(current.get("wind_speed_10m", 0.0)),
        condition=describe_weather_code(current.get("weather_code")),
        sunrise=sunrise,
        sunset=sunset,
        hourly_windows=hourly_windows,
        daily_forecast=daily_forecast,
    )


def display_weather_report(report: WeatherReport) -> None:
    """Print formatted weather details to the console."""
    print_header("WEATHER INFORMATION REPORT")
    print(f"Location       : {report.location.display_label()}")
    print(f"Coordinates    : Lat {report.location.latitude}, Lon {report.location.longitude}")
    print(f"Report Time    : {report.fetched_at} (Timezone: {report.timezone})")
    print("-" * 68)
    print(f"Condition      : {report.condition}")
    print(f"Temperature    : {report.temperature_c:.1f} °C")
    feels = f"{report.feels_like_c:.1f} °C" if report.feels_like_c is not None else "N/A"
    hum = f"{report.humidity_pct}%" if report.humidity_pct is not None else "N/A"
    rain = f"{report.rain_probability_pct}%" if report.rain_probability_pct is not None else "N/A"
    print(f"Feels Like     : {feels}")
    print(f"Humidity       : {hum}")
    print(f"Rain Prob.     : {rain}")
    print(f"Wind Speed     : {report.wind_speed_kmh:.1f} km/h")
    print(f"Sunrise/Sunset : {report.sunrise or 'N/A'} / {report.sunset or 'N/A'}")

    if report.hourly_windows:
        print("\nUpcoming 12-Hour Outlook (3-hour intervals):")
        for win in report.hourly_windows:
            t_str = f"{win['temp_c']:.1f} °C" if win["temp_c"] is not None else "N/A"
            r_str = f"{win['rain_prob_pct']}%" if win["rain_prob_pct"] is not None else "N/A"
            w_str = f"{win['wind_kmh']:.1f} km/h" if win["wind_kmh"] is not None else "N/A"
            print(f"  {win['time']} | {win['condition']:<22} | {t_str:<8} | Rain: {r_str:<4} | Wind: {w_str}")

    if report.daily_forecast:
        print("\n3-Day Forecast:")
        for day in report.daily_forecast:
            tmin = f"{day['temp_min_c']:.1f}" if day["temp_min_c"] is not None else "N/A"
            tmax = f"{day['temp_max_c']:.1f}" if day["temp_max_c"] is not None else "N/A"
            rmax = f"{day['rain_prob_max_pct']}%" if day["rain_prob_max_pct"] is not None else "N/A"
            print(f"  {day['date']} | {day['condition']:<24} | {tmin}–{tmax} °C | Max Rain: {rmax}")


# ---------------------------------------------------------------------------
# Groq LLM Travel Guidance
# ---------------------------------------------------------------------------
def build_structured_weather_prompt(report: WeatherReport) -> str:
    """Serialize validated weather data into a factual prompt for the LLM."""
    feels = f"{report.feels_like_c:.1f} C" if report.feels_like_c is not None else "Not available"
    hum = f"{report.humidity_pct}%" if report.humidity_pct is not None else "Not available"
    rain = f"{report.rain_probability_pct}%" if report.rain_probability_pct is not None else "Not available"

    lines = [
        f"Location: {report.location.display_label()} (Lat {report.location.latitude}, Lon {report.location.longitude})",
        f"Report Timestamp: {report.fetched_at} ({report.timezone})",
        f"Current Condition: {report.condition}",
        f"Temperature: {report.temperature_c:.1f} C",
        f"Feels Like: {feels}",
        f"Humidity: {hum}",
        f"Rain Probability: {rain}",
        f"Wind Speed: {report.wind_speed_kmh:.1f} km/h",
        f"Sunrise: {report.sunrise or 'N/A'} | Sunset: {report.sunset or 'N/A'}",
        "",
        "Upcoming 12-Hour Outlook:",
    ]
    for win in report.hourly_windows:
        lines.append(
            f"- {win['time']}: {win['condition']}, Temp {win['temp_c']} C, "
            f"Rain Prob {win['rain_prob_pct']}%, Wind {win['wind_kmh']} km/h"
        )

    lines.append("")
    lines.append("3-Day Forecast:")
    for day in report.daily_forecast:
        lines.append(
            f"- {day['date']}: {day['condition']}, Min {day['temp_min_c']} C / "
            f"Max {day['temp_max_c']} C, Max Rain Prob {day['rain_prob_max_pct']}%"
        )

    return "\n".join(lines)


def generate_travel_recommendations(report: WeatherReport, api_key: str, model: str) -> str:
    """Send validated weather data to Groq and return grounded travel guidance."""
    if not api_key:
        raise ValueError("GROQ_API_KEY is not configured. Please add it to your .env file.")

    structured_weather = build_structured_weather_prompt(report)
    system_prompt = (
        "You are an expert travel and weather advisor. "
        "Base your guidance STRICTLY on the weather data provided by the user. "
        "Do NOT invent, assume, or extrapolate any weather metrics not present in the data. "
        "Do NOT use any emojis. Keep your response concise, practical, and professional.\n\n"
        "Address each of the following clearly with short bullet points:\n"
        "1. Should I go outside today?\n"
        "2. Should I carry an umbrella or raincoat?\n"
        "3. Is it better to travel by car or bike?\n"
        "4. Is it suitable for outdoor activities?\n"
        "5. Should I postpone outdoor plans?\n"
        "6. What precautions should I take (hydration, sun protection, wind/rain safety)?\n"
        "7. What is the best time to travel based on the hourly outlook?"
    )

    client = Groq(api_key=api_key)
    completion = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Here is the verified weather data:\n\n{structured_weather}"},
        ],
        temperature=0.3,
        max_tokens=600,
    )

    content = completion.choices[0].message.content if completion.choices else ""
    if not content or not content.strip():
        raise ValueError("Groq API returned an empty recommendation.")
    return content.strip()


def ensure_weather_and_recommendations(config: AppConfig) -> bool:
    """Ensure location, fresh weather, and AI recommendations are ready."""
    if not config.location:
        print("Error: Location is not configured. Please set your location first (Option 1).")
        return False

    try:
        print(f"\nFetching live weather for {config.location.display_label()}...")
        report = fetch_weather_data(config.location)
        config.last_weather = report
    except requests.RequestException as exc:
        print(f"Network error fetching weather data: {exc}")
        return False
    except ValueError as exc:
        print(f"Weather data validation error: {exc}")
        return False

    if not config.groq_api_key:
        print("Error: GROQ_API_KEY is missing. Add it to your .env file or configure it.")
        return False

    try:
        print(f"Generating AI travel recommendations using Groq ({config.groq_model})...")
        recs = generate_travel_recommendations(report, config.groq_api_key, config.groq_model)
        config.last_recommendations = recs
        return True
    except AuthenticationError:
        print("Groq authentication failed. Please check your GROQ_API_KEY in .env.")
    except RateLimitError:
        print("Groq rate limit reached. Please wait a moment and try again.")
    except APIConnectionError as exc:
        print(f"Could not connect to Groq API: {exc}")
    except (APIError, ValueError) as exc:
        print(f"Groq API error: {exc}")
    return False


# ---------------------------------------------------------------------------
# Email Configuration, HTML Generation & Sending (Gmail SMTP)
# ---------------------------------------------------------------------------
def configure_sender_interactive(config: AppConfig) -> None:
    """Configure sender Gmail address, App Password, and optionally Groq model."""
    print_header("EMAIL & AI SETTINGS CONFIGURATION")
    print(f"Current Sender Email : {config.sender_email or 'Not configured'}")
    print(f"Gmail App Password   : {mask_secret(config.gmail_app_password)}")
    print(f"Current Groq Model   : {config.groq_model}")

    new_sender = input("\nEnter Sender Gmail address (press Enter to keep current): ").strip()
    if new_sender:
        if not is_valid_email(new_sender):
            print("Invalid email format. Sender email was not changed.")
        else:
            config.sender_email = new_sender
            print(f"Sender email updated to: {config.sender_email}")

    update_pwd = prompt_confirmation("Do you want to enter or update the Gmail App Password?")
    if update_pwd:
        pwd = getpass.getpass("Enter 16-character Gmail App Password (input hidden): ").strip()
        if not pwd:
            print("App Password cannot be empty. Keeping previous value.")
        else:
            config.gmail_app_password = pwd
            print(f"Gmail App Password updated ({mask_secret(pwd)}).")

    new_model = input(f"\nEnter Groq model name (press Enter to keep '{config.groq_model}'): ").strip()
    if new_model:
        config.groq_model = new_model
        print(f"Groq model updated to: {config.groq_model}")


def configure_receivers_interactive(config: AppConfig) -> None:
    """Configure one or more receiver email addresses."""
    print_header("RECEIVER EMAIL CONFIGURATION")
    if config.receiver_emails:
        print("Current Receivers:")
        for email_addr in config.receiver_emails:
            print(f"  - {email_addr}")
    else:
        print("No receiver email addresses configured yet.")

    raw = input("\nEnter receiver email address(es), comma-separated (or press Enter to cancel): ").strip()
    if not raw:
        print("Receiver configuration unchanged.")
        return

    valid, invalid = parse_email_list(raw)
    if invalid:
        print(f"Ignored invalid email(s): {', '.join(invalid)}")
    if not valid:
        print("No valid email addresses provided. Receiver list was not changed.")
        return

    config.receiver_emails = valid
    print(f"Updated receiver list ({len(valid)}): {', '.join(valid)}")


def build_email_html(report: WeatherReport, recommendations: str) -> str:
    """Build a professional, emoji-free, table-based HTML email."""
    loc_label = html.escape(report.location.display_label())
    coords = f"Lat {report.location.latitude}, Lon {report.location.longitude}"
    fetched = html.escape(report.fetched_at)
    tz = html.escape(report.timezone)
    condition = html.escape(report.condition)
    feels = f"{report.feels_like_c:.1f} &deg;C" if report.feels_like_c is not None else "N/A"
    hum = f"{report.humidity_pct}%" if report.humidity_pct is not None else "N/A"
    rain = f"{report.rain_probability_pct}%" if report.rain_probability_pct is not None else "N/A"
    sunrise = html.escape(report.sunrise or "N/A")
    sunset = html.escape(report.sunset or "N/A")

    rec_lines = [html.escape(line) for line in recommendations.splitlines() if line.strip()]
    rec_html = "".join(f"<p style=\"margin:0 0 8px 0; line-height:1.5;\">{line}</p>" for line in rec_lines)

    forecast_rows = ""
    for day in report.daily_forecast:
        d_date = html.escape(str(day["date"]))
        d_cond = html.escape(str(day["condition"]))
        tmin = f"{day['temp_min_c']:.1f}" if day["temp_min_c"] is not None else "N/A"
        tmax = f"{day['temp_max_c']:.1f}" if day["temp_max_c"] is not None else "N/A"
        rmax = f"{day['rain_prob_max_pct']}%" if day["rain_prob_max_pct"] is not None else "N/A"
        forecast_rows += (
            "<tr>"
            f"<td style=\"padding:8px 10px; border-bottom:1px solid #E5E7EB;\">{d_date}</td>"
            f"<td style=\"padding:8px 10px; border-bottom:1px solid #E5E7EB;\">{d_cond}</td>"
            f"<td style=\"padding:8px 10px; border-bottom:1px solid #E5E7EB;\">{tmin} - {tmax} &deg;C</td>"
            f"<td style=\"padding:8px 10px; border-bottom:1px solid #E5E7EB;\">{rmax}</td>"
            "</tr>"
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>Weather &amp; Travel Guidance Report</title>
</head>
<body style="margin:0; padding:0; background-color:#F4F6F9; font-family:Arial, Helvetica, sans-serif; color:#1F2937;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color:#F4F6F9; padding:24px 0;">
    <tr>
      <td align="center">
        <table role="presentation" width="640" cellspacing="0" cellpadding="0" style="background-color:#FFFFFF; border:1px solid #D1D5DB; border-collapse:collapse;">
          <tr>
            <td style="background-color:#1B2A4A; color:#FFFFFF; padding:20px 24px;">
              <h1 style="margin:0; font-size:20px; font-weight:700;">Weather and Smart Travel Guidance Report</h1>
              <p style="margin:6px 0 0 0; font-size:13px; color:#E5E7EB;">Generated on {fetched} ({tz})</p>
            </td>
          </tr>

          <tr>
            <td style="padding:20px 24px 10px 24px;">
              <h2 style="margin:0 0 10px 0; font-size:15px; color:#0F4C81; border-bottom:2px solid #0F4C81; padding-bottom:4px;">Location Information</h2>
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse; font-size:14px;">
                <tr>
                  <td style="padding:6px 0; font-weight:700; width:160px;">Location:</td>
                  <td style="padding:6px 0;">{loc_label}</td>
                </tr>
                <tr>
                  <td style="padding:6px 0; font-weight:700;">Coordinates:</td>
                  <td style="padding:6px 0;">{coords}</td>
                </tr>
              </table>
            </td>
          </tr>

          <tr>
            <td style="padding:10px 24px;">
              <h2 style="margin:0 0 10px 0; font-size:15px; color:#0F4C81; border-bottom:2px solid #0F4C81; padding-bottom:4px;">Current Weather Summary</h2>
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse; font-size:14px; border:1px solid #E5E7EB;">
                <tr style="background-color:#F9FAFB;">
                  <td style="padding:8px 12px; font-weight:700; border-bottom:1px solid #E5E7EB; width:40%;">Condition</td>
                  <td style="padding:8px 12px; border-bottom:1px solid #E5E7EB;">{condition}</td>
                </tr>
                <tr>
                  <td style="padding:8px 12px; font-weight:700; border-bottom:1px solid #E5E7EB;">Temperature</td>
                  <td style="padding:8px 12px; border-bottom:1px solid #E5E7EB;">{report.temperature_c:.1f} &deg;C (Feels like {feels})</td>
                </tr>
                <tr style="background-color:#F9FAFB;">
                  <td style="padding:8px 12px; font-weight:700; border-bottom:1px solid #E5E7EB;">Humidity</td>
                  <td style="padding:8px 12px; border-bottom:1px solid #E5E7EB;">{hum}</td>
                </tr>
                <tr>
                  <td style="padding:8px 12px; font-weight:700; border-bottom:1px solid #E5E7EB;">Rain Probability</td>
                  <td style="padding:8px 12px; border-bottom:1px solid #E5E7EB;">{rain}</td>
                </tr>
                <tr style="background-color:#F9FAFB;">
                  <td style="padding:8px 12px; font-weight:700; border-bottom:1px solid #E5E7EB;">Wind Speed</td>
                  <td style="padding:8px 12px; border-bottom:1px solid #E5E7EB;">{report.wind_speed_kmh:.1f} km/h</td>
                </tr>
                <tr>
                  <td style="padding:8px 12px; font-weight:700;">Sunrise / Sunset</td>
                  <td style="padding:8px 12px;">{sunrise} / {sunset}</td>
                </tr>
              </table>
            </td>
          </tr>

          <tr>
            <td style="padding:10px 24px;">
              <h2 style="margin:0 0 10px 0; font-size:15px; color:#0F4C81; border-bottom:2px solid #0F4C81; padding-bottom:4px;">3-Day Forecast</h2>
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse; font-size:13px; border:1px solid #E5E7EB;">
                <tr style="background-color:#1B2A4A; color:#FFFFFF; text-align:left;">
                  <th style="padding:8px 10px;">Date</th>
                  <th style="padding:8px 10px;">Condition</th>
                  <th style="padding:8px 10px;">Temp Range</th>
                  <th style="padding:8px 10px;">Max Rain</th>
                </tr>
                {forecast_rows}
              </table>
            </td>
          </tr>

          <tr>
            <td style="padding:10px 24px 20px 24px;">
              <h2 style="margin:0 0 10px 0; font-size:15px; color:#0F4C81; border-bottom:2px solid #0F4C81; padding-bottom:4px;">AI Travel Recommendations</h2>
              <div style="background-color:#F9FAFB; border:1px solid #E5E7EB; padding:14px; font-size:14px; color:#1F2937;">
                {rec_html}
              </div>
            </td>
          </tr>

          <tr>
            <td style="background-color:#F9FAFB; border-top:1px solid #E5E7EB; padding:12px 24px; font-size:12px; color:#4B5563;">
              Data source: Open-Meteo | Guidance generated from verified report metrics.
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def build_email_plain_text(report: WeatherReport, recommendations: str) -> str:
    """Build a plain-text fallback version of the weather email."""
    feels = f"{report.feels_like_c:.1f} C" if report.feels_like_c is not None else "N/A"
    hum = f"{report.humidity_pct}%" if report.humidity_pct is not None else "N/A"
    rain = f"{report.rain_probability_pct}%" if report.rain_probability_pct is not None else "N/A"

    return (
        f"WEATHER AND SMART TRAVEL GUIDANCE REPORT\n"
        f"Generated: {report.fetched_at} ({report.timezone})\n"
        f"Location : {report.location.display_label()} "
        f"(Lat {report.location.latitude}, Lon {report.location.longitude})\n\n"
        f"CURRENT WEATHER\n"
        f"- Condition       : {report.condition}\n"
        f"- Temperature     : {report.temperature_c:.1f} C (Feels like {feels})\n"
        f"- Humidity        : {hum}\n"
        f"- Rain Probability: {rain}\n"
        f"- Wind Speed      : {report.wind_speed_kmh:.1f} km/h\n"
        f"- Sunrise/Sunset  : {report.sunrise or 'N/A'} / {report.sunset or 'N/A'}\n\n"
        f"AI TRAVEL RECOMMENDATIONS\n"
        f"{recommendations}\n"
    )


def preview_email(config: AppConfig) -> bool:
    """Display a console preview of the email before sending."""
    if not config.last_weather or not config.last_recommendations:
        print("\nWeather report or AI recommendations are not generated yet.")
        if prompt_confirmation("Would you like to fetch live weather and generate recommendations now?"):
            if not ensure_weather_and_recommendations(config):
                return False
        else:
            return False

    assert config.last_weather is not None
    subject = f"Weather & Travel Report: {config.last_weather.location.display_label()} ({config.last_weather.fetched_at[:10]})"
    print_header("EMAIL PREVIEW")
    print(f"From    : {config.sender_email or 'Not configured'}")
    print(f"To      : {', '.join(config.receiver_emails) if config.receiver_emails else 'Not configured'}")
    print(f"Subject : {subject}")
    print("-" * 68)
    print(build_email_plain_text(config.last_weather, config.last_recommendations))
    print("-" * 68)
    print("Note: The email will be delivered as a formatted, table-based HTML report.")
    return True


def validate_email_credentials(config: AppConfig) -> tuple[bool, str]:
    """Check that sender, app password, and at least one receiver are configured."""
    if not config.sender_email or not is_valid_email(config.sender_email):
        return False, "Sender email is missing or invalid. Please configure it (Option 4)."
    if not config.gmail_app_password:
        return False, "Gmail App Password is missing. Please configure it (Option 4)."
    if not config.receiver_emails:
        return False, "No receiver email addresses configured. Please add at least one (Option 5)."
    return True, ""


def send_weather_email(config: AppConfig, report: WeatherReport, recommendations: str) -> None:
    """Send the formatted HTML + plain-text email via Gmail SMTP."""
    ok, err = validate_email_credentials(config)
    if not ok:
        raise ValueError(err)

    subject = f"Weather & Travel Report: {report.location.display_label()} ({report.fetched_at[:10]})"
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = config.sender_email
    msg["To"] = ", ".join(config.receiver_emails)

    plain_body = build_email_plain_text(report, recommendations)
    html_body = build_email_html(report, recommendations)

    msg.attach(MIMEText(plain_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    with smtplib.SMTP(GMAIL_SMTP_HOST, GMAIL_SMTP_PORT, timeout=REQUEST_TIMEOUT_SECONDS) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(config.sender_email, config.gmail_app_password)
        server.sendmail(config.sender_email, config.receiver_emails, msg.as_string())


def send_email_interactive(config: AppConfig) -> None:
    """Preview email, confirm with user, and send via Gmail SMTP."""
    ok, err = validate_email_credentials(config)
    if not ok:
        print(f"\nCannot send email: {err}")
        return

    if not preview_email(config):
        return

    if not prompt_confirmation("Confirm sending this email now?"):
        print("Email sending cancelled by user.")
        return

    assert config.last_weather is not None
    try:
        print("\nConnecting to Gmail SMTP and sending email...")
        send_weather_email(config, config.last_weather, config.last_recommendations)
        print(f"Email sent successfully to: {', '.join(config.receiver_emails)}")
    except smtplib.SMTPAuthenticationError:
        print(
            "SMTP Authentication failed. Ensure you are using a valid 16-character "
            "Gmail App Password (not your regular Gmail password) and 2-Step Verification is enabled."
        )
    except (smtplib.SMTPException, OSError) as exc:
        print(f"Failed to send email via Gmail SMTP: {exc}")


# ---------------------------------------------------------------------------
# Scheduling System (Daily & Interval with Duplicate Prevention)
# ---------------------------------------------------------------------------
def run_scheduled_job(config: AppConfig, slot_key_mode: str) -> None:
    """Execute one scheduled fetch -> AI recommendation -> email send cycle."""
    now = datetime.now()
    current_slot = now.strftime("%Y-%m-%d %H:%M") if slot_key_mode == "daily" else now.strftime("%Y-%m-%d %H:%M")

    if config.last_sent_slot == current_slot:
        logger.info("Duplicate notification prevented for slot %s.", current_slot)
        return

    logger.info("Scheduled job triggered at %s.", now.strftime("%Y-%m-%d %H:%M:%S"))
    if not ensure_weather_and_recommendations(config):
        logger.error("Scheduled run aborted due to weather/AI error.")
        return

    assert config.last_weather is not None
    try:
        send_weather_email(config, config.last_weather, config.last_recommendations)
        config.last_sent_slot = current_slot
        logger.info("Scheduled email delivered to %s.", ", ".join(config.receiver_emails))
    except Exception as exc:
        logger.error("Scheduled email delivery failed: %s", exc)


def configure_and_start_scheduler(config: AppConfig) -> None:
    """Configure daily or interval schedule, confirm, and run until user exits."""
    print_header("SCHEDULED EMAIL NOTIFICATIONS")

    if not config.location:
        print("Error: Location must be configured before scheduling (Option 1).")
        return
    if not config.groq_api_key:
        print("Error: GROQ_API_KEY must be configured in .env before scheduling.")
        return
    ok, err = validate_email_credentials(config)
    if not ok:
        print(f"Error: {err}")
        return

    print("Select scheduling mode:")
    print("  1. Daily at a specific time (HH:MM, 24-hour format)")
    print("  2. Interval-based (every N minutes or hours)")
    print("  3. Back to main menu")

    mode = input("\nSelect an option (1-3): ").strip()
    schedule.clear()

    if mode == "1":
        time_str = input("Enter daily notification time in 24-hour HH:MM format (e.g., 07:30): ").strip()
        if not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", time_str):
            print("Invalid time format. Please use HH:MM (00:00 to 23:59).")
            return

        print("\nSchedule Summary:")
        print(f"  Mode       : Daily at {time_str}")
        print(f"  Location   : {config.location.display_label()}")
        print(f"  Recipients : {', '.join(config.receiver_emails)}")

        if not prompt_confirmation("Activate this daily schedule now?"):
            print("Schedule activation cancelled.")
            return

        schedule.every().day.at(time_str).do(run_scheduled_job, config=config, slot_key_mode="daily")
        description = f"Daily at {time_str}"

    elif mode == "2":
        unit = input("Choose interval unit ('minutes' or 'hours'): ").strip().lower()
        if unit not in ("minutes", "hours"):
            print("Invalid unit. Please enter 'minutes' or 'hours'.")
            return
        qty_str = input(f"Enter interval in {unit} (positive integer): ").strip()
        try:
            qty = int(qty_str)
            if qty <= 0:
                raise ValueError
        except ValueError:
            print("Interval must be a positive whole number.")
            return

        print("\nSchedule Summary:")
        print(f"  Mode       : Every {qty} {unit}")
        print(f"  Location   : {config.location.display_label()}")
        print(f"  Recipients : {', '.join(config.receiver_emails)}")

        if not prompt_confirmation("Activate this interval schedule now?"):
            print("Schedule activation cancelled.")
            return

        if unit == "minutes":
            schedule.every(qty).minutes.do(run_scheduled_job, config=config, slot_key_mode="interval")
        else:
            schedule.every(qty).hours.do(run_scheduled_job, config=config, slot_key_mode="interval")
        description = f"Every {qty} {unit}"

    elif mode == "3":
        return
    else:
        print("Invalid option.")
        return

    print_header("SCHEDULER ACTIVE")
    print(f"Schedule   : {description}")
    print(f"Next Run   : {schedule.next_run()}")
    print("Status     : Running. Press Ctrl+C at any time to stop and return to menu.\n")

    try:
        while True:
            schedule.run_pending()
            time.sleep(1)
    except KeyboardInterrupt:
        schedule.clear()
        print("\nScheduler stopped by user. Returning to main menu.")


# ---------------------------------------------------------------------------
# Console UI & Main Loop
# ---------------------------------------------------------------------------
def show_welcome_and_description() -> None:
    """Display welcome screen and project description."""
    print_header("AI-POWERED WEATHER AGENT & SMART TRAVEL ADVISOR")
    print(
        "Welcome! This console application fetches live, coordinate-based\n"
        "weather data from Open-Meteo, generates grounded travel guidance\n"
        "using the Groq LLM API, and delivers professional HTML email\n"
        "notifications via Gmail SMTP on demand or on a schedule."
    )


def show_status_summary(config: AppConfig) -> None:
    """Display current configuration status without exposing secrets."""
    print_header("CURRENT CONFIGURATION & PROJECT OVERVIEW")
    loc_text = (
        f"{config.location.display_label()} (Lat: {config.location.latitude}, Lon: {config.location.longitude})"
        if config.location
        else "Not configured"
    )
    print(f"Location           : {loc_text}")
    print(f"Units              : Metric (°C, km/h)")
    print(f"Groq API Key       : {mask_secret(config.groq_api_key)}")
    print(f"Groq Model         : {config.groq_model}")
    print(f"Sender Email       : {config.sender_email or 'Not configured'}")
    print(f"Gmail App Password : {mask_secret(config.gmail_app_password)}")
    print(f"Receiver Emails    : {', '.join(config.receiver_emails) if config.receiver_emails else 'Not configured'}")


def main() -> None:
    """Run the interactive console application."""
    config = load_env_config()
    show_welcome_and_description()

    while True:
        print("\n" + "-" * 68)
        print("MAIN MENU")
        print("  1. Configure Location (Geocoding Search or Coordinates)")
        print("  2. Fetch & Display Weather Information")
        print("  3. Generate & Display AI Travel Recommendations")
        print("  4. Configure Sender Email, App Password & Groq Model")
        print("  5. Configure Receiver Email Addresses")
        print("  6. Preview Email Report")
        print("  7. Send Email Notification Now")
        print("  8. Schedule Automated Email Notifications")
        print("  9. View Project Description & Configuration Status")
        print("  0. Exit")
        print("-" * 68)

        choice = input("Enter your choice (0-9): ").strip()

        if choice == "1":
            configure_location_interactive(config)
        elif choice == "2":
            if not config.location:
                print("\nNo location configured. Please set your location first (Option 1).")
                continue
            try:
                print(f"\nFetching live weather for {config.location.display_label()}...")
                report = fetch_weather_data(config.location)
                config.last_weather = report
                display_weather_report(report)
            except requests.RequestException as exc:
                print(f"Network error fetching weather data: {exc}")
            except ValueError as exc:
                print(f"Weather data error: {exc}")
        elif choice == "3":
            if ensure_weather_and_recommendations(config):
                assert config.last_weather is not None
                display_weather_report(config.last_weather)
                print_header("AI TRAVEL RECOMMENDATIONS")
                print(config.last_recommendations)
        elif choice == "4":
            configure_sender_interactive(config)
        elif choice == "5":
            configure_receivers_interactive(config)
        elif choice == "6":
            preview_email(config)
        elif choice == "7":
            send_email_interactive(config)
        elif choice == "8":
            configure_and_start_scheduler(config)
        elif choice == "9":
            show_welcome_and_description()
            show_status_summary(config)
        elif choice == "0":
            print("\nExiting AI Weather Agent. Goodbye!")
            break
        else:
            print("\nInvalid choice. Please enter a number from 0 to 9.")


if __name__ == "__main__":
    main()
