# Withings to Garmin data sync

Sync weight and body-fat measurements from Withings to Garmin Connect.

## Setup

1. Install Python 3.10+.
2. Install dependencies:

   ```bash
   python3 -m pip install -r requirements.txt
   ```

3. Create a Withings developer app and complete OAuth to obtain a refresh token.
   See https://developer.withings.com/oauth2/ for details.
4. Copy `.env.example` to `.env` and fill in the values.
5. Run the sync:

   ```bash
   python3 sync.py --env-file .env
   ```

## Environment variables

- `WITHINGS_CLIENT_ID`: Withings API client ID.
- `WITHINGS_CLIENT_SECRET`: Withings API client secret.
- `WITHINGS_REFRESH_TOKEN`: OAuth2 refresh token.
- `WITHINGS_ACCESS_TOKEN`: Optional access token (used if no refresh needed).
- `WITHINGS_TOKEN_EXPIRES_AT`: Optional epoch seconds for the access token expiry.
- `GARMIN_EMAIL`: Garmin Connect email.
- `GARMIN_PASSWORD`: Garmin Connect password.
- `GARMIN_IS_CN`: Set to `true` if using Garmin China.
- `GARMIN_MFA_CODE`: Optional MFA code (leave empty to be prompted).
- `WITHINGS_TOKEN_FILE`: Path to store Withings tokens.
- `GARMIN_TOKEN_FILE`: Path to store Garmin tokens.
- `SYNC_STATE_FILE`: Path to store the last synced timestamp.

## Usage

- Dry run (no upload):

  ```bash
  python3 sync.py --env-file .env --dry-run
  ```

- Sync from a specific timestamp (ISO-8601 or epoch seconds):

  ```bash
  python3 sync.py --env-file .env --since 2024-01-01T00:00:00Z
  ```

- Limit uploads:

  ```bash
  python3 sync.py --env-file .env --limit 5
  ```

## State files

The script writes tokens and sync state to local JSON files (ignored by git):

- `.withings_tokens.json`
- `.garmin_tokens.json`
- `.sync_state.json`