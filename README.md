# AI-Powered Weather Agent

A console-based Python application that retrieves coordinate-based real-time weather data from Open-Meteo, generates grounded travel guidance using the Groq LLM API, and delivers formatted HTML email notifications through Gmail SMTP on demand or on a configurable schedule.

## Key Capabilities

- **Exact Location Detection:** Supports city/place search via the Open-Meteo Geocoding API as well as direct Latitude and Longitude input with range validation.
- **Real-Time Weather & Forecasts:** Fetches current temperature, feels-like temperature, humidity, rain probability, wind speed, weather condition, sunrise/sunset times, 12-hour outlook, and a 3-day forecast in Metric units (`°C`, `km/h`).
- **Groq AI Travel Guidance:** Produces concise, practical travel recommendations grounded strictly in the retrieved weather metrics.
- **Professional Email Notifications:** Sends emoji-free, table-based HTML reports (with plain-text fallback) to one or more recipients via Gmail SMTP (`STARTTLS`).
- **Interactive Confirmation Gates:** Displays an email preview and requires explicit user confirmation before sending emails or activating scheduled jobs.
- **Flexible Scheduling:** Supports both daily (`HH:MM`) and interval-based (`minutes` or `hours`) notifications with duplicate-slot prevention.

## Project Structure

```text
weather app/
├── weather_agent.py   # Complete console application
├── requirements.txt   # Python package dependencies
├── .env.example       # Environment variable template
├── .gitignore         # Excludes .env and Python cache files
└── README.md          # Project documentation
```

## Prerequisites

- Python 3.10 or higher
- A [Groq API key](https://console.groq.com/)
- A Gmail account with 2-Step Verification enabled and a generated [Gmail App Password](https://support.google.com/accounts/answer/185833)

## Setup & Installation

1. **Install dependencies:**
   ```powershell
   pip install -r requirements.txt
   ```

2. **Create and configure `.env`:**
   Copy `.env.example` to `.env` and fill in your credentials:
   ```env
   GROQ_API_KEY=your_groq_api_key_here
   GROQ_MODEL=llama-3.3-70b-versatile

   SENDER_EMAIL=your_email@gmail.com
   GMAIL_APP_PASSWORD=your_16_char_app_password
   RECEIVER_EMAILS=recipient1@example.com,recipient2@example.com

   DEFAULT_LOCATION_NAME=
   DEFAULT_LATITUDE=
   DEFAULT_LONGITUDE=
   ```

## Usage

Run the application from the project directory:

```powershell
python weather_agent.py
```

### Menu Options

1. **Configure Location:** Search by city name or enter exact Latitude and Longitude.
2. **Fetch & Display Weather Information:** Retrieve and view current metrics, 12-hour outlook, and 3-day forecast.
3. **Generate & Display AI Travel Recommendations:** Generate travel advice based on the live weather report.
4. **Configure Sender Email, App Password & Groq Model:** Update sender credentials or switch the Groq model at runtime.
5. **Configure Receiver Email Addresses:** Add or update one or more recipient email addresses.
6. **Preview Email Report:** Inspect the subject, recipients, and report content before sending.
7. **Send Email Notification Now:** Preview and confirm before sending via Gmail SMTP.
8. **Schedule Automated Email Notifications:** Configure a daily (`HH:MM`) or interval schedule and run until stopped with `Ctrl+C`.
9. **View Project Description & Configuration Status:** Check active settings (sensitive credentials are masked).
0. **Exit:** Close the application.

## Security Notes

- Never commit `.env` or share API keys and Gmail App Passwords.
- `.gitignore` is configured to exclude `.env` from version control.
