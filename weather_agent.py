"""Automated Weather & News Email Agent.

Fetches real-time weather and forecasts from Open-Meteo, retrieves the top 2
international and top 2 Indian news headlines via RSS, displays the report in
console/logs, and sends a clean HTML email via Gmail SMTP without manual input.
"""

from __future__ import annotations

import html
import logging
import os
import re
import smtplib
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any, Optional

import requests
from dotenv import load_dotenv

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
GNEWS_API_URL = "https://gnews.io/api/v4/top-headlines"
NEWSDATA_API_URL = "https://newsdata.io/api/1/latest"
INTERNATIONAL_NEWS_RSS_URL = "https://feeds.bbci.co.uk/news/world/rss.xml"
INDIAN_NEWS_RSS_URL = "https://news.google.com/rss?hl=en-IN&gl=IN&ceid=IN:en"

GMAIL_SMTP_HOST = "smtp.gmail.com"
GMAIL_SMTP_PORT = 587
GMAIL_SMTP_SSL_PORT = 465
REQUEST_TIMEOUT_SECONDS = 15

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
class NewsItem:
    """Single news headline item."""

    title: str
    link: str
    source: str
    published: str = ""


@dataclass
class AppConfig:
    """Runtime configuration loaded from environment variables / GitHub Secrets."""

    sender_email: str = ""
    gmail_app_password: str = ""
    receiver_emails: list[str] = field(default_factory=list)
    location: Optional[LocationInfo] = None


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


def format_iso_time(iso_str: Optional[str]) -> str:
    """Format an ISO datetime string to HH:MM."""
    if not iso_str:
        return "N/A"
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.strftime("%H:%M")
    except ValueError:
        return iso_str


def _get_with_retries(
    url: str,
    params: dict[str, Any],
    retries: int = 3,
    backoff_seconds: float = 2.0,
) -> requests.Response:
    """Perform an HTTP GET with retries on transient 5xx or connection errors."""
    last_exc: Optional[Exception] = None
    for attempt in range(1, retries + 1):
        try:
            response = requests.get(url, params=params, timeout=REQUEST_TIMEOUT_SECONDS)
            if response.status_code >= 500 and attempt < retries:
                logger.warning(
                    "Server returned %s from %s (attempt %d/%d); retrying...",
                    response.status_code,
                    url,
                    attempt,
                    retries,
                )
                time.sleep(backoff_seconds * attempt)
                continue
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            last_exc = exc
            if attempt < retries:
                logger.warning("Request failed (%s, attempt %d/%d); retrying...", type(exc).__name__, attempt, retries)
                time.sleep(backoff_seconds * attempt)
                continue
            raise
    assert last_exc is not None
    raise last_exc
def print_header(title: str) -> None:
    """Print a clean section divider."""
    line = "=" * 68
    print(f"\n{line}\n  {title}\n{line}")


# ---------------------------------------------------------------------------
# Environment & Location Resolution
# ---------------------------------------------------------------------------
def search_location_by_name(query: str, count: int = 1) -> list[LocationInfo]:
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
    response = _get_with_retries(OPEN_METEO_GEOCODING_URL, params=params)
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


def resolve_location_from_env() -> LocationInfo:
    """Resolve location from DEFAULT_LATITUDE/DEFAULT_LONGITUDE or DEFAULT_LOCATION_NAME."""
    env_lat = os.getenv("DEFAULT_LATITUDE", "").strip()
    env_lon = os.getenv("DEFAULT_LONGITUDE", "").strip()
    env_name = os.getenv("DEFAULT_LOCATION_NAME", "").strip()

    if env_lat and env_lon:
        ok, lat, lon, err = validate_coordinates(env_lat, env_lon)
        if not ok or lat is None or lon is None:
            raise ValueError(f"Invalid coordinates in environment configuration: {err}")
        return LocationInfo(
            name=env_name or f"Coordinates ({lat}, {lon})",
            latitude=lat,
            longitude=lon,
        )

    if env_name:
        matches = search_location_by_name(env_name, count=1)
        if not matches:
            raise ValueError(f"Could not find coordinates for DEFAULT_LOCATION_NAME='{env_name}'.")
        return matches[0]

    raise ValueError(
        "Location is not configured. Set DEFAULT_LOCATION_NAME or both "
        "DEFAULT_LATITUDE and DEFAULT_LONGITUDE in .env or GitHub Secrets."
    )


def load_config() -> AppConfig:
    """Load configuration from .env (locally) and environment variables / GitHub Secrets."""
    load_dotenv()
    raw_receivers = os.getenv("RECEIVER_EMAILS", "").strip()
    valid_receivers, invalid_receivers = parse_email_list(raw_receivers) if raw_receivers else ([], [])
    if invalid_receivers:
        logger.warning("Ignored invalid receiver email(s): %s", ", ".join(invalid_receivers))

    return AppConfig(
        sender_email=os.getenv("SENDER_EMAIL", "").strip(),
        gmail_app_password=os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "").strip(),
        receiver_emails=valid_receivers,
        location=resolve_location_from_env(),
    )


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

    response = _get_with_retries(OPEN_METEO_FORECAST_URL, params=params)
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

    sunrises = daily.get("sunrise") or []
    sunsets = daily.get("sunset") or []
    sunrise = format_iso_time(sunrises[0]) if sunrises else None
    sunset = format_iso_time(sunsets[0]) if sunsets else None

    rain_prob = current.get("precipitation_probability")
    if rain_prob is None:
        daily_probs = daily.get("precipitation_probability_max") or []
        if daily_probs and daily_probs[0] is not None:
            rain_prob = int(daily_probs[0])
    else:
        rain_prob = int(rain_prob)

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
    print_header("WEATHER UPDATE")
    print(f"Location       : {report.location.display_label()}")
    print(f"Coordinates    : Lat {report.location.latitude}, Lon {report.location.longitude}")
    print(f"Report Time    : {report.fetched_at} (Timezone: {report.timezone})")
    print("-" * 68)
    print(f"Condition      : {report.condition}")
    print(f"Temperature    : {report.temperature_c:.1f} C")
    feels = f"{report.feels_like_c:.1f} C" if report.feels_like_c is not None else "N/A"
    hum = f"{report.humidity_pct}%" if report.humidity_pct is not None else "N/A"
    rain = f"{report.rain_probability_pct}%" if report.rain_probability_pct is not None else "N/A"
    print(f"Feels Like     : {feels}")
    print(f"Humidity       : {hum}")
    print(f"Rain Prob.     : {rain}")
    print(f"Wind Speed     : {report.wind_speed_kmh:.1f} km/h")
    print(f"Sunrise/Sunset : {report.sunrise or 'N/A'} / {report.sunset or 'N/A'}")

    if report.daily_forecast:
        print("\n3-Day Forecast:")
        for day in report.daily_forecast:
            tmin = f"{day['temp_min_c']:.1f}" if day["temp_min_c"] is not None else "N/A"
            tmax = f"{day['temp_max_c']:.1f}" if day["temp_max_c"] is not None else "N/A"
            rmax = f"{day['rain_prob_max_pct']}%" if day["rain_prob_max_pct"] is not None else "N/A"
            print(f"  {day['date']} | {day['condition']:<24} | {tmin}-{tmax} C | Max Rain: {rmax}")


# ---------------------------------------------------------------------------
# News Integration (International & Indian Headlines via RSS)
# ---------------------------------------------------------------------------
def fetch_rss_headlines(url: str, limit: int = 2, default_source: str = "News") -> list[NewsItem]:
    """Fetch top headlines from an RSS feed."""
    response = requests.get(url, timeout=REQUEST_TIMEOUT_SECONDS)
    response.raise_for_status()
    root = ET.fromstring(response.content)

    items: list[NewsItem] = []
    for entry in root.findall(".//item"):
        title = (entry.findtext("title") or "").strip()
        link = (entry.findtext("link") or "").strip()
        pub_date = (entry.findtext("pubDate") or "").strip()
        source_el = entry.find("source")
        source = (source_el.text or "").strip() if source_el is not None and source_el.text else default_source
        if not title:
            continue
        items.append(NewsItem(title=title, link=link, source=source, published=pub_date))
        if len(items) >= limit:
            break
    return items


def fetch_gnews_headlines(params: dict[str, Any], api_key: str, limit: int = 2) -> list[NewsItem]:
    """Fetch top headlines from the GNews free-tier REST API."""
    query_params = {**params, "max": limit, "apikey": api_key}
    response = requests.get(GNEWS_API_URL, params=query_params, timeout=REQUEST_TIMEOUT_SECONDS)
    response.raise_for_status()
    payload = response.json()

    articles = payload.get("articles") or []
    items: list[NewsItem] = []
    for article in articles[:limit]:
        title = str(article.get("title") or "").strip()
        link = str(article.get("url") or "").strip()
        pub_date = str(article.get("publishedAt") or "").strip()
        source_info = article.get("source") or {}
        source = str(source_info.get("name") or "GNews").strip()
        if not title:
            continue
        items.append(NewsItem(title=title, link=link, source=source, published=pub_date))
    return items


def fetch_newsdata_headlines(params: dict[str, Any], api_key: str, limit: int = 2) -> list[NewsItem]:
    """Fetch top headlines from the NewsData.io free-tier REST API."""
    query_params = {**params, "size": limit, "apikey": api_key}
    response = requests.get(NEWSDATA_API_URL, params=query_params, timeout=REQUEST_TIMEOUT_SECONDS)
    response.raise_for_status()
    payload = response.json()

    results = payload.get("results") or []
    items: list[NewsItem] = []
    for article in results[:limit]:
        title = str(article.get("title") or "").strip()
        link = str(article.get("link") or "").strip()
        pub_date = str(article.get("pubDate") or "").strip()
        source = str(article.get("source_name") or article.get("source_id") or "NewsData").strip()
        if not title:
            continue
        items.append(NewsItem(title=title, link=link, source=source, published=pub_date))
    return items


def _fetch_news_with_fallback(
    gnews_params: dict[str, Any],
    newsdata_params: dict[str, Any],
    api_key_env: str,
    rss_url: str,
    rss_source: str,
    label: str,
    limit: int = 2,
) -> list[NewsItem]:
    """Fetch news via NewsData.io (pub_ keys) or GNews.io, falling back to RSS."""
    api_key = os.getenv(api_key_env, "").strip()
    if api_key:
        try:
            if api_key.startswith("pub_"):
                items = fetch_newsdata_headlines(newsdata_params, api_key=api_key, limit=limit)
            else:
                items = fetch_gnews_headlines(gnews_params, api_key=api_key, limit=limit)
            if items:
                return items
            logger.warning("News API returned 0 %s articles; falling back to RSS.", label)
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else "HTTP error"
            logger.warning("News API returned %s for %s news; falling back to RSS.", status, label)
        except (requests.RequestException, ValueError) as exc:
            logger.warning("News API error for %s news (%s); falling back to RSS.", label, type(exc).__name__)
    else:
        logger.info("%s not set; using RSS fallback for %s news.", api_key_env, label)

    try:
        return fetch_rss_headlines(rss_url, limit=limit, default_source=rss_source)
    except (requests.RequestException, ET.ParseError) as exc:
        logger.warning("Failed to fetch %s news from RSS: %s", label, exc)
        return []


def fetch_international_news(limit: int = 2) -> list[NewsItem]:
    """Fetch top international news headlines."""
    return _fetch_news_with_fallback(
        gnews_params={"category": "world", "lang": "en"},
        newsdata_params={"category": "world", "language": "en"},
        api_key_env="INTERNATIONAL_NEWS_API_KEY",
        rss_url=INTERNATIONAL_NEWS_RSS_URL,
        rss_source="BBC World News",
        label="international",
        limit=limit,
    )


def fetch_indian_news(limit: int = 2) -> list[NewsItem]:
    """Fetch top Indian news headlines."""
    return _fetch_news_with_fallback(
        gnews_params={"country": "in", "lang": "en"},
        newsdata_params={"country": "in", "language": "en"},
        api_key_env="INDIAN_NEWS_API_KEY",
        rss_url=INDIAN_NEWS_RSS_URL,
        rss_source="Google News India",
        label="Indian",
        limit=limit,
    )


def display_news_section(title: str, items: list[NewsItem]) -> None:
    """Print news headlines to console."""
    print_header(title)
    if not items:
        print("No headlines available at this time.")
        return
    for idx, item in enumerate(items, start=1):
        print(f"  {idx}. {item.title}")
        print(f"     Source: {item.source}")
        if item.link:
            print(f"     Link  : {item.link}")


# ---------------------------------------------------------------------------
# Email Formatting & Delivery (Gmail SMTP)
# ---------------------------------------------------------------------------
def _build_news_html_rows(items: list[NewsItem], empty_message: str) -> str:
    """Render news items as table rows for HTML email."""
    if not items:
        return (
            "<tr><td style=\"padding:10px 12px; color:#4B5563; font-size:14px;\">"
            f"{html.escape(empty_message)}</td></tr>"
        )
    rows = ""
    for idx, item in enumerate(items, start=1):
        title = html.escape(item.title)
        source = html.escape(item.source)
        link = html.escape(item.link, quote=True)
        bg = "#F9FAFB" if idx % 2 == 1 else "#FFFFFF"
        link_html = (
            f" <a href=\"{link}\" style=\"color:#0F4C81; text-decoration:none;\">[Read]</a>"
            if item.link
            else ""
        )
        rows += (
            f"<tr style=\"background-color:{bg};\">"
            f"<td style=\"padding:10px 12px; border-bottom:1px solid #E5E7EB; font-size:14px; line-height:1.4;\">"
            f"<strong>{idx}. {title}</strong>{link_html}<br>"
            f"<span style=\"font-size:12px; color:#4B5563;\">Source: {source}</span>"
            "</td>"
            "</tr>"
        )
    return rows


def build_email_html(
    report: WeatherReport,
    international_news: list[NewsItem],
    indian_news: list[NewsItem],
) -> str:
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

    intl_rows = _build_news_html_rows(international_news, "International news unavailable.")
    india_rows = _build_news_html_rows(indian_news, "Indian news unavailable.")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>Daily Weather &amp; News Briefing</title>
</head>
<body style="margin:0; padding:0; background-color:#F4F6F9; font-family:Arial, Helvetica, sans-serif; color:#1F2937;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color:#F4F6F9; padding:24px 0;">
    <tr>
      <td align="center">
        <table role="presentation" width="640" cellspacing="0" cellpadding="0" style="background-color:#FFFFFF; border:1px solid #D1D5DB; border-collapse:collapse;">
          <tr>
            <td style="background-color:#1B2A4A; color:#FFFFFF; padding:20px 24px;">
              <h1 style="margin:0; font-size:20px; font-weight:700;">Daily Weather and News Briefing</h1>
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
            <td style="padding:10px 24px;">
              <h2 style="margin:0 0 10px 0; font-size:15px; color:#0F4C81; border-bottom:2px solid #0F4C81; padding-bottom:4px;">Top 2 International News Headlines</h2>
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse; border:1px solid #E5E7EB;">
                {intl_rows}
              </table>
            </td>
          </tr>

          <tr>
            <td style="padding:10px 24px 20px 24px;">
              <h2 style="margin:0 0 10px 0; font-size:15px; color:#0F4C81; border-bottom:2px solid #0F4C81; padding-bottom:4px;">Top 2 Indian News Headlines</h2>
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse; border:1px solid #E5E7EB;">
                {india_rows}
              </table>
            </td>
          </tr>

          <tr>
            <td style="background-color:#F9FAFB; border-top:1px solid #E5E7EB; padding:12px 24px; font-size:12px; color:#4B5563;">
              Weather data: Open-Meteo | News: GNews API (RSS fallback).
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def build_email_plain_text(
    report: WeatherReport,
    international_news: list[NewsItem],
    indian_news: list[NewsItem],
) -> str:
    """Build a plain-text fallback version of the weather and news email."""
    feels = f"{report.feels_like_c:.1f} C" if report.feels_like_c is not None else "N/A"
    hum = f"{report.humidity_pct}%" if report.humidity_pct is not None else "N/A"
    rain = f"{report.rain_probability_pct}%" if report.rain_probability_pct is not None else "N/A"

    lines = [
        "DAILY WEATHER AND NEWS BRIEFING",
        f"Generated: {report.fetched_at} ({report.timezone})",
        f"Location : {report.location.display_label()} (Lat {report.location.latitude}, Lon {report.location.longitude})",
        "",
        "CURRENT WEATHER",
        f"- Condition       : {report.condition}",
        f"- Temperature     : {report.temperature_c:.1f} C (Feels like {feels})",
        f"- Humidity        : {hum}",
        f"- Rain Probability: {rain}",
        f"- Wind Speed      : {report.wind_speed_kmh:.1f} km/h",
        f"- Sunrise/Sunset  : {report.sunrise or 'N/A'} / {report.sunset or 'N/A'}",
        "",
        "3-DAY FORECAST",
    ]
    for day in report.daily_forecast:
        lines.append(
            f"- {day['date']}: {day['condition']}, {day['temp_min_c']}-{day['temp_max_c']} C, "
            f"Max Rain {day['rain_prob_max_pct']}%"
        )

    lines.extend(["", "TOP 2 INTERNATIONAL NEWS HEADLINES"])
    if international_news:
        for idx, item in enumerate(international_news, start=1):
            lines.append(f"{idx}. {item.title} ({item.source})")
            if item.link:
                lines.append(f"   {item.link}")
    else:
        lines.append("No international headlines available.")

    lines.extend(["", "TOP 2 INDIAN NEWS HEADLINES"])
    if indian_news:
        for idx, item in enumerate(indian_news, start=1):
            lines.append(f"{idx}. {item.title} ({item.source})")
            if item.link:
                lines.append(f"   {item.link}")
    else:
        lines.append("No Indian headlines available.")

    return "\n".join(lines) + "\n"


def validate_email_credentials(config: AppConfig) -> tuple[bool, str]:
    """Check that sender, app password, and at least one receiver are configured."""
    if not config.sender_email or not is_valid_email(config.sender_email):
        return False, "SENDER_EMAIL is missing or invalid."
    if not config.gmail_app_password:
        return False, "GMAIL_APP_PASSWORD is missing."
    if not config.receiver_emails:
        return False, "RECEIVER_EMAILS is missing or contains no valid email addresses."
    return True, ""


def send_weather_email(
    config: AppConfig,
    report: WeatherReport,
    international_news: list[NewsItem],
    indian_news: list[NewsItem],
) -> None:
    """Send the formatted HTML + plain-text email via Gmail SMTP."""
    ok, err = validate_email_credentials(config)
    if not ok:
        raise ValueError(err)

    subject = f"Weather & News Briefing: {report.location.display_label()} ({report.fetched_at[:10]})"
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = config.sender_email
    msg["To"] = ", ".join(config.receiver_emails)

    plain_body = build_email_plain_text(report, international_news, indian_news)
    html_body = build_email_html(report, international_news, indian_news)

    msg.attach(MIMEText(plain_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    def _deliver(use_ssl: bool) -> None:
        server = (
            smtplib.SMTP_SSL(GMAIL_SMTP_HOST, GMAIL_SMTP_SSL_PORT, timeout=REQUEST_TIMEOUT_SECONDS)
            if use_ssl
            else smtplib.SMTP(GMAIL_SMTP_HOST, GMAIL_SMTP_PORT, timeout=REQUEST_TIMEOUT_SECONDS)
        )
        try:
            server.ehlo()
            if not use_ssl:
                server.starttls()
                server.ehlo()
            server.login(config.sender_email, config.gmail_app_password.replace(" ", ""))
            server.sendmail(config.sender_email, config.receiver_emails, msg.as_string())
        finally:
            try:
                server.quit()
            except Exception:
                pass

    try:
        _deliver(use_ssl=False)
    except (smtplib.SMTPServerDisconnected, ConnectionError, TimeoutError):
        _deliver(use_ssl=True)


# ---------------------------------------------------------------------------
# Automated Entrypoint
# ---------------------------------------------------------------------------
def main() -> int:
    """Run the automated weather, news, and email notification pipeline."""
    try:
        config = load_config()
    except (ValueError, requests.RequestException) as exc:
        logger.error("Configuration error: %s", exc)
        return 1

    assert config.location is not None
    logger.info("Fetching weather for %s...", config.location.display_label())
    try:
        report = fetch_weather_data(config.location)
    except (requests.RequestException, ValueError) as exc:
        logger.error("Failed to fetch weather data: %s", exc)
        return 1

    display_weather_report(report)

    international_news = fetch_international_news(limit=2)
    indian_news = fetch_indian_news(limit=2)

    display_news_section("TOP 2 INTERNATIONAL NEWS HEADLINES", international_news)
    display_news_section("TOP 2 INDIAN NEWS HEADLINES", indian_news)

    try:
        send_weather_email(config, report, international_news, indian_news)
        logger.info("Email sent successfully to %s.", ", ".join(config.receiver_emails))
    except smtplib.SMTPAuthenticationError:
        logger.error(
            "Gmail SMTP authentication failed. Verify SENDER_EMAIL and 16-character GMAIL_APP_PASSWORD."
        )
        return 1
    except (smtplib.SMTPException, OSError, ValueError) as exc:
        logger.error("Failed to send email: %s", exc)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
