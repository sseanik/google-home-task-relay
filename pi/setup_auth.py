#!/usr/bin/env python3
"""
Google Authentication Setup for Google Home Task Relay

This script handles the OAuth2 authentication for:
1. Google Assistant SDK (for broadcasts) - optional
2. Google Tasks API (for task completion)

Prerequisites:
1. Google Cloud project with APIs enabled:
   - Google Tasks API (required)
   - Google Assistant API (only if using broadcast mode)
2. OAuth 2.0 credentials (TVs and Limited Input devices type)

Usage:
    python3 setup_auth.py              # Full setup (Assistant + Tasks)
    python3 setup_auth.py --tasks-only # Tasks API only (for TTS mode)

The script will:
1. Guide you through the auth flow
2. Save credentials to ~/.config/task-relay/
"""

import argparse
import json
import os
import time
from pathlib import Path

import requests
from google_auth_oauthlib.flow import InstalledAppFlow
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request

# Configuration
CONFIG_DIR = Path.home() / ".config" / "task-relay"
CLIENT_SECRETS_FILE = CONFIG_DIR / "client_secret.json"
ASSISTANT_CREDENTIALS_FILE = CONFIG_DIR / "credentials.json"
TASKS_CREDENTIALS_FILE = CONFIG_DIR / "tasks_credentials.json"

# Scopes
ASSISTANT_SCOPES = [
    "https://www.googleapis.com/auth/assistant-sdk-prototype"
]
TASKS_SCOPES = [
    "https://www.googleapis.com/auth/tasks"
]


def ensure_config_dir():
    """Ensure the config directory exists."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Config directory: {CONFIG_DIR}")


def check_client_secrets():
    """Check if client secrets file exists."""
    if not CLIENT_SECRETS_FILE.exists():
        print("\n" + "=" * 60)
        print("CLIENT SECRET NOT FOUND")
        print("=" * 60)
        print(f"\nPlease download your OAuth 2.0 credentials from Google Cloud Console")
        print(f"and save them as:\n  {CLIENT_SECRETS_FILE}")
        print("\nSteps:")
        print("1. Go to https://console.cloud.google.com/apis/credentials")
        print("2. Click 'Create Credentials' > 'OAuth client ID'")
        print("3. Select 'Desktop app' as application type")
        print("4. Download the JSON file")
        print(f"5. Save it as: {CLIENT_SECRETS_FILE}")
        return False
    return True


def run_auth_flow(scopes: list, credentials_file: Path, name: str):
    """
    Run the OAuth2 device flow for a set of scopes.

    Args:
        scopes: List of OAuth scopes
        credentials_file: Path to save credentials
        name: Name for display purposes
    """
    print(f"\n--- {name} Authentication ---")

    # Check for existing credentials
    if credentials_file.exists():
        print(f"Existing credentials found at {credentials_file}")
        try:
            with open(credentials_file, 'r') as f:
                creds_data = json.load(f)
            creds = Credentials(
                token=creds_data.get('access_token'),
                refresh_token=creds_data.get('refresh_token'),
                token_uri=creds_data.get('token_uri', 'https://oauth2.googleapis.com/token'),
                client_id=creds_data.get('client_id'),
                client_secret=creds_data.get('client_secret'),
                scopes=creds_data.get('scopes', scopes)
            )
            if creds.expired and creds.refresh_token:
                print("Credentials expired, refreshing...")
                creds.refresh(Request())
                save_credentials(creds, credentials_file, scopes)
                print("✓ Credentials refreshed successfully")
                return True
            elif creds.valid:
                print("✓ Existing credentials are valid")
                return True
        except Exception as e:
            print(f"Could not use existing credentials: {e}")
            print("Will run new auth flow...")

    # Load client secrets
    with open(CLIENT_SECRETS_FILE, 'r') as f:
        client_config = json.load(f)

    # Get client credentials (handle both 'installed' and 'tvs_and_limited_input' types)
    if 'installed' in client_config:
        client_data = client_config['installed']
    elif 'tvs_and_limited_input' in client_config:
        client_data = client_config['tvs_and_limited_input']
    else:
        print("ERROR: Unsupported client_secret.json format")
        return False

    client_id = client_data['client_id']
    client_secret = client_data['client_secret']

    # Try Device Flow first (works for Tasks API)
    print("\n--- Trying Device Authorization Flow ---")
    device_response = requests.post(
        'https://oauth2.googleapis.com/device/code',
        data={
            'client_id': client_id,
            'scope': ' '.join(scopes)
        }
    )

    if device_response.status_code == 200:
        device_data = device_response.json()
        device_code = device_data['device_code']
        user_code = device_data['user_code']
        verification_url = device_data['verification_url']
        interval = device_data.get('interval', 5)

        print(f"\n1. Go to: {verification_url}")
        print(f"\n2. Enter this code: {user_code}")
        print("\n3. Sign in and allow access")
        print("\nWaiting for authorization", end="", flush=True)

        # Poll for authorization
        while True:
            time.sleep(interval)
            print(".", end="", flush=True)

            token_response = requests.post(
                'https://oauth2.googleapis.com/token',
                data={
                    'client_id': client_id,
                    'client_secret': client_secret,
                    'device_code': device_code,
                    'grant_type': 'urn:ietf:params:oauth:grant-type:device_code'
                }
            )

            token_data = token_response.json()

            if 'access_token' in token_data:
                print(" Done!")
                creds = Credentials(
                    token=token_data['access_token'],
                    refresh_token=token_data.get('refresh_token'),
                    token_uri='https://oauth2.googleapis.com/token',
                    client_id=client_id,
                    client_secret=client_secret,
                    scopes=scopes
                )
                break
            elif token_data.get('error') == 'authorization_pending':
                continue
            elif token_data.get('error') == 'slow_down':
                interval += 2
                continue
            else:
                print(f"\nERROR: {token_data.get('error_description', token_data)}")
                return False
    else:
        # Fall back to manual redirect flow (for Assistant SDK with Desktop app client)
        print("Device flow not supported for this scope.")
        print("\n--- Using Manual Authorization Flow ---")

        flow = InstalledAppFlow.from_client_secrets_file(
            str(CLIENT_SECRETS_FILE),
            scopes=scopes,
            redirect_uri='http://localhost:8080/'
        )

        auth_url, _ = flow.authorization_url(
            access_type='offline',
            prompt='consent'
        )

        print("\n1. Open this URL in your browser:")
        print(f"\n   {auth_url}\n")
        print("2. Sign in and click 'Allow'")
        print("3. You'll see an error page (localhost refused to connect) - THIS IS OK!")
        print("4. Copy the FULL URL from your browser's address bar")
        print("   (It will look like: http://localhost:8080/?code=4/0Axx...&scope=...)")

        redirect_response = input("\n5. Paste the full URL here: ").strip()

        # Extract the authorization code from the URL
        from urllib.parse import urlparse, parse_qs
        parsed = urlparse(redirect_response)
        query_params = parse_qs(parsed.query)

        if 'code' not in query_params:
            print("ERROR: Could not find authorization code in URL")
            return False

        auth_code = query_params['code'][0]

        # Exchange the code for credentials
        flow.fetch_token(code=auth_code)
        creds = flow.credentials

    # Save credentials
    save_credentials(creds, credentials_file, scopes)
    print(f"✓ Credentials saved to {credentials_file}")
    return True


def save_credentials(creds: Credentials, credentials_file: Path, scopes: list):
    """Save credentials to a JSON file."""
    creds_data = {
        'access_token': creds.token,
        'refresh_token': creds.refresh_token,
        'token_uri': creds.token_uri,
        'client_id': creds.client_id,
        'client_secret': creds.client_secret,
        'scopes': list(scopes)
    }
    with open(credentials_file, 'w') as f:
        json.dump(creds_data, f, indent=2)
    os.chmod(credentials_file, 0o600)  # Secure the file


def setup_device_config():
    """
    Create device configuration for Google Assistant.

    Device model registration is no longer required - using defaults.
    """
    device_config_file = CONFIG_DIR / "device_config.json"

    if device_config_file.exists():
        with open(device_config_file, 'r') as f:
            config = json.load(f)
        print(f"\n✓ Device config found:")
        print(f"  Model ID: {config.get('device_model_id')}")
        print(f"  Device ID: {config.get('device_id')}")
        return

    print("\n--- Device Configuration ---")
    print("Using default device configuration (registration not required)")

    # Use sensible defaults - no registration needed
    model_id = "task-relay-pi"
    device_id = "task-relay-pi-001"

    config = {
        "device_model_id": model_id,
        "device_id": device_id
    }

    with open(device_config_file, 'w') as f:
        json.dump(config, f, indent=2)

    print(f"✓ Device config saved with defaults:")
    print(f"  Model ID: {model_id}")
    print(f"  Device ID: {device_id}")


def test_assistant():
    """Test the Google Assistant connection."""
    print("\n--- Testing Google Assistant ---")

    try:
        from assistant import create_assistant
        assistant = create_assistant()
        print("✓ Assistant client created successfully")

        response = input("\nSend test broadcast? [y/N]: ").strip().lower()
        if response in ('y', 'yes'):
            result = assistant.assist("broadcast test message from Task Relay")
            if result["success"]:
                print("✓ Test broadcast sent!")
            else:
                print(f"✗ Broadcast failed: {result.get('error')}")
    except Exception as e:
        print(f"✗ Failed to create assistant: {e}")


def test_tasks_api():
    """Test the Google Tasks API connection."""
    print("\n--- Testing Google Tasks API ---")

    try:
        from tasks_api import TasksAPIClient
        client = TasksAPIClient(str(TASKS_CREDENTIALS_FILE))
        lists = client.get_task_lists()

        if lists:
            print(f"✓ Found {len(lists)} task list(s):")
            for lst in lists[:5]:
                print(f"    - {lst['title']}")
        else:
            print("✓ Connected but no task lists found")
    except Exception as e:
        print(f"✗ Failed to connect to Tasks API: {e}")


def main():
    parser = argparse.ArgumentParser(
        description="Google Home Task Relay Authentication Setup",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python3 setup_auth.py              # Full setup (Assistant + Tasks)
  python3 setup_auth.py --tasks-only # Tasks API only (for TTS mode)
        """
    )
    parser.add_argument(
        '--tasks-only',
        action='store_true',
        help='Only set up Tasks API authentication (skip Google Assistant SDK)'
    )
    args = parser.parse_args()

    tasks_only = args.tasks_only

    print("=" * 60)
    print("Google Home Task Relay - Authentication Setup")
    print("=" * 60)

    # Ensure config directory
    ensure_config_dir()

    # Check for client secrets
    if not check_client_secrets():
        return 1

    if tasks_only:
        print("\nThis script will set up authentication for:")
        print("  - Google Tasks API (for task completion)")
        print("\n  (Skipping Google Assistant SDK - using TTS mode)")
    else:
        print("\nThis script will set up authentication for:")
        print("  1. Google Assistant SDK (for voice broadcasts)")
        print("  2. Google Tasks API (for task completion)")

    # Assistant auth (skip if --tasks-only)
    if not tasks_only:
        print("\n" + "=" * 60)
        print("STEP 1: Google Assistant SDK")
        print("=" * 60)

        if not run_auth_flow(ASSISTANT_SCOPES, ASSISTANT_CREDENTIALS_FILE, "Google Assistant"):
            print("Assistant auth failed")
            return 1

    # Tasks API auth
    print("\n" + "=" * 60)
    step_num = "STEP 1" if tasks_only else "STEP 2"
    print(f"{step_num}: Google Tasks API")
    print("=" * 60)

    if not run_auth_flow(TASKS_SCOPES, TASKS_CREDENTIALS_FILE, "Google Tasks"):
        print("Tasks API auth failed")
        return 1

    # Device config (skip if --tasks-only)
    if not tasks_only:
        print("\n" + "=" * 60)
        print("STEP 3: Device Configuration")
        print("=" * 60)

        setup_device_config()

    # Test connections
    print("\n" + "=" * 60)
    step_num = "STEP 2" if tasks_only else "STEP 4"
    print(f"{step_num}: Test Connections")
    print("=" * 60)

    test_response = input("\nRun connection tests? [Y/n]: ").strip().lower()
    if test_response not in ('n', 'no'):
        if not tasks_only:
            test_assistant()
        test_tasks_api()

    print("\n" + "=" * 60)
    print("Setup Complete!")
    print("=" * 60)
    print("\nCredentials saved to:")
    if not tasks_only:
        print(f"  - {ASSISTANT_CREDENTIALS_FILE}")
    print(f"  - {TASKS_CREDENTIALS_FILE}")
    print("\nYou can now run the Task Relay server:")
    print("  python3 server.py")

    return 0


if __name__ == "__main__":
    exit(main())
