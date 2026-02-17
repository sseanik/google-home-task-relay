# Task Relay v3.2.0 Architecture

**Two-Device TTS-Only Architecture** - 2 devices with Modes traits, TTS cast output only.

## Design Goals

1. **Account Safety** - Three-account isolation model protects your Google Home
2. **TTS Cast Only** - Google Cloud TTS direct to Chromecast, no Assistant SDK
3. **Two-Device Modes** - Task Commands (control) + Task Lists (routine selection)
4. **Cache-Only SYNC** - No API calls during SYNC, uses cached data
5. **Maximum Speed** - TTS cast before API calls, cache everything
6. **Instant Startup** - Disk-persisted cache survives reboot
7. **No Double-Speaking** - Idempotency + debounce prevent duplicate announcements
8. **Clean Completion** - End-of-routine reset with "completed" message
9. **No Auto-Resume** - Pi reboot clears active routine

## System Architecture

```
"Ok Google, start morning routine"
         |
         v
+---------------------+
|    Google Cloud     |  Voice recognition
|    (Assistant)      |
+---------+-----------+
          |
          v
+-----------------------------------------------------------+
|              GOOGLE HOME AUTOMATION                        |
|   "start morning routine" -> SetModes {routine: morning}  |
|                           -> OnOff {Task Lists: true}     |
+----------------------------+------------------------------+
                             |
                             v
+-----------------------------------------------------------+
|                    RASPBERRY PI                            |
|                                                            |
|  +----------------+  +----------------+  +----------------+|
|  | Flask Server   |  | State Manager  |  | Debounce Guard ||
|  | /smarthome     |--| (RAM + disk)   |--| (idempotency)  ||
|  +----------------+  +----------------+  +----------------+|
|         |                                                  |
|         v                                                  |
|  +-----------------------------------------------------+  |
|  | Cached Lists (disk-persisted)                       |  |
|  | slug "morning-routine" -> list_id "ABC123..."       |  |
|  +-----------------------------------------------------+  |
|         |                                                  |
|         v                                                  |
|  +-----------------------------------------------------+  |
|  | TTS Cast (Google Cloud TTS -> Chromecast)           |  |
|  | cast_message(segments) - zero API calls when cached |  |
|  +-----------------------------------------------------+  |
|         |                                                  |
|         v                                                  |
|  +---------------------+  +---------------------------+   |
|  | Google Tasks API    |  | Background Worker         |   |
|  | (disk-cached)       |  | (async API calls)         |   |
|  +---------------------+  +---------------------------+   |
+-----------------------------------------------------------+
                       |
                       v
         +-------------------------+
         |   Broadcast Speakers    |  Speaker group
         |  (Kitchen + Bedroom)    |  for announcements
         +-------------------------+
```

## Key Design Decisions

### 1. TTS-Only Mode (Account Safety)

**What:** Google Assistant SDK is completely disabled. Only Google Cloud TTS is used.

**Why:** The three-account isolation model requires that Task Relay cannot interact with your Google Home account. TTS uses only a service account with text-to-speech permissions.

**Implementation:**
```python
# assistant.py import is DISABLED
# from assistant import create_assistant, GoogleAssistant

def _do_broadcast_routed(message, tts_segments):
    """TTS cast only. No fallback to Assistant broadcast."""
    try:
        caster = get_tts_caster()
        result = caster.cast_message(message, segments=tts_segments)
        return {"success": result.get("success"), ...}
    except Exception as e:
        return {"success": False, "error": str(e)}  # Fail silently
```

### 2. Two-Device Modes Architecture

**What:** Just 2 devices instead of N+6 individual switches. Uses Modes trait for selection.

**Devices:**
```python
# Device 1: Task Commands (modes for control actions)
{
    "id": "task-commands",
    "traits": ["OnOff", "Modes"],
    "modes": ["next", "skip", "repeat", "stop", "refresh"]
}

# Device 2: Task Lists (modes for routine selection)
{
    "id": "task-lists",
    "traits": ["OnOff", "Modes"],
    "modes": ["morning-routine", "evening-routine", ...]  # From cached lists
}
```

**Behavior:**
- SetModes: Set the current mode (e.g., set command to "skip")
- OnOff ON: Execute the current mode (e.g., execute skip command)
- OnOff OFF: Stop the routine

**Why:** Cleaner Google Home UI. Only 2 devices appear instead of many.

### 3. Cache-Only SYNC

**What:** SYNC handler returns cached lists only. No API calls during SYNC.

**Implementation:**
```python
def _handle_sync():
    # Get lists from cache (no API call)
    cached_lists = get_cached_lists()
    # Build devices from cache
    devices = build_devices(cached_lists)
    return sync_response(devices)
```

**Why:** SYNC must be fast. API calls happen in refresh command.

### 4. Performance-Optimized Critical Path

**What:** Voice response happens BEFORE slow API calls.

**Done command flow:**
```python
def _handle_next():
    # SYNCHRONOUS (user waits for these):
    completed = state.current_task    # 1. Read from RAM
    state.done()                      # 2. Advance state
    message = build_message()         # 3. Build response
    broadcast(message, segments)      # 4. TTS CAST TO USER

    # BACKGROUND (user doesn't wait):
    complete_task_background(...)     # 5. Mark in Google Tasks
```

**Why:** Google Tasks API can take 500ms+. User shouldn't wait.

### 5. No Auto-Resume on Reboot

**What:** Pi reboot clears active routine. User must explicitly activate.

**Why:** Stale routines resuming after reboot causes confusion.

### 6. End-of-Routine Reset

**What:** When last task completes, routine is cleared.

**Message:** "{Routine name} completed!" (clean ending)

### 7. Smart Refresh with Change Detection

**What:** The "refresh" command detects changes to lists and tasks and selectively regenerates TTS audio only for what changed.

**Flow:**
```
refresh command
  -> snapshot old lists + tasks from cache
  -> fetch fresh lists from API
  -> diff: detect added/removed/renamed lists
  -> fetch fresh tasks per list from API
  -> diff: detect new/renamed tasks per list
  -> invalidate old TTS cache entries for renamed items
  -> synthesize new TTS entries for changed items
  -> update active routine state if needed
  -> invalidate SYNC cache
  -> TTS cast result
```

**Daily scheduler:** Runs at midnight (when Google Tasks recurring completions reset).

## TTS Cast Architecture

**What:** Google Cloud TTS synthesizes audio, cast directly to Chromecast speaker group.

**Flow:**
```
message -> TTSCache lookup (SHA-256 hash)
  -> HIT:  return cached URL              (~1ms)
  -> MISS: Google Cloud TTS API -> cache  (~500ms, first time only)
-> ChromecastManager.cast_url(URL)
-> Chromecast fetches /tts/<hash>.mp3 from Pi
-> Speaker plays audio directly (no prefix)
```

**Segment-based caching:** Messages like "Next task is Brush Teeth" are built from pre-cached segments ("Next task is" + "Brush Teeth") concatenated as MP3 files. This means only task titles need synthesis - structural phrases are cached once at startup.

**Voice fallback:** Uses Chirp 3 HD (highest quality) by default. Tracks character usage and automatically falls back to Neural2 when free tier limit is approached. Usage resets monthly.

## Component Details

### Flask Server (`server.py`)

**Main Endpoints:**
| Endpoint | Description |
|----------|-------------|
| `POST /smarthome` | Smart Home fulfillment (SYNC, EXECUTE, QUERY, DISCONNECT) |
| `GET /health` | Health check, metrics |
| `POST /test-tts` | Test TTS cast functionality |
| `GET /debug/lists` | List IDs + mode slugs |
| `GET /debug/state` | Current routine state |
| `GET /debug/sync_payload` | Full SYNC response |

**Handler Mapping:**
| Device ID | Command | Handler |
|-----------|---------|---------|
| `task-commands` | SetModes | Set `_command_mode` |
| `task-commands` | OnOff(on) | `_execute_command(_command_mode)` |
| `task-commands` | OnOff(off) | `_handle_stop()` |
| `task-lists` | SetModes | Set `_list_mode` (slug) |
| `task-lists` | OnOff(on) | `_execute_list_activation(_list_mode)` |
| `task-lists` | OnOff(off) | `_handle_stop()` |

### State Manager (`state.py`)

**RoutineState dataclass:**
```python
@dataclass
class RoutineState:
    list_id: str          # Google Tasks list ID
    list_name: str        # "Morning Routine"
    current_index: int    # Current position
    tasks: list[dict]     # [{id, title, status}, ...]
    started_at: str       # ISO timestamp
```

**Key Methods:**
| Method | Returns | Description |
|--------|---------|-------------|
| `activate()` | RoutineState | Start new routine |
| `done()` | (completed, next, is_complete) | Advance to next task |
| `skip()` | (skipped, new_current) | Move current to end |
| `repeat()` | current_task | Get current task |
| `clear()` | None | Stop routine |

**Storage:** RAM-first with async pickle to ramdisk + disk backup

### TTS Caster (`tts_cast.py`)

**Key Classes:**
- `TTSCache` - Filesystem cache with LRU eviction
- `ChromecastManager` - Persistent connection with lazy reconnect
- `TTSCaster` - Orchestrator (synthesize + cast)

**Caching Strategy:**
```python
def cast_message(message, segments=None):
    if segments:
        url = self.synthesize_segments(segments)  # Composite from cached parts
    else:
        url = self.synthesize(message)  # Single synthesis
    return self.chromecast.cast_url(url)
```

### Tasks API Client (`tasks_api.py`)

**Key Functions:**
```python
def get_cached_lists():
    """Return cached lists (no API call)"""

def refresh_lists_cache():
    """Fetch lists from API and update cache"""

def get_tasks_cached(list_id):
    """Return cached tasks, trigger background refresh"""
```

**Caching Strategy:**
```python
def get_tasks_cached(list_id):
    # HOT PATH: Cache exists
    if cached and cached["tasks"]:
        submit_cache_refresh(...)  # Background refresh
        return cached["tasks"]     # Instant return

    # COLD PATH: No cache
    tasks = self.get_tasks(list_id)  # Sync fetch
    self.update_cache(list_id, tasks)
    return tasks
```

### Background Worker (`worker.py`)

Single thread processes all async jobs via priority queue:

```python
# Priority (lower = higher)
STATE_SAVE = 3      # High - state persistence
TASK_COMPLETE = 3   # High - user just completed a task
CACHE_SAVE = 6      # Medium-low - persist cache
CACHE_REFRESH = 7   # Low - keep cache fresh
LISTS_REFRESH = 8   # Lowest - daily maintenance
```

### Debounce Guard (`debounce.py`)

Prevents duplicate actions from repeated activations:

```python
class DebounceGuard:
    def should_execute(self, action_key: str, debounce_seconds: float = 2.0) -> bool:
        """Returns True if action should execute, False if debounced"""
```

## Smart Home Devices

**Type:** `action.devices.types.SWITCH`
**Traits:** `OnOff` + `Modes`

Only 2 devices total for a clean Google Home UI.

**Device 1: Task Commands**
```python
{
    "id": "task-commands",
    "type": "SWITCH",
    "traits": ["OnOff", "Modes"],
    "modes": {
        "command": ["next", "skip", "repeat", "stop", "refresh"]
    }
}
# Default mode: "next"
# Turn ON: executes the current mode
# Turn OFF: stops the routine
```

**Device 2: Task Lists**
```python
{
    "id": "task-lists",
    "type": "SWITCH",
    "traits": ["OnOff", "Modes"],
    "modes": {
        "routine": ["morning-routine", "evening-routine", ...]  # From cache
    }
}
# Set mode: selects which routine
# Turn ON: activates the selected routine
# Turn OFF: stops the routine
```

**State semantics:**
- Both devices report `on: false` + `currentModeSettings`
- All devices: `online` = Pi is reachable

## Caching Layers

| Cache | Storage | Survives | Refresh |
|-------|---------|----------|---------|
| Tasks | RAM | - | Every request |
| Tasks | Ramdisk | Restart | Write-through |
| Tasks | Disk | Reboot | Write-through |
| Lists | RAM | - | Manual refresh or daily midnight |
| Lists | Disk | Reboot | Write-through |
| State | RAM | - | Every change |
| State | Ramdisk | Restart | Write-through |
| State | Disk | Reboot | Write-through |
| TTS Segments | Ramdisk | Restart | On synthesis (LRU, max 200) |
| TTS Composites | Built on demand | - | From segments |
| TTS Char Usage | Disk | Reboot | Monthly auto-reset |
| SYNC Payload | RAM | - | Invalidated on refresh |

## Security

- **Token validation**: All debug endpoints require `?token=` or `X-Auth-Token` header
- **Health endpoint**: Public (no auth) for monitoring
- **TTS endpoint**: Public (LAN access) for Chromecast audio fetch

## File Structure

```
google-home-task-relay/
├── pi/
│   ├── server.py              # Flask server, all handlers
│   ├── state.py               # Routine state + persistence
│   ├── tasks_api.py           # Google Tasks API + cache
│   ├── tts_cast.py            # TTS cast mode (Cloud TTS + Chromecast)
│   ├── debounce.py            # Idempotency + debounce
│   ├── worker.py              # Background worker queue
│   ├── assistant.py           # Google Assistant SDK (DISABLED)
│   │
│   ├── setup_auth.py          # OAuth setup (one-time)
│   ├── task-relay.service     # Systemd service
│   ├── .env.example           # Environment template
│   └── requirements.txt       # Python dependencies
│
├── cloudflare/
│   ├── worker.js              # Cloud fulfillment proxy
│   └── wrangler.toml          # Cloudflare config
│
├── local-home-app/            # Local Home SDK (optional)
│
└── docs/
    ├── ARCHITECTURE.md        # This file
    ├── SETUP.md               # Complete setup guide
    ├── VOICE_COMMANDS.md      # Command reference
    ├── SIMPLE_GUIDE.md        # Plain English overview
    └── TROUBLESHOOTING.md     # Common issues
```

## Environment Variables

All configuration lives in `~/.config/task-relay/.env`.
See `pi/.env.example` for the full template.

```bash
# Authentication
PI_TOKEN="secret-token"

# TTS Cast (required)
GOOGLE_APPLICATION_CREDENTIALS="~/.config/task-relay/tts-key.json"
CHROMECAST_DEVICE="Broadcast Speakers"
LOCAL_HOME_PI_HOST="192.168.1.100"       # Pi's LAN IP

# Tasks API
TASKS_CREDENTIALS="~/.config/task-relay/tasks_credentials.json"

# TTS Voice
TTS_VOICE_NAME="en-AU-Chirp3-HD-Leda"
TTS_LANGUAGE_CODE="en-AU"
TTS_SPEAKING_RATE=1.0
TTS_VOICE_FALLBACK="en-AU-Neural2-A"    # Fallback when free tier exhausted
```

## Performance Targets

| Operation | Target | Notes |
|-----------|--------|-------|
| SYNC response | <10ms | Cache-only, no API calls |
| Activation (hot) | <100ms | Cache hit |
| Activation (cold) | <1000ms | API fetch required |
| next/skip/repeat | <50ms | RAM read + TTS cast (cached) |
| Stop | <50ms | Clear state + TTS cast |

## Version History

- **v3.2.0**: TTS-only mode (three-account isolation), removed Assistant SDK
- **v3.1.0**: Two-Device Modes architecture (3 devices with broadcast toggle)
- **v3.0.0**: List-ID-as-Toggle, cache-only SYNC
- **v2.x**: Native Google voice, Smart Home integration
