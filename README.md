# Automated Weather & News Briefing Agent

An automated Python application that fetches coordinate-based weather updates and forecasts from Open-Meteo, retrieves the top 2 international and top 2 Indian news headlines, and delivers a clean HTML email briefing via Gmail SMTP. Designed to run both locally and automatically via GitHub Actions.

## Key Capabilities

- **Automated Execution:** Runs without manual input locally or in CI/CD via GitHub Actions.
- **Weather Updates & Forecast:** Fetches current temperature, feels-like temperature, weather condition, humidity, rain probability, wind speed, sunrise/sunset times, and a 3-day forecast in Metric units (`C`, `km/h`) from Open-Meteo.
- **International News:** Displays and emails the top 2 latest international news headlines (via GNews free-tier API, with BBC World News RSS fallback).
- **Indian News:** Displays and emails the top 2 latest Indian news headlines (via GNews free-tier API, with Google News India RSS fallback).
- **Clean HTML Email:** Sends an emoji-free, table-based HTML report (with plain-text fallback) via Gmail SMTP (`STARTTLS`).
- **GitHub Actions Scheduling:** Configured in `.github/workflows/weather.yml` to run daily at 7:00 AM IST (1:30 AM UTC) and on demand via `workflow_dispatch`.

## Project Structure

```text
weather app/
├── .github/
│   └── workflows/
│       └── weather.yml   # GitHub Actions daily & manual workflow
├── weather_agent.py      # Automated weather, news, and email script
├── requirements.txt      # Python package dependencies
├── .env.example          # Environment variable template
├── .gitignore            # Excludes .env and Python cache files
└── README.md             # Project documentation
```

## Local Setup & Execution

1. **Install dependencies:**
   ```powershell
   pip install -r requirements.txt
   ```

2. **Configure `.env`:**
   Copy `.env.example` to `.env` and fill in your values:
   ```env
   SENDER_EMAIL=your_email@gmail.com
   GMAIL_APP_PASSWORD=your_16_char_app_password
   RECEIVER_EMAILS=recipient1@example.com,recipient2@example.com
   DEFAULT_LOCATION_NAME=Bengaluru
   DEFAULT_LATITUDE=
   DEFAULT_LONGITUDE=
   INTERNATIONAL_NEWS_API_KEY=your_international_gnews_api_key_here
   INDIAN_NEWS_API_KEY=your_indian_gnews_api_key_here
   ```
   *(Provide `DEFAULT_LOCATION_NAME` or both `DEFAULT_LATITUDE` and `DEFAULT_LONGITUDE`.)*

3. **Run the script:**
   ```powershell
   python weather_agent.py
   ```

## GitHub Actions Setup

1. Open your repository on GitHub and go to **Settings > Secrets and variables > Actions**.
2. Add the following **Repository secrets**:
   - `SENDER_EMAIL` — Your Gmail address.
   - `GMAIL_APP_PASSWORD` — Your 16-character Gmail App Password.
   - `RECEIVER_EMAILS` — Comma-separated recipient email address(es).
   - `DEFAULT_LOCATION_NAME` — City/place name (e.g., `Bengaluru`), or leave empty if using coordinates.
   - `DEFAULT_LATITUDE` — Optional latitude (required if `DEFAULT_LOCATION_NAME` is empty).
   - `DEFAULT_LONGITUDE` — Optional longitude (required if `DEFAULT_LOCATION_NAME` is empty).
   - `INTERNATIONAL_NEWS_API_KEY` — Free-tier GNews API key for international news from [gnews.io](https://gnews.io/) (falls back to RSS if omitted).
   - `INDIAN_NEWS_API_KEY` — Free-tier GNews API key for Indian news from [gnews.io](https://gnews.io/) (falls back to RSS if omitted).
3. Go to **Actions > Daily Weather and News Briefing** and click **Run workflow** to trigger a manual test run. The scheduled run executes automatically every day at 7:00 AM IST (1:30 AM UTC).

## Security Notes

- Never commit `.env` or hardcode credentials in source files.
- `.gitignore` excludes `.env` from version control.
