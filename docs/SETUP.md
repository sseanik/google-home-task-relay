# Task Relay v3.2.0 Fresh Setup Guide

Three-account isolation architecture for protecting your Google Home devices.

## Overview

Task Relay uses a three-account model to isolate the Smart Home integration from your primary Google Home setup. This protects Account B's devices if Task Relay's HomeGraph integration ever gets corrupted.

### Account Structure

| Account | Role | What Goes Here | Risk Level |
|---------|------|----------------|------------|
| **A** (main) | GCP billing + Tasks data | Service account, Tasks OAuth | Medium - Tasks API only |
| **B** (protected) | Google Home owner | Devices, speakers, household | Protected - no Task Relay credentials |
| **C** (throwaway) | Smart Home action link | Nothing on Pi | Disposable - can recreate anytime |

### Mode: TTS Cast Only (No Broadcast)

- TTS synthesis via Account A's service account
- Cast to speakers via LAN (no account needed)
- If TTS fails → fail silently (no fallback)
- Removes need for Google Assistant SDK entirely

**Why this matters:** The old broadcast mode required Google Assistant SDK credentials which gave Task Relay more access to your account. TTS Cast only needs a service account with TTS permissions - it can't broadcast, access your devices, or interact with Google Home.

---

## Phase 1: Pi Setup (Fresh Start)

### 1.1 Reformat Pi

Flash fresh Raspberry Pi OS:

1. Download [Raspberry Pi Imager](https://www.raspberrypi.com/software/)
2. Choose Raspberry Pi OS Lite (32-bit for Zero W, 64-bit for Pi 4/5)
3. Click gear icon (or Ctrl+Shift+X) for advanced options:
   - Enable SSH
   - Set username: your choice (e.g., `pi`), password: your choice
   - Configure WiFi
   - Set hostname: `task-relay`
4. Write to SD card

### 1.2 First Boot

1. Insert SD card and power on Pi
2. Wait 2-3 minutes for first boot
3. SSH in: `ssh <your-username>@<pi-hostname>.local`

### 1.3 Install Dependencies

```bash
sudo apt update && sudo apt install -y python3-pip python3-venv git
```

### 1.4 Clone Repository

```bash
git clone https://github.com/sseanik/google-home-task-relay.git ~/google-home-task-relay
cd ~/google-home-task-relay/pi
python3 -m venv venv
source venv/bin/activate
pip install -r ../requirements.txt
```

**Note:** The path `~/google-home-task-relay` matches the systemd service configuration.

### 1.5 Create Config Directory

```bash
mkdir -p ~/.config/task-relay
```

---

## Phase 2: Google Cloud Setup (Account A)

Sign in to [Google Cloud Console](https://console.cloud.google.com/) with **Account A** (your main/GCP account).

### 2.1 Create GCP Project

1. Click the project dropdown at the top → **New Project**
2. Project name: "Task Relay" (or reuse existing)
3. Click **Create**
4. Select the new project from the dropdown

### 2.2 Enable APIs

1. Go to **APIs & Services** → **Library** (left sidebar)
2. Search for and enable each:
   - **Google Tasks API** - click Enable
   - **Cloud Text-to-Speech API** - click Enable

### 2.3 Create TTS Service Account

1. Go to **IAM & Admin** → **Service Accounts** (left sidebar)
2. Click **+ Create Service Account**
3. Service account name: `task-relay-tts`
4. Click **Create and Continue**
5. Skip the "Grant access" step → click **Continue**
6. Skip the "Grant users access" step → click **Done**
7. Click on the service account you just created
8. Go to **Keys** tab → **Add Key** → **Create new key**
9. Choose **JSON** → **Create**
10. Save the downloaded file as `tts-key.json`
11. Copy to Pi:
    ```bash
    scp tts-key.json <your-username>@<pi-hostname>.local:~/.config/task-relay/
    ```

### 2.4 Configure Google Auth Platform

1. Go to **APIs & Services** → **OAuth consent screen**
2. You'll see "Google auth platform not configured yet" - click **Get Started**
3. Fill in App Information:
   - App name: `Task Relay`
   - User support email: select your email
4. Fill in Audience:
   - Select **External**
5. Fill in Contact Information:
   - Developer contact email: your email
6. Click **Create** (takes you to dashboard)

Now add yourself as a test user:

7. On the dashboard, find **Audience** in the left sidebar (or look for "Test users" section)
8. Click **Add Users** → add **Account A's email** → **Save**

**Note:** Scopes will be requested automatically during the OAuth flow in Phase 3.

### 2.5 Create OAuth Client ID

1. Go to **APIs & Services** → **Credentials**
2. Click **+ Create Credentials** → **OAuth client ID**
3. Application type: **Desktop app**
4. Name: `Task Relay Pi`
5. Click **Create**
6. Click **Download JSON**
7. Rename the file to `client_secret.json`
8. Copy to Pi:
   ```bash
   scp client_secret.json <your-username>@<pi-hostname>.local:~/.config/task-relay/
   ```

---

## Phase 3: Tasks OAuth Setup (Account A)

On the Pi, run the Tasks-only OAuth flow:

```bash
cd ~/google-home-task-relay/pi
source venv/bin/activate
python3 setup_auth.py --tasks-only
```

**Sign in with Account A** when prompted (the account that has your task lists).

This creates: `~/.config/task-relay/tasks_credentials.json`

---

## Phase 4: Pi Environment Configuration

### 4.1 Create .env File

```bash
cp ~/google-home-task-relay/pi/.env.example ~/.config/task-relay/.env
nano ~/.config/task-relay/.env
```

Configure these required values:

```bash
# Generate token: python3 -c "import secrets; print(secrets.token_hex(16))"
PI_TOKEN=<your-generated-token>

# TTS Cast Configuration
GOOGLE_APPLICATION_CREDENTIALS=$HOME/.config/task-relay/tts-key.json
CHROMECAST_DEVICE=Broadcast Speakers
# CHROMECAST_IP=192.168.1.50  # Optional: direct IP avoids mDNS issues

# Network - IMPORTANT: Set to your Pi's actual IP address
LOCAL_HOME_PI_HOST=<pi-ip-address>
LOCAL_HOME_PI_PORT=5000

# Tasks API
TASKS_CREDENTIALS=$HOME/.config/task-relay/tasks_credentials.json
```

Find your Pi's IP address:
```bash
hostname -I
```

### 4.2 Create Speaker Group (Account B)

In the Google Home app, **signed in as Account B** (your protected account):

1. Go to **Devices** tab
2. Tap **+** → **Create speaker group**
3. Name it: `Broadcast Speakers`
4. Select the speakers you want to hear announcements
5. Tap **Save**

---

## Phase 5: Smart Home Integration Setup

### 5.1 Create Account C

Create a new Google account (e.g., `your-throwaway@example.com`).

This account is disposable - if Task Relay's HomeGraph integration ever gets corrupted, you just:
1. Unlink Task Relay from Account C
2. Remove Account C from household
3. Create a new throwaway account
4. Re-link

### 5.2 Add Account C to Household

In Google Home app (signed in as **Account B**):

1. Tap **Settings** (gear icon)
2. Tap **Household**
3. Tap **Invite member**
4. Enter Account C's email
5. Accept the invite from Account C's Google Home app

### 5.3 Set Up Tailscale Funnel

You need a tunnel to expose your Pi to the internet for Google's cloud fulfillment.

**Tailscale Funnel (Recommended)**

```bash
# On Pi
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up

# Enable Funnel (may require enabling in Tailscale admin console first)
sudo tailscale funnel 5000

# Get your Funnel URL
tailscale funnel status
# Note the URL (e.g., https://task-relay.tail1234.ts.net)
```

**Alternative: Cloudflared Tunnel**

If you prefer cloudflared over Tailscale:

```bash
# Download cloudflared (use armhf for Pi Zero W 32-bit, arm64 for Pi 4/5 64-bit)
# For Pi Zero W (32-bit):
curl -L --output cloudflared.deb https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-armhf.deb
# For Pi 4/5 (64-bit):
# curl -L --output cloudflared.deb https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-arm64.deb
sudo dpkg -i cloudflared.deb

# Login and create tunnel
cloudflared tunnel login
cloudflared tunnel create task-relay

# Run tunnel (note the URL it shows)
cloudflared tunnel run task-relay
```

Note: The rest of this guide assumes Tailscale Funnel.

### 5.4 Deploy Cloudflare Worker

On your development machine (not the Pi):

```bash
cd ~/google-home-task-relay/cloudflare

# Install wrangler if not installed
npm install -g wrangler

# Login to Cloudflare
wrangler login

# Set secrets
wrangler secret put PI_TUNNEL_URL
# Enter your tunnel URL (e.g., https://task-relay.tail1234.ts.net)

wrangler secret put PI_TOKEN
# Enter the same token from your .env file

# Deploy
wrangler deploy
```

Note your worker URL (shown after deploy, e.g., `https://task-relay.your-subdomain.workers.dev`).

### 5.5 Create Cloud-to-Cloud Integration

**Important:** The Actions Console is deprecated. Use the new [Google Home Developer Console](https://console.home.google.com/).

1. Go to [Google Home Developer Console](https://console.home.google.com/) - sign in with **Account A**
2. Click **Create a project** (or select existing)
3. Enter project name: `Task Relay`
4. Click **Create project**

5. On the Project Home, click **+ Add integration**
6. Select **Cloud-to-cloud**
7. Click **Next: Develop**

8. Fill in Setup:
   - **Integration name:** `Task Relay`
   - **Device types:** Select `Switch` (the server uses REMOTECONTROL internally)
   - **App icon:** Upload a 144x144 PNG (any icon)

9. Fill in Cloud fulfillment:
   - **Cloud fulfillment URL:** `https://task-relay.your-subdomain.workers.dev/smarthome`

10. Fill in Account linking:
    - **Client ID:** `task-relay`
    - **Client secret:** `task-relay-secret`
    - **Authorization URL:** `https://task-relay.your-subdomain.workers.dev/auth`
    - **Token URL:** `https://task-relay.your-subdomain.workers.dev/token`
    - Leave scopes empty

11. Click **Save**
12. Click **Next: Test** to enable test mode

### 5.6 Start the Server

**Important:** The server must be running before you can link the integration.

```bash
# On the Pi - test manually first
cd ~/google-home-task-relay/pi
source venv/bin/activate
source ~/.config/task-relay/.env
python3 server.py
```

Verify it's running: `curl http://localhost:5000/health`

### 5.7 Link Integration with Account C

First, add Account C as a test user in the Developer Console:
1. In [Google Home Developer Console](https://console.home.google.com/), go to your project
2. Find **Test users** or **Testers** section
3. Add Account C's email
4. Save

Then link in Google Home app:
1. On your phone, open Google Home app signed in as **Account C**
2. Tap **Devices** → **+ Add** → **Set up device**
3. Select **Works with Google**
4. Search for `[test] Task Relay` (test projects have [test] prefix)
5. Tap to link - it will redirect and return
6. Say **"Hey Google, sync my devices"**

The Task Relay devices now appear in Account B's household (shared via Account C's membership).

---

## Phase 6: Install as Permanent Service

After verifying the server works (Phase 5.6), install it as a systemd service so it starts automatically on boot.

### 6.1 Install Service

```bash
sudo cp ~/google-home-task-relay/pi/task-relay.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable task-relay
sudo systemctl start task-relay
```

### 6.2 Check Service Status

```bash
sudo systemctl status task-relay
```

If the service failed to start, check the logs:
```bash
sudo journalctl -u task-relay -n 50
```

### 6.3 Verify Health

```bash
curl http://localhost:5000/health
```

Expected response:
```json
{
  "status": "ok",
  "version": "3.2.0",
  "architecture": "tts-only",
  "active_routine": null,
  "cached_lists": 0,
  "output_mode": "tts_cast"
}
```

---

## Phase 7: Testing

### 7.1 Test TTS Cast

```bash
curl -X POST "http://localhost:5000/test-tts?token=YOUR_PI_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"message": "Testing TTS cast"}'
```

You should hear the message on your speaker group.

### 7.2 Test Tasks API

```bash
curl "http://localhost:5000/debug/lists?token=YOUR_PI_TOKEN"
```

If empty, refresh first:
```bash
# This requires the voice command Automation to be set up, or call directly:
curl -X POST "http://localhost:5000/smarthome" \
  -H "Content-Type: application/json" \
  -d '{"requestId":"test","inputs":[{"intent":"action.devices.EXECUTE","payload":{"commands":[{"devices":[{"id":"task-commands"}],"execution":[{"command":"action.devices.commands.SetModes","params":{"updateModeSettings":{"command":"refresh"}}}]}]}}]}'
```

### 7.3 Set Up Voice Command Automations

In Google Home app (as **Account B**), create Automations for each command.

**Important:** Action order matters! Always add **Set input** FIRST, then **Turn on** SECOND. If reversed, the wrong command will execute.

**"task refresh" Automation:**
1. Automations → **+** → **Add**
2. Starter: `task refresh`
3. Add action: **Adjust home devices**
4. Select **Task Commands** → **Set input** to **refresh**
5. Add another action: **Adjust home devices**
6. Select **Task Commands** → Turn **On**
7. Save

**"start [routine name]" Automation** (create one per routine):
1. Automations → **+** → **Add**
2. Starter: `start morning routine`
3. Add action: **Adjust home devices**
4. Select **Task Lists** → **Set input** to **morning-routine**
5. Add another action: **Adjust home devices**
6. Select **Task Lists** → Turn **On**
7. Save

Repeat for: task skip, task repeat, task stop (same pattern as refresh but with different input).

### 7.4 Test Voice Commands

```
"Hey Google, task refresh"
→ "Refreshed X Task Lists"

"Hey Google, sync my devices"
→ (Google syncs devices)

"Ok Google, start morning routine"
→ "Morning Routine. First task is [your first task]"

"Hey Google, turn on Task Commands"
→ "Next task is [your second task]"
```

---

## Verification Checklist

- [ ] Pi boots and server starts
- [ ] TTS synthesis works (`/test-tts` endpoint)
- [ ] Chromecast receives audio
- [ ] Tasks API returns lists (`/debug/lists` endpoint)
- [ ] Voice command triggers task announcement
- [ ] Account B's other devices unaffected

---

## Rollback Plan

If Account C gets corrupted or HomeGraph issues occur:

1. Unlink Task Relay from Account C's Google Home
2. Remove Account C from Account B's household
3. Create new Account D
4. Add Account D to Account B's household
5. Re-link Task Relay integration with Account D

**No changes needed on Pi** - all Account C state is in Google's cloud. Your protected Account B and its devices are unaffected.

---

## Configuration Reference

### Environment Variables

| Variable | Description | Required |
|----------|-------------|----------|
| `PI_TOKEN` | Auth token for API requests | Yes |
| `GOOGLE_APPLICATION_CREDENTIALS` | Path to TTS service account key | Yes |
| `CHROMECAST_DEVICE` | Speaker group name | Yes |
| `CHROMECAST_IP` | Direct IP (avoids mDNS issues) | No |
| `LOCAL_HOME_PI_HOST` | Pi's IP for Chromecast audio fetch | Yes |
| `LOCAL_HOME_PI_PORT` | Server port (default: 5000) | No |
| `TASKS_CREDENTIALS` | Path to Tasks OAuth credentials | Yes |
| `TTS_VOICE_NAME` | Google Cloud TTS voice | No |
| `TTS_LANGUAGE_CODE` | TTS language | No |

### File Locations

| Path | Description |
|------|-------------|
| `~/.config/task-relay/` | Credentials directory |
| `~/.config/task-relay/tts-key.json` | TTS service account key |
| `~/.config/task-relay/tasks_credentials.json` | Tasks OAuth credentials |
| `~/.config/task-relay/client_secret.json` | OAuth client secret |
| `~/.config/task-relay/lists_cache.json` | Cached task lists |
| `~/.config/task-relay/tasks_cache.json` | Cached tasks |

---

## Voice Commands Quick Reference

See [VOICE_COMMANDS.md](VOICE_COMMANDS.md) for the full command reference.

Basic commands (require Automations):
- `"Hey Google, turn on Task Commands"` - Next task / mark done
- `"Hey Google, task skip"` - Skip current task
- `"Hey Google, task repeat"` - Repeat current task
- `"Hey Google, task stop"` - Stop routine
- `"Hey Google, task refresh"` - Refresh task lists
- `"Ok Google, start [routine name]"` - Start a routine

---

## Troubleshooting

See [TROUBLESHOOTING.md](TROUBLESHOOTING.md) for common issues.

**TTS Cast not working:**
- Check `GOOGLE_APPLICATION_CREDENTIALS` path is correct
- Verify Cloud Text-to-Speech API is enabled
- Check Chromecast device name matches exactly (case-sensitive)
- Try using `CHROMECAST_IP` for direct connection

**Tasks not loading:**
- Check `TASKS_CREDENTIALS` path
- Re-run `python3 setup_auth.py --tasks-only`
- Verify Account A is added as test user in OAuth consent screen

**Voice commands not working:**
- Verify Account C is in Account B's household
- Check tunnel is running: `tailscale funnel status`
- Check Cloudflare Worker secrets are set correctly
- Say "Hey Google, sync my devices"
- Check Automations are set up correctly in Google Home app
