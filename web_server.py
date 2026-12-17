"""Lightweight local web server for the Weather & News Briefing dashboard."""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

from dotenv import load_dotenv

import weather_agent as wa

BASE_DIR = Path(__file__).resolve().parent
INDEX_FILE = BASE_DIR / "web" / "index.html"
PORT = int(os.getenv("WEB_PORT", "8000"))


def _resolve_web_location(city: Optional[str]) -> wa.LocationInfo:
    """Resolve location from query city, .env configuration, or fallback default."""
    load_dotenv()
    if city and city.strip():
        matches = wa.search_location_by_name(city.strip(), count=1)
        if not matches:
            raise ValueError(f"Could not find location '{city.strip()}'.")
        return matches[0]

    try:
        return wa.resolve_location_from_env()
    except ValueError:
        matches = wa.search_location_by_name("Bengaluru", count=1)
        if not matches:
            raise ValueError("Location is not configured in .env and default lookup failed.")
        return matches[0]


def _build_briefing_payload(city: Optional[str]) -> dict:
    """Fetch weather and news data and serialize for the web dashboard."""
    location = _resolve_web_location(city)
    report = wa.fetch_weather_data(location)
    intl_news = wa.fetch_international_news(limit=2)
    india_news = wa.fetch_indian_news(limit=2)

    return {
        "weather": {
            "location_label": report.location.display_label(),
            "latitude": report.location.latitude,
            "longitude": report.location.longitude,
            "fetched_at": report.fetched_at,
            "timezone": report.timezone,
            "temperature_c": report.temperature_c,
            "feels_like_c": report.feels_like_c,
            "humidity_pct": report.humidity_pct,
            "rain_probability_pct": report.rain_probability_pct,
            "wind_speed_kmh": report.wind_speed_kmh,
            "condition": report.condition,
            "sunrise": report.sunrise,
            "sunset": report.sunset,
            "hourly_windows": report.hourly_windows,
            "daily_forecast": report.daily_forecast,
        },
        "international_news": [asdict(item) for item in intl_news],
        "indian_news": [asdict(item) for item in india_news],
    }


class DashboardHandler(BaseHTTPRequestHandler):
    """Serve the static dashboard and JSON API endpoints."""

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            if not INDEX_FILE.exists():
                self.send_error(HTTPStatus.NOT_FOUND, "Dashboard HTML not found")
                return
            content = INDEX_FILE.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
            return

        if parsed.path == "/api/briefing":
            params = parse_qs(parsed.query)
            city = params.get("city", [""])[0]
            try:
                payload = _build_briefing_payload(city)
                self._send_json(HTTPStatus.OK, payload)
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/send-email":
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw_body.decode("utf-8"))
                city = str(body.get("city", "") or "")
                load_dotenv()
                raw_receivers = os.getenv("RECEIVER_EMAILS", "").strip()
                valid_receivers, _ = wa.parse_email_list(raw_receivers) if raw_receivers else ([], [])
                location = _resolve_web_location(city)
                config = wa.AppConfig(
                    sender_email=os.getenv("SENDER_EMAIL", "").strip(),
                    gmail_app_password=os.getenv("GMAIL_APP_PASSWORD", "").strip(),
                    receiver_emails=valid_receivers,
                    location=location,
                )
                report = wa.fetch_weather_data(location)
                intl_news = wa.fetch_international_news(limit=2)
                india_news = wa.fetch_indian_news(limit=2)
                wa.send_weather_email(config, report, intl_news, india_news)
                self._send_json(
                    HTTPStatus.OK,
                    {"message": f"Briefing email sent to {', '.join(config.receiver_emails)}."},
                )
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def log_message(self, format: str, *args) -> None:
        return


def main() -> None:
    """Start the local dashboard server."""
    server = ThreadingHTTPServer(("127.0.0.1", PORT), DashboardHandler)
    print(f"Weather & News Briefing website running at http://localhost:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
