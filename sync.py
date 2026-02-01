#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional

import requests
from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

WITHINGS_OAUTH_URL = "https://wbsapi.withings.net/v2/oauth2"
WITHINGS_MEASURE_URL = "https://wbsapi.withings.net/measure"


@dataclass(frozen=True)
class WithingsMeasurement:
    timestamp: int
    weight_kg: float
    fat_percent: Optional[float]
    group_id: Optional[int]


def load_env_file(path: Optional[str]) -> None:
    if not path or not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export ") :]
            key, _, value = line.partition("=")
            if not key:
                continue
            value = value.strip()
            if value and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            os.environ.setdefault(key, value)


def load_json(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid JSON in {path}: {exc}") from exc


def save_json(path: str, payload: Dict[str, Any]) -> None:
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")


def parse_since(value: Optional[str]) -> Optional[int]:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return int(value)
    try:
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(
            "Invalid --since value. Use epoch seconds or ISO-8601."
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


def build_withings_tokens(token_file: str) -> Dict[str, Any]:
    tokens = load_json(token_file)
    env_map = {
        "client_id": os.environ.get("WITHINGS_CLIENT_ID"),
        "client_secret": os.environ.get("WITHINGS_CLIENT_SECRET"),
        "access_token": os.environ.get("WITHINGS_ACCESS_TOKEN"),
        "refresh_token": os.environ.get("WITHINGS_REFRESH_TOKEN"),
        "expires_at": os.environ.get("WITHINGS_TOKEN_EXPIRES_AT"),
    }
    for key, value in env_map.items():
        if value:
            tokens[key] = value
    if "expires_at" in tokens and tokens["expires_at"] is not None:
        try:
            tokens["expires_at"] = int(tokens["expires_at"])
        except ValueError as exc:
            raise RuntimeError("WITHINGS_TOKEN_EXPIRES_AT must be an integer") from exc
    return tokens


def refresh_withings_token(tokens: Dict[str, Any]) -> Dict[str, Any]:
    required = ("client_id", "client_secret", "refresh_token")
    missing = [key for key in required if not tokens.get(key)]
    if missing:
        raise RuntimeError(
            "Missing Withings credentials: " + ", ".join(missing)
        )
    payload = {
        "action": "refresh_token",
        "client_id": tokens["client_id"],
        "client_secret": tokens["client_secret"],
        "refresh_token": tokens["refresh_token"],
    }
    response = requests.post(WITHINGS_OAUTH_URL, data=payload, timeout=30)
    response.raise_for_status()
    data = response.json()
    if data.get("status") != 0:
        raise RuntimeError(f"Withings token refresh failed: {data}")
    body = data.get("body", {})
    tokens["access_token"] = body.get("access_token")
    tokens["refresh_token"] = body.get("refresh_token", tokens["refresh_token"])
    tokens["expires_at"] = int(time.time()) + int(body.get("expires_in", 0))
    tokens["userid"] = body.get("userid", tokens.get("userid"))
    return tokens


def ensure_withings_access_token(
    tokens: Dict[str, Any], token_file: str
) -> str:
    now = int(time.time())
    expires_at = int(tokens.get("expires_at") or 0)
    access_token = tokens.get("access_token")
    if access_token and not expires_at:
        logging.warning(
            "WITHINGS_TOKEN_EXPIRES_AT not set; using access token as-is."
        )
        return access_token
    if access_token and expires_at - now > 300:
        return access_token
    tokens = refresh_withings_token(tokens)
    save_json(token_file, tokens)
    access_token = tokens.get("access_token")
    if not access_token:
        raise RuntimeError("Withings access token missing after refresh.")
    return access_token


def fetch_measure_groups(
    access_token: str, since_ts: Optional[int]
) -> Iterable[Dict[str, Any]]:
    headers = {"Authorization": f"Bearer {access_token}"}
    params: Dict[str, Any] = {"action": "getmeas", "category": 1}
    if since_ts:
        params["lastupdate"] = int(since_ts)
    offset = 0
    while True:
        params["offset"] = offset
        response = requests.get(
            WITHINGS_MEASURE_URL, params=params, headers=headers, timeout=30
        )
        response.raise_for_status()
        data = response.json()
        if data.get("status") != 0:
            raise RuntimeError(f"Withings measure fetch failed: {data}")
        body = data.get("body", {})
        for group in body.get("measuregrps", []):
            yield group
        if not body.get("more"):
            break
        next_offset = body.get("offset")
        if next_offset is None or next_offset == offset:
            break
        offset = next_offset


def parse_measurements(groups: Iterable[Dict[str, Any]]) -> list[WithingsMeasurement]:
    measurements: list[WithingsMeasurement] = []
    for group in groups:
        timestamp = group.get("date")
        if not timestamp:
            continue
        weight_kg = None
        fat_percent = None
        for measure in group.get("measures", []):
            value = measure.get("value")
            unit = measure.get("unit")
            if value is None or unit is None:
                continue
            scaled = float(value) * (10 ** int(unit))
            if measure.get("type") == 1:
                weight_kg = scaled
            elif measure.get("type") == 8:
                fat_percent = scaled
        if weight_kg is None or weight_kg <= 0:
            continue
        measurements.append(
            WithingsMeasurement(
                timestamp=int(timestamp),
                weight_kg=weight_kg,
                fat_percent=fat_percent,
                group_id=group.get("grpid"),
            )
        )
    measurements.sort(key=lambda item: (item.timestamp, item.group_id or 0))
    return measurements


def iso_timestamp(epoch_seconds: int) -> str:
    return datetime.fromtimestamp(epoch_seconds, tz=timezone.utc).isoformat()


def build_garmin_client(token_file: str) -> Garmin:
    email = os.environ.get("GARMIN_EMAIL")
    password = os.environ.get("GARMIN_PASSWORD")
    if not email or not password:
        raise RuntimeError("GARMIN_EMAIL and GARMIN_PASSWORD are required.")

    is_cn = os.environ.get("GARMIN_IS_CN", "").lower() in {"1", "true", "yes"}

    def prompt_mfa() -> str:
        mfa = os.environ.get("GARMIN_MFA_CODE")
        if mfa:
            return mfa
        return input("Enter Garmin MFA code: ").strip()

    client = Garmin(
        email=email,
        password=password,
        is_cn=is_cn,
        prompt_mfa=prompt_mfa,
    )
    client.login(tokenstore=token_file)
    return client


def sync_measurements(
    measurements: list[WithingsMeasurement],
    garmin: Garmin,
    dry_run: bool,
) -> int:
    sent = 0
    for measurement in measurements:
        timestamp = iso_timestamp(measurement.timestamp)
        if dry_run:
            logging.info(
                "Dry run: %s kg (fat %s) at %s",
                measurement.weight_kg,
                measurement.fat_percent,
                timestamp,
            )
            sent += 1
            continue
        logging.info(
            "Uploading %s kg (fat %s) at %s",
            measurement.weight_kg,
            measurement.fat_percent,
            timestamp,
        )
        garmin.add_body_composition(
            timestamp=timestamp,
            weight=measurement.weight_kg,
            percent_fat=measurement.fat_percent,
        )
        sent += 1
    return sent


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Sync Withings weight data to Garmin Connect."
    )
    parser.add_argument(
        "--env-file",
        default=os.environ.get("ENV_FILE"),
        help="Optional .env file with credentials.",
    )
    parser.add_argument(
        "--withings-token-file",
        default=os.environ.get("WITHINGS_TOKEN_FILE", ".withings_tokens.json"),
        help="Path to store Withings tokens.",
    )
    parser.add_argument(
        "--garmin-token-file",
        default=os.environ.get("GARMIN_TOKEN_FILE", ".garmin_tokens.json"),
        help="Path to store Garmin tokens.",
    )
    parser.add_argument(
        "--state-file",
        default=os.environ.get("SYNC_STATE_FILE", ".sync_state.json"),
        help="Path to store sync state.",
    )
    parser.add_argument(
        "--since",
        help="Override last sync time (epoch seconds or ISO-8601).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Limit number of measurements sent (oldest first).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be uploaded without sending.",
    )
    parser.add_argument(
        "--verbose", action="store_true", help="Enable debug logging."
    )

    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s: %(message)s",
    )

    load_env_file(args.env_file)

    state = load_json(args.state_file)
    if args.since is not None:
        since_ts = parse_since(args.since)
    else:
        since_ts = state.get("last_synced_ts")
    if since_ts is not None:
        since_ts = int(since_ts)
    if since_ts:
        logging.info("Fetching Withings data since %s", iso_timestamp(int(since_ts)))
    else:
        logging.info("Fetching all Withings data (no previous sync state).")

    tokens = build_withings_tokens(args.withings_token_file)
    access_token = ensure_withings_access_token(tokens, args.withings_token_file)
    groups = list(fetch_measure_groups(access_token, since_ts))
    measurements = parse_measurements(groups)
    if since_ts:
        measurements = [
            item for item in measurements if item.timestamp > int(since_ts)
        ]
    if args.limit:
        measurements = measurements[: args.limit]

    if not measurements:
        logging.info("No new measurements to sync.")
        return 0

    logging.info("Found %d measurement(s) to sync.", len(measurements))

    garmin = None
    if not args.dry_run:
        try:
            garmin = build_garmin_client(args.garmin_token_file)
        except (
            GarminConnectAuthenticationError,
            GarminConnectConnectionError,
            GarminConnectTooManyRequestsError,
        ) as exc:
            logging.error("Garmin login failed: %s", exc)
            return 1

    sent = sync_measurements(measurements, garmin, args.dry_run)
    logging.info("Uploaded %d measurement(s).", sent)

    if sent and not args.dry_run:
        state["last_synced_ts"] = measurements[sent - 1].timestamp
        state["last_synced_iso"] = iso_timestamp(state["last_synced_ts"])
        state["last_sync_at"] = iso_timestamp(int(time.time()))
        save_json(args.state_file, state)
        logging.info("Updated sync state in %s", args.state_file)

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as exc:
        logging.error("%s", exc)
        raise SystemExit(1)
