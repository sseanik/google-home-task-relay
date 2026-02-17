# Google Home Task Relay

**Transform your Google Home speakers into a voice-guided task coach.**

Say "start morning routine" and your speakers walk you through each task, one at a time, with high-quality natural voice. Complete a task, hear the next. It's that simple.

```
You:     "Ok Google, start morning routine"
Speaker: "Morning Routine. First task is Make the Bed"

         [You make the bed]

You:     "Hey Google, turn on Task Commands"
Speaker: "Next task is Brush Teeth"

         [You brush your teeth]

You:     "Hey Google, turn on Task Commands"
Speaker: "Morning Routine completed!"
```

Works with **Google Tasks** or **Todoist** for task management. Uses **Google Assistant** (not Gemini) for voice control.

---

## What It Does

Google Home Task Relay turns your task lists into voice-guided routines. Create a list in Google Tasks (or Todoist), then activate it by voice. Your speakers announce each step using high-quality Google Cloud TTS - no robotic "incoming broadcast from..." prefix.

**Use cases:**
- Morning/evening routines with step-by-step guidance
- Workout sequences announced hands-free
- Cooking checklists read aloud while your hands are busy
- Any recurring checklist you want voice-guided

**Key features:**
- High-quality Google Cloud TTS (Chirp 3 HD voices)
- Sub-second response times (cached TTS + RAM-first state)
- Skip, repeat, or stop routines by voice
- Tasks auto-complete in Google Tasks/Todoist as you progress
- Three-account isolation protects your Google Home from integration issues
- Day-of-week filtering (weekday/weekend labels on Todoist tasks)
- Push notifications via ntfy.sh (optional)

---

## How It Works

```
"Ok Google, start morning routine"
         |
         v
+-------------------+
|   Google Cloud    |  Voice recognition
+--------+----------+
         |
         v
+-------------------------------------+
|       GOOGLE HOME AUTOMATION         |
|  "start morning routine"             |
|  -> Set input + Turn on Task Lists   |
+--------+----------------------------+
         |
         v
+-------------------------------------+
|          RASPBERRY PI                |
|  Look up routine -> Get tasks        |
|  -> Synthesize TTS -> Cast to        |
|     Chromecast speaker group         |
+--------+----------------------------+
         |
         v
+-------------------------+
|   Chromecast Speakers   |  Speaker group
|  (Kitchen, Bedroom...)  |  plays announcement
+-------------------------+
```

The Pi is the brain - it tracks your position in the routine, synthesizes speech, and casts audio directly to your Chromecast speakers over LAN. Voice commands flow through Google's cloud to the Pi via a Cloudflare Worker proxy.

---

## Prerequisites

- **Raspberry Pi** with WiFi (Zero W, 3, 4, or 5)
- **Google Home/Nest speakers** (Chromecast-enabled)
- **Google Cloud account** with Text-to-Speech API enabled
- **Tailscale** for secure tunnel (free tier works)
- **Cloudflare Workers** account (free tier works)
- **Google Tasks** app or **Todoist** account

---

## Quick Start

### 1. Set up your Pi

```bash
# SSH into your Pi
ssh <your-username>@<pi-hostname>.local

# Install prerequisites
sudo apt update && sudo apt install -y python3-venv python3-pip git

# Clone the repository
git clone https://github.com/sseanik/google-home-task-relay.git ~/google-home-task-relay
cd ~/google-home-task-relay/pi

# Run the installer (handles venv, dependencies, systemd service)
./install.sh
```

The installer will:
- Create a Python virtual environment
- Install all dependencies
- Auto-generate a secure `PI_TOKEN`
- Auto-detect your Pi's IP address
- Prompt for your Chromecast speaker group name
- Generate `.env` configuration
- Install and enable the systemd service

### 2. Set up Google Cloud credentials

```bash
# Copy your credentials to the Pi
scp tts-key.json <your-username>@<pi-hostname>.local:~/.config/task-relay/
scp client_secret.json <your-username>@<pi-hostname>.local:~/.config/task-relay/

# On the Pi, authenticate with Google Tasks
cd ~/google-home-task-relay/pi
source venv/bin/activate
python3 setup_auth.py --tasks-only
```

See [docs/SETUP.md](docs/SETUP.md) for detailed Google Cloud setup instructions.

### 3. Connect to Google Home

1. Set up [Tailscale Funnel](https://tailscale.com/kb/1223/funnel) to expose port 5000
2. Deploy the Cloudflare Worker (`cd cloudflare && ./deploy.sh`)
3. Create a Cloud-to-cloud integration in [Google Home Developer Console](https://console.home.google.com/)
4. Link the integration in Google Home app
5. Say **"Hey Google, sync my devices"**

### 4. Create your first routine

```
1. Create a task list in Google Tasks app (e.g., "Morning Routine")
2. Add tasks as list items

3. "Hey Google, task refresh"
   -> "Refreshed 5 Task Lists"

4. "Hey Google, sync my devices"

5. Create an Automation in Google Home app:
   Starter: "start morning routine"
   Actions: Set Task Lists input → morning-routine
            Turn on Task Lists

6. "Ok Google, start morning routine"
   -> "Morning Routine. First task is Make the Bed"
```

---

## Voice Commands

### Routine Control

| Say | Action |
|-----|--------|
| "Ok Google, start [routine]" | Begin a routine (requires Automation) |
| "Hey Google, turn on Task Commands" | Complete current task, announce next |
| "Hey Google, task skip" | Skip current task (moves to end) |
| "Hey Google, task repeat" | Hear current task again |
| "Hey Google, task stop" | Stop the active routine |

### Maintenance

| Say | Action |
|-----|--------|
| "Hey Google, task refresh" | Refresh task lists and TTS cache |
| "Hey Google, sync my devices" | Update Google Home with list changes |

All commands except "turn on Task Commands" require one-time Automation setup in the Google Home app. See [docs/VOICE_COMMANDS.md](docs/VOICE_COMMANDS.md) for details.

---

## Adding New Routines

1. **Create a list** in Google Tasks (or Todoist) with your task steps
2. **Refresh:** "Hey Google, task refresh"
3. **Sync:** "Hey Google, sync my devices"
4. **Create Automation** in Google Home app:
   - Starter: "start [your routine name]"
   - Actions: Set Task Lists input to `your-routine-name`, Turn on Task Lists
5. **Test:** "Ok Google, start [your routine name]"

---

## Project Structure

```
google-home-task-relay/
├── pi/                     # Raspberry Pi server
│   ├── server.py           # Flask server + Smart Home handlers
│   ├── tts_cast.py         # Google Cloud TTS + Chromecast casting
│   ├── state.py            # Routine state management
│   ├── tasks_api.py        # Google Tasks / Todoist API + caching
│   ├── todoist_api.py       # Todoist API client
│   ├── worker.py           # Background job queue
│   ├── debounce.py         # Idempotency guard
│   ├── notify.py           # Push notifications (ntfy.sh)
│   ├── setup_auth.py       # OAuth setup wizard
│   ├── install.sh          # Installation script
│   └── .env.example        # Environment template
│
├── cloudflare/             # Cloud fulfillment proxy
│   ├── worker.js           # Cloudflare Worker
│   ├── wrangler.toml       # Worker config
│   └── deploy.sh           # Deployment helper
│
├── local-home-app/         # Local Home SDK (optional, faster LAN path)
│
└── docs/
    ├── SETUP.md            # Complete setup guide
    ├── ARCHITECTURE.md     # Technical deep-dive
    ├── VOICE_COMMANDS.md   # All voice commands
    ├── SIMPLE_GUIDE.md     # Plain English overview
    └── TROUBLESHOOTING.md  # Common issues
```

---

## Configuration

All configuration lives in `~/.config/task-relay/.env`. The installer generates this for you.

### Key Environment Variables

| Variable | Description | Required |
|----------|-------------|----------|
| `PI_TOKEN` | Auth token for API requests | Yes |
| `GOOGLE_APPLICATION_CREDENTIALS` | Path to TTS service account key | Yes |
| `CHROMECAST_DEVICE` | Speaker group name | Yes |
| `LOCAL_HOME_PI_HOST` | Pi's LAN IP address | Yes |
| `TASKS_CREDENTIALS` | Path to Google Tasks OAuth credentials | Yes* |
| `TASK_PROVIDER` | `google` or `todoist` (default: `google`) | No |
| `TODOIST_API_TOKEN` | Todoist API token | Yes* |
| `TTS_VOICE_NAME` | Google Cloud TTS voice | No |

*Required based on chosen task provider.

See [pi/.env.example](pi/.env.example) for all options.

---

## API Endpoints

| Endpoint | Method | Auth | Description |
|----------|--------|------|-------------|
| `/smarthome` | POST | - | Smart Home fulfillment |
| `/health` | GET | - | Health check + metrics |
| `/test-tts` | POST | Token | Test TTS cast |
| `/debug/lists` | GET | Token | List IDs + mode slugs |
| `/debug/state` | GET | Token | Current routine state |
| `/debug/queue` | GET | Token | Background worker status |

---

## Documentation

- [SETUP.md](docs/SETUP.md) - Complete setup guide (Google Cloud, Pi, Cloudflare)
- [SIMPLE_GUIDE.md](docs/SIMPLE_GUIDE.md) - Plain English overview
- [VOICE_COMMANDS.md](docs/VOICE_COMMANDS.md) - All voice commands reference
- [ARCHITECTURE.md](docs/ARCHITECTURE.md) - Technical deep-dive
- [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) - Common issues and solutions

---

## Contributing

Contributions are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines.

---

## License

[MIT](LICENSE)
