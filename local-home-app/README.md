# Task Relay Local Home SDK App

This TypeScript app runs ON Google Home devices and handles EXECUTE intents locally, forwarding commands directly to the Raspberry Pi over LAN for minimum latency.

## Why Local Home SDK?

| Path | Latency |
|------|---------|
| Local Home SDK → Pi (LAN) | ~10-20ms |
| Cloud → Cloudflare Worker → Pi | ~100-300ms |
| Cloud → cloudflared tunnel → Pi | ~150-400ms |

## How It Works

1. You say "Ok Google, morning routine"
2. Google Cloud recognizes the command (unavoidable ~50ms)
3. EXECUTE intent is sent to Google Home device
4. **Local Home SDK app intercepts the intent** (this code)
5. App forwards command to Pi via HTTP POST over LAN (~10-20ms)
6. Pi sends broadcast command back to Google Assistant
7. Target speakers speak with native Google voice

## Setup

### Prerequisites

1. Google Home device (Nest Hub, Nest Mini, etc.)
2. Raspberry Pi on same LAN
3. Google Cloud project with:
   - Smart Home Action configured
   - Local Home SDK enabled
   - Cast Preview Program enrollment

### Configuration

Configuration is done via environment variables in the `pi/.env` file. The values are injected at build time by webpack.

**Required in `../pi/.env`:**

```bash
# Your Pi's IP address (required for Local Home SDK build)
LOCAL_HOME_PI_HOST=192.168.1.100

# Authentication token (must match PI_TOKEN)
PI_TOKEN=your-secret-token-here

# Optional: Override port (defaults to 5000)
# LOCAL_HOME_PI_PORT=5000
```

**Note:** The Local Home SDK runs on Google Home devices, not on the Pi. The token is embedded in the build at compile time - this is unavoidable since the SDK runs in Google's environment without access to the Pi's filesystem.

### Build

```bash
npm install
npm run build
```

The build will fail if `LOCAL_HOME_PI_HOST` or `PI_TOKEN` are not set in `../pi/.env`.

### Deploy

1. Go to Actions Console > Your Project > Develop > Actions
2. Add Local Home SDK fulfillment
3. Upload `dist/bundle.js`
4. Configure mDNS device discovery:
   - Service type: `_task-relay._tcp`
   - Port: 5000

### mDNS Advertisement (Pi Side)

The Pi should advertise itself via mDNS. Add to the Pi:

```bash
# Install avahi
sudo apt-get install avahi-daemon avahi-utils

# Create service file
sudo tee /etc/avahi/services/task-relay.service << 'EOF'
<?xml version="1.0" standalone='no'?>
<!DOCTYPE service-group SYSTEM "avahi-service.dtd">
<service-group>
  <name>Task Relay</name>
  <service>
    <type>_task-relay._tcp</type>
    <port>5000</port>
    <txt-record>version=3.0.0</txt-record>
    <txt-record>device_id=task-relay-pi</txt-record>
  </service>
</service-group>
EOF

# Restart avahi
sudo systemctl restart avahi-daemon
```

## Commands

The app forwards Google Smart Home commands to the Pi's `/smarthome` endpoint.

**Two-Device Modes Architecture (v3.2.0):**

| Device ID | Command | Description |
|-----------|---------|-------------|
| `task-commands` | SetModes | Set command mode (next, skip, repeat, stop, refresh) |
| `task-commands` | OnOff (on) | Execute current command mode |
| `task-lists` | SetModes | Set routine mode (slug of list name) |
| `task-lists` | OnOff (on) | Activate selected routine |

## Development

```bash
# Watch mode for development
npm run watch

# Lint
npm run lint
```

## Debugging

The app logs to the Google Home device console. To view logs:

1. Open Chrome DevTools
2. Go to chrome://inspect
3. Find your Google Home device
4. Click "inspect"
