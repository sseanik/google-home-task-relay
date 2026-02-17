#!/usr/bin/env python3
"""
Google Home Task Relay v3.2.0 Server

Architecture:
- TTS-Only Mode (Three-Account Isolation Model)
- Two devices: Task Commands + Task Lists
- SYNC is cache-only (no API calls)
- All Google Tasks API calls are background jobs
- Cloud fulfillment via Cloudflare Worker proxy
- Local Home SDK for LAN-first latency

Target: <30ms Pi overhead (TTS cast when cached)
"""

import logging
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Optional

from flask import Flask, request, jsonify, g, send_file

# Local modules
from state import get_state_manager, StateManager
from tasks_api import get_tasks_client, TasksAPIClient
from debounce import get_guard, generate_event_id
from tts_cast import get_tts_caster
from notify import get_notification_manager, NTFY_TOPIC
from utils import slugify

# Google Assistant import disabled for TTS-only mode (three-account isolation)
# from assistant import create_assistant, GoogleAssistant

# =============================================================================
# CONFIGURATION
# =============================================================================

BASE_DIR = Path.home() / "google-home-task-relay"
CONFIG_DIR = Path.home() / ".config" / "task-relay"
LOG_FILE = BASE_DIR / "logs" / "server.log"

# Fallback paths for development
if not BASE_DIR.exists():
    BASE_DIR = Path(__file__).parent
    LOG_FILE = BASE_DIR / "logs" / "server.log"

# Auth - REQUIRED: Must be set in .env file
SECRET_TOKEN = os.environ.get("PI_TOKEN")
if not SECRET_TOKEN:
    raise RuntimeError(
        "PI_TOKEN environment variable is required. "
        "Set it in your .env file: PI_TOKEN=your-secret-token-here"
    )

# NOTE: BROADCAST_ROOM removed - Google Assistant broadcast disabled for account safety

# Network
BIND_HOST = os.environ.get("BIND_HOST", "0.0.0.0")

# Ensure directories exist
LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
CONFIG_DIR.mkdir(parents=True, exist_ok=True)

# =============================================================================
# LOGGING
# =============================================================================

# Configure logger directly to avoid duplicate entries
logger = logging.getLogger("task-relay")
logger.setLevel(logging.INFO)
logger.propagate = False  # Don't propagate to root logger

# Only add handlers if not already added (prevents duplicates on reload)
if not logger.handlers:
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

    file_handler = logging.FileHandler(LOG_FILE)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)

# =============================================================================
# FLASK APP
# =============================================================================

app = Flask(__name__)

# =============================================================================
# SECURITY: Bot/Scanner Protection
# =============================================================================

# Paths that are commonly scanned by bots - reject silently (no logging)
BOT_SCAN_PATTERNS = frozenset({
    '.env', '.git', '.php', '.sql', '.bak', '.zip', '.tar', '.rar',
    'wp-', 'wordpress', 'phpmyadmin', 'admin.php', 'login.php',
    'config.', 'backup', 'dump', 'database', 'credentials',
    'docker-compose', 'package.json', 'composer.json', '.json',
    'graphql', 'graphiql', 'api/', 'rest/', '.xml',
})

# Legitimate path prefixes (tuple for fast startswith check)
LEGITIMATE_PREFIXES = ('/smarthome', '/health', '/tts/', '/placeholder', '/title', '/local-home/', '/test-tts', '/debug/')

# Track IPs making suspicious requests (simple in-memory rate limiting)
_suspicious_ips: dict = {}  # ip -> (count, first_seen, blocked_until)
SUSPICIOUS_THRESHOLD = 20  # requests
SUSPICIOUS_WINDOW = 60  # seconds
BLOCK_DURATION = 300  # 5 minutes
MAX_TRACKED_IPS = 200  # Reduced for Pi Zero memory (each entry ~100 bytes)


def get_real_ip():
    """Get real client IP, checking proxy headers."""
    # Tailscale Funnel and other proxies set these headers
    for header in ('Tailscale-User-Login', 'X-Forwarded-For', 'X-Real-IP'):
        ip = request.headers.get(header)
        if ip:
            # X-Forwarded-For can have multiple IPs, take the first
            return ip.split(',')[0].strip()
    return request.remote_addr


@app.before_request
def security_filter():
    """Block bot scans and rate-limit suspicious IPs."""
    path = request.path.lower()
    ip = get_real_ip()
    now = time.time()

    # Check if IP is blocked
    if ip in _suspicious_ips:
        count, first_seen, blocked_until = _suspicious_ips[ip]
        if blocked_until and now < blocked_until:
            return '', 403  # Silently reject blocked IPs
        if now - first_seen > SUSPICIOUS_WINDOW:
            # Reset counter after window expires
            del _suspicious_ips[ip]

    # Allow legitimate paths (fast tuple check)
    if path.startswith(LEGITIMATE_PREFIXES):
        return None  # Continue to handler

    # Check for bot scan patterns
    is_scan = any(pattern in path for pattern in BOT_SCAN_PATTERNS)
    if is_scan or path == '/':
        # Track suspicious activity
        if ip in _suspicious_ips:
            count, first_seen, blocked_until = _suspicious_ips[ip]
            count += 1
            if count > SUSPICIOUS_THRESHOLD:
                # Block this IP
                _suspicious_ips[ip] = (count, first_seen, now + BLOCK_DURATION)
                logger.warning(f"SECURITY: Blocked IP {ip} for {BLOCK_DURATION}s ({count} scan attempts)")
                return '', 403
            _suspicious_ips[ip] = (count, first_seen, blocked_until)
        else:
            # Prevent memory leak: evict oldest entries if too many tracked IPs
            if len(_suspicious_ips) >= MAX_TRACKED_IPS:
                oldest_ip = min(_suspicious_ips, key=lambda k: _suspicious_ips[k][1])
                del _suspicious_ips[oldest_ip]
            _suspicious_ips[ip] = (1, now, None)

        # Return 404 silently (don't log individual scan attempts)
        return '', 404

    return None  # Continue to handler

# Global instances
_state_manager: Optional[StateManager] = None
_tasks_client: Optional[TasksAPIClient] = None

# TTS-only mode: Google Assistant broadcast is DISABLED for account safety
# This is hardcoded - there is no toggle. The assistant module is not even loaded.

# Current mode for Task Commands device (default: "next")
_command_mode: str = "next"

# Current mode for Task Lists device (None = no routine selected)
_list_mode: Optional[str] = None


# =============================================================================
# TIMING & LATENCY METRICS
# =============================================================================

# Track recent latencies for health endpoint (circular buffer)
from collections import deque
_latency_buffer: deque = deque(maxlen=50)  # Last 50 requests
_latency_lock = threading.Lock()


class RequestTimer:
    """Track timing spans for a request."""

    def __init__(self):
        self.start_time = time.perf_counter()
        self.spans: dict[str, float] = {}
        self._span_starts: dict[str, float] = {}

    def start_span(self, name: str):
        self._span_starts[name] = time.perf_counter()

    def end_span(self, name: str):
        if name in self._span_starts:
            self.spans[name] = time.perf_counter() - self._span_starts[name]
            del self._span_starts[name]

    def total_time(self) -> float:
        return time.perf_counter() - self.start_time

    def log_timing(self, endpoint: str):
        total_ms = self.total_time() * 1000
        spans_str = ', '.join(f"{k}={v*1000:.1f}ms" for k, v in self.spans.items())
        logger.info(f"TIMING [{endpoint}] total={total_ms:.1f}ms | {spans_str}")
        # Track smarthome latencies for metrics
        if endpoint == 'smarthome_handler':
            with _latency_lock:
                _latency_buffer.append(total_ms)


def get_latency_stats() -> dict:
    """Get latency statistics from recent requests."""
    with _latency_lock:
        if not _latency_buffer:
            return {"samples": 0}
        samples = list(_latency_buffer)

    samples_sorted = sorted(samples)
    n = len(samples_sorted)
    return {
        "samples": n,
        "avg_ms": round(sum(samples) / n, 1),
        "min_ms": round(samples_sorted[0], 1),
        "max_ms": round(samples_sorted[-1], 1),
        "p50_ms": round(samples_sorted[n // 2], 1),
        "p95_ms": round(samples_sorted[int(n * 0.95)] if n >= 20 else samples_sorted[-1], 1),
    }


@app.before_request
def start_timer():
    g.timer = RequestTimer()


@app.after_request
def log_timing(response):
    # Skip logging for bot scans (blocked by security filter)
    if response.status_code in (403, 404) and not request.endpoint:
        return response
    if hasattr(g, 'timer'):
        g.timer.log_timing(request.endpoint or request.path)
    return response


# =============================================================================
# SERVICE GETTERS
# =============================================================================

def get_state() -> StateManager:
    global _state_manager
    if _state_manager is None:
        _state_manager = get_state_manager()
    return _state_manager


def get_tasks() -> Optional[TasksAPIClient]:
    global _tasks_client
    if _tasks_client is None:
        try:
            _tasks_client = get_tasks_client()
        except FileNotFoundError:
            logger.warning("Tasks API credentials not found")
            return None
    return _tasks_client


# =============================================================================
# UTILITIES
# =============================================================================

def verify_token() -> bool:
    """Verify request authentication using constant-time comparison."""
    token = request.args.get('token') or request.headers.get('X-Auth-Token')
    if token is None:
        return False
    return secrets.compare_digest(token, SECRET_TOKEN)


# Pre-compiled translation table for message sanitization
_SANITIZE_TABLE = str.maketrans({
    '"': None, "'": None, '[': None, ']': None,
    '{': None, '}': None, '(': None, ')': None,
    ':': ' ', ';': ' '
})


def sanitize_message(text: str, max_length: int = 120) -> str:
    """Sanitize message for TTS output."""
    text = text.translate(_SANITIZE_TABLE)
    text = ' '.join(text.split())
    if len(text) > max_length:
        text = text[:max_length - 3] + '...'
    return text


def filter_tasks_by_day(tasks: list[dict]) -> list[dict]:
    from datetime import date
    day = date.today().weekday()  # 0=Mon, 6=Sun
    is_weekend = day >= 5

    filtered = []
    for task in tasks:
        labels = {l.lower() for l in task.get("labels", [])}
        if is_weekend and "weekday" in labels:
            continue
        if not is_weekend and "weekend" in labels:
            continue
        filtered.append(task)

    if len(filtered) < len(tasks):
        logger.info(f"Day filter: {len(tasks)} -> {len(filtered)} tasks ({'weekend' if is_weekend else 'weekday'})")
    return filtered


# Home Graph API - Agent User ID only (used in SYNC response payload)
# Note: Automatic Home Graph requestSync removed for safety.
# After refreshing task lists, manually say "Hey Google, sync my devices"
HOMEGRAPH_AGENT_USER_ID = os.environ.get("HOMEGRAPH_AGENT_USER_ID", "task-relay-user")


def broadcast(message: str, tts_segments: Optional[list[str]] = None, display_title: Optional[str] = None) -> dict:
    """
    Send a message to speakers via TTS cast.

    Args:
        message: The message to speak (used if tts_segments not provided)
        tts_segments: Segment list for TTS. Each segment is synthesized
            individually and cached; composites are built by concatenating MP3
            bytes (zero API calls when cached). Prefer this over message.
        display_title: Text to display on Nest Hub screen during audio playback.

    TTS-only mode for three-account isolation. No Google Assistant SDK is used.
    TTS cast is fast (~35ms when cached) so always runs synchronously.
    """
    clean_message = sanitize_message(message)
    return _do_broadcast_routed(clean_message, tts_segments, display_title)


def _do_broadcast_routed(message: str, tts_segments: Optional[list[str]] = None, display_title: Optional[str] = None) -> dict:
    """
    TTS cast with broadcast-level retry.

    On failure, forces a Chromecast reconnect and retries once (300ms pause).
    Combined with cast_url()'s own retry, this gives up to 4 cast attempts.
    """
    caster = get_tts_caster()

    for attempt in range(2):
        try:
            result = caster.cast_message(message, segments=tts_segments, display_title=display_title)
            if result.get("success"):
                return {"success": True, "target": "tts_cast", "result": result}

            # First attempt failed — force reconnect and retry
            if attempt == 0:
                logger.warning(f"TTS cast failed (attempt 1), forcing reconnect...")
                caster.chromecast._cleanup_cast()
                time.sleep(0.3)
                continue

            logger.warning(f"TTS cast failed after retry: {result.get('error')}")
            return {"success": False, "error": result.get("error")}
        except Exception as e:
            if attempt == 0:
                logger.warning(f"TTS cast error (attempt 1): {e}, retrying...")
                caster.chromecast._cleanup_cast()
                time.sleep(0.3)
                continue
            logger.warning(f"TTS cast error after retry: {e}")
            return {"success": False, "error": str(e)}

    return {"success": False, "error": "unexpected"}


def complete_task_background(list_id: str, task_id: str, is_last: bool = False):
    """Mark task complete in background."""
    client = get_tasks()
    if client:
        client.complete_task_async(list_id, task_id, is_last=is_last)


# =============================================================================
# CONTROL HANDLERS
# =============================================================================

def _handle_next() -> dict:
    """
    Handle 'next' (done) command.

    CRITICAL PATH (must be fast):
    1. Read state from RAM
    2. Advance state
    3. Broadcast response

    BACKGROUND (after response):
    4. Mark complete in Google Tasks API
    5. Refresh cache
    """
    state = get_state()
    if not state.active:
        broadcast("No routine active")
        return {"success": True, "error": "no_routine"}

    # Capture before state change
    list_id = state.state.list_id
    list_name = state.state.list_name
    completed = state.state.current_task

    if not completed:
        broadcast("No current task")
        return {"success": True, "error": "no_task"}

    # Advance state (instant)
    try:
        completed, next_task, is_complete = state.done()
    except ValueError as e:
        return {"success": False, "error": str(e)}

    # Build and send TTS message
    if is_complete:
        message = f"{list_name} completed"
        broadcast(message, tts_segments=[list_name, "completed!"])
        # Clear the START event so the routine can be reactivated
        guard = get_guard()
        event_id = generate_event_id("START", list_id)
        guard.clear_event(event_id)
        get_tts_caster().stop_routine_mode()  # Stop Chromecast keepalive
    else:
        message = next_task['title']
        broadcast(message, tts_segments=["Next task is", next_task['title']], display_title=next_task['title'])
        # Prefetch the task after this one (if not already cached)
        upcoming = state.state.next_task
        if upcoming:
            get_tts_caster().prefetch_next_task(upcoming['title'])

    # Push notification + reminder timer
    notifier = get_notification_manager()
    if is_complete:
        notifier.stop_task_reminder()
    else:
        notifier.send("Next Task", next_task['title'])
        notifier.start_task_reminder(next_task['title'])

    # BACKGROUND: Mark complete in Todoist (is_last triggers parent auto-complete)
    complete_task_background(list_id, completed["id"], is_last=is_complete)

    logger.info(f"NEXT: {completed['title']} -> {'COMPLETE' if is_complete else next_task['title']}")
    return {"success": True, "is_complete": is_complete}


def _handle_skip() -> dict:
    """Handle skip command."""
    state = get_state()
    if not state.active:
        broadcast("No routine active")
        return {"success": True, "error": "no_routine"}

    try:
        skipped, new_current = state.skip()
    except ValueError as e:
        return {"success": False, "error": str(e)}

    message = new_current['title']
    broadcast(message, tts_segments=["Skipped. Next task is", new_current['title']], display_title=new_current['title'])

    # Prefetch the task after this one (if not already cached)
    upcoming = state.state.next_task
    if upcoming:
        get_tts_caster().prefetch_next_task(upcoming['title'])

    # Restart reminder timer (skip = progress)
    get_notification_manager().start_task_reminder(new_current['title'])

    logger.info(f"SKIP: {skipped['title']} -> {new_current['title']}")
    return {"success": True}


def _handle_repeat() -> dict:
    """Handle repeat command."""
    state = get_state()
    if not state.active:
        broadcast("No routine active")
        return {"success": True, "error": "no_routine"}

    try:
        current = state.repeat()
    except ValueError as e:
        return {"success": False, "error": str(e)}

    title = current['title']
    broadcast(f"The task is {title}", tts_segments=["The task is", title], display_title=title)
    logger.info(f"REPEAT: {title}")
    return {"success": True}


def _silent_stop_routine():
    """Silently stop any active routine (no TTS). Called by nightly 11:55 PM job."""
    state = get_state()
    if not state.active:
        logger.info("NIGHTLY STOP: no routine active")
        return

    routine_name = state.state.list_name
    list_id = state.state.list_id

    # Clear debounce guard so routine can be reactivated tomorrow
    guard = get_guard()
    event_id = generate_event_id("START", list_id)
    guard.clear_event(event_id)

    state.clear()
    get_tts_caster().stop_routine_mode()  # Stop Chromecast keepalive
    get_notification_manager().stop_task_reminder()

    logger.info(f"NIGHTLY STOP: silently stopped '{routine_name}'")


def _handle_stop() -> dict:
    """Handle stop command."""
    state = get_state()
    if state.active:
        routine_name = state.state.list_name
        list_id = state.state.list_id
        current_index = state.state.current_index
        total_tasks = len(state.state.tasks)
        remaining = total_tasks - current_index

        # Clear the START event so the routine can be reactivated
        guard = get_guard()
        event_id = generate_event_id("START", list_id)
        guard.clear_event(event_id)

        state.clear()
        get_tts_caster().stop_routine_mode()  # Stop Chromecast keepalive
        get_notification_manager().stop_task_reminder()
        broadcast(
            f"{routine_name} stopped. {remaining} of {total_tasks} tasks remaining",
            tts_segments=[routine_name, "stopped."],
        )
        logger.info(f"STOP: {routine_name} ({remaining}/{total_tasks} remaining)")
    else:
        broadcast("No routine active")
        logger.info("STOP: no routine was active")
    return {"success": True}


def _do_full_refresh(silent: bool = False):
    """
    Full refresh with change detection.

    Called by manual "refresh" command and daily midnight scheduler.
    Detects changes in lists and tasks, selectively regenerates TTS.

    Args:
        silent: If True, skip TTS announcement (used by midnight scheduler).
    """
    tasks_client = get_tasks()
    if not tasks_client:
        broadcast("Tasks not configured")
        return

    try:
        # ── Snapshot old state ──────────────────────────────────────
        old_lists = {
            lst["id"]: lst["title"]
            for lst in (tasks_client.get_cached_lists() or [])
        }

        old_tasks_by_list = tasks_client.get_tasks_snapshot()

        # ── Refresh lists from API ──────────────────────────────────
        tasks_client.refresh_lists_cache()
        new_lists_raw = tasks_client.get_cached_lists() or []
        new_lists = {lst["id"]: lst["title"] for lst in new_lists_raw}

        # Diff lists
        added_lists = set(new_lists) - set(old_lists)
        removed_lists = set(old_lists) - set(new_lists)
        renamed_lists = {
            lid for lid in (set(new_lists) & set(old_lists))
            if new_lists[lid] != old_lists[lid]
        }

        for lid in added_lists:
            logger.info(f"REFRESH: new list '{new_lists[lid]}'")
        for lid in removed_lists:
            logger.info(f"REFRESH: removed list '{old_lists[lid]}'")
        for lid in renamed_lists:
            logger.info(f"REFRESH: renamed list '{old_lists[lid]}' -> '{new_lists[lid]}'")

        # ── Refresh all task lists, detect task changes ─────────────
        tts_to_synthesize = []
        tts_to_invalidate = []

        for lst in new_lists_raw:
            list_id = lst["id"]
            try:
                tasks_client.refresh_cache(list_id)
            except Exception as e:
                logger.warning(f"Failed to refresh list {list_id}: {e}")
                continue

            # Get refreshed tasks from cache
            new_tasks_raw = tasks_client.get_tasks_cached(list_id) or []
            new_tasks = {t["id"]: t["title"] for t in new_tasks_raw}
            old_tasks = old_tasks_by_list.get(list_id, {})

            list_name = new_lists[list_id]

            # New tasks
            for tid in (set(new_tasks) - set(old_tasks)):
                tts_to_synthesize.append(new_tasks[tid])
                logger.info(f"REFRESH: new task '{new_tasks[tid]}' in '{list_name}'")

            # Removed/completed tasks (log only — may be recurring, don't invalidate TTS)
            for tid in (set(old_tasks) - set(new_tasks)):
                logger.info(f"REFRESH: task gone '{old_tasks[tid]}' from '{list_name}' (completed or deleted)")

            # Renamed/edited tasks
            for tid in (set(new_tasks) & set(old_tasks)):
                if new_tasks[tid] != old_tasks[tid]:
                    tts_to_invalidate.append(old_tasks[tid])
                    tts_to_synthesize.append(new_tasks[tid])
                    logger.info(f"REFRESH: task renamed '{old_tasks[tid]}' -> '{new_tasks[tid]}'")

        # ── Renamed lists: invalidate old name, synthesize new ──────
        for lid in renamed_lists:
            tts_to_invalidate.append(old_lists[lid])
            tts_to_synthesize.append(new_lists[lid])

        # ── Smart TTS cache update (TTS-only mode) ──────────────────
        try:
            caster = get_tts_caster()

            # Invalidate renamed items
            for title in tts_to_invalidate:
                caster.cache.invalidate_message(title)

            # Pre-cache all list names (for activation announcements)
            for list_name in new_lists.values():
                try:
                    caster.synthesize(list_name)
                except Exception as e:
                    logger.warning(f"REFRESH: TTS list name failed for '{list_name}': {e}")

            # Pre-cache new/changed task titles and composites
            for title in tts_to_synthesize:
                try:
                    caster.synthesize(title)
                    caster.synthesize_segments(["Next task is", title])
                    caster.synthesize_segments(["Skipped. Next task is", title])
                except Exception as e:
                    logger.warning(f"REFRESH: TTS pre-cache failed for '{title[:30]}': {e}")

            logger.info(
                f"REFRESH TTS: {len(new_lists)} lists, "
                f"invalidated {len(tts_to_invalidate)}, "
                f"synthesized {len(tts_to_synthesize)} tasks"
            )
        except Exception as e:
            logger.warning(f"REFRESH: TTS update failed: {e}")

        # ── Update active routine state ─────────────────────────────
        state = get_state()
        if state.active:
            try:
                fresh_tasks = tasks_client.get_tasks_cached(state.state.list_id)
                if fresh_tasks:
                    state.update_tasks(filter_tasks_by_day(fresh_tasks))
            except Exception as e:
                logger.warning(f"Failed to refresh active routine: {e}")

        # ── Invalidate SYNC cache ─────────────────────────────────────
        # Note: Home Graph requestSync removed for safety. User should manually
        # say "Hey Google, sync my devices" after refresh when changes detected.
        invalidate_sync_cache()

        list_count = len(new_lists)
        total_changes = (
            len(added_lists) + len(removed_lists) + len(renamed_lists)
            + len(tts_to_synthesize) + len(tts_to_invalidate)
        )

        if not silent:
            if total_changes > 0:
                broadcast(f"Refreshed {list_count} Task Lists. Sync devices to update", tts_segments=["Refreshed Task Lists."])
            else:
                broadcast(f"Refreshed {list_count} Task Lists", tts_segments=["Refreshed Task Lists."])

        logger.info(
            f"REFRESH: {list_count} lists, {total_changes} changes, "
            f"active={state.active}"
        )
    except Exception as e:
        broadcast("Refresh failed")
        logger.error(f"refresh failed: {e}")


def _handle_refresh() -> dict:
    """
    All-in-one refresh command.

    Voice: "Ok Google, refresh" (via Google Home Routine)
    Returns immediately, does work via background worker queue.
    """
    from worker import submit_lists_refresh
    submit_lists_refresh(_do_full_refresh)
    logger.info("REFRESH: Queued background refresh")
    return {"success": True, "started": True}


def _handle_activate(list_id: str) -> dict:
    """
    Activate a routine by list_id.

    Uses cached tasks for instant response.
    Refreshes cache in background.
    """
    state = get_state()

    # Check overlap
    if state.active:
        active_name = state.state.list_name
        broadcast(
            f"{active_name} is still active. Say stop first",
            tts_segments=[active_name, "is still active. Say stop first."],
        )
        return {"success": True, "blocked": True}

    # Debounce
    guard = get_guard()
    event_id = generate_event_id("START", list_id)
    if not guard.check_and_mark("activate", event_id):
        return {"success": True, "debounced": True}

    # Get tasks from cache
    tasks_client = get_tasks()
    if not tasks_client:
        broadcast("Tasks not configured")
        return {"success": True, "error": "not_configured"}

    # Get list name from cache (O(1) lookup)
    list_info = tasks_client.get_list_info(list_id)
    list_name = list_info.get("name") if list_info else None

    if not list_name:
        broadcast("List not found. Say refresh lists first.")
        return {"success": True, "error": "list_not_found"}

    # Get tasks (cache-first, filtered by day)
    tasks = filter_tasks_by_day(tasks_client.get_tasks_cached(list_id))
    if not tasks:
        broadcast(f"No tasks in {list_name}")
        return {"success": True, "error": "no_tasks"}

    # Activate
    routine = state.activate(
        list_id=list_id,
        list_name=list_name,
        slug=slugify(list_name),
        tasks=tasks
    )

    # TTS cast (fast ~35ms when cached)
    first_task = routine.current_task
    message = first_task['title']
    broadcast(message, tts_segments=[list_name, "Activated. First task is", first_task['title']], display_title=first_task['title'])

    # Push notification: mark routine started + start reminder timer
    notifier = get_notification_manager()
    notifier.mark_routine_started()
    notifier.start_task_reminder(first_task['title'])

    # Background: refresh cache and update state if tasks changed (via worker queue)
    def background_refresh():
        try:
            fresh_tasks = tasks_client.get_tasks(list_id)  # API call
            if fresh_tasks:
                tasks_client.update_cache(list_id, fresh_tasks)
                fresh_filtered = filter_tasks_by_day(fresh_tasks)
                if fresh_filtered != tasks:
                    state.update_tasks(fresh_filtered)
                    logger.info(f"ACTIVATE background: updated {list_name} with {len(fresh_filtered)} tasks")
        except Exception as e:
            logger.error(f"ACTIVATE background refresh failed: {e}")

    from worker import submit_cache_refresh
    submit_cache_refresh(background_refresh)

    # Pre-cache all task titles + composites for TTS cast
    all_titles = [t['title'] for t in tasks]
    caster = get_tts_caster()
    caster.pre_cache_routine(list_name, all_titles)

    # Start Chromecast keepalive for faster subsequent casts
    caster.start_routine_mode()

    logger.info(f"ACTIVATE: {list_name} ({len(tasks)} tasks)")
    return {"success": True, "list": list_name, "tasks": len(tasks)}


# =============================================================================
# SMART HOME RESPONSE BUILDERS
# =============================================================================

def _smarthome_error(body: dict, error_code: str, device_ids: Optional[list] = None) -> dict:
    """Build Smart Home error response."""
    if device_ids is None:
        device_ids = ["task-commands"]
    return {
        "requestId": body.get('requestId', 'unknown'),
        "payload": {
            "commands": [{
                "ids": device_ids,
                "status": "ERROR",
                "errorCode": error_code
            }]
        }
    }


# =============================================================================
# SMART HOME ENDPOINT
# =============================================================================

@app.route('/smarthome', methods=['POST'])
def smarthome_handler():
    """
    Main Smart Home fulfillment endpoint.

    Handles SYNC, EXECUTE, QUERY, DISCONNECT.
    """
    body = request.get_json() or {}
    intent = body.get('inputs', [{}])[0].get('intent', '')

    is_local = request.headers.get('X-Local-Home', 'false').lower() == 'true'
    path_type = "LOCAL" if is_local else "CLOUD"
    logger.info(f"Smart Home [{path_type}]: {intent}")

    if intent == 'action.devices.SYNC':
        return jsonify(_handle_sync(body))

    if intent == 'action.devices.EXECUTE':
        return jsonify(_handle_execute(body))

    if intent == 'action.devices.QUERY':
        # Report current modes for devices (task-broadcast removed for TTS-only mode)
        # Both traits are command-only (commandOnlyOnOff + commandOnlyInputSelector)
        # so QUERY only returns online status, no trait-specific state
        devices_state = {
            "task-commands": {
                "status": "SUCCESS",
                "online": True,
            },
            "task-lists": {
                "status": "SUCCESS",
                "online": True,
            },
        }
        return jsonify({
            "requestId": body.get('requestId', 'query'),
            "payload": {
                "devices": devices_state
            }
        })

    if intent == 'action.devices.DISCONNECT':
        return jsonify({"requestId": body.get('requestId'), "payload": {}})

    return jsonify(_smarthome_error(body, 'notSupported'))


# SYNC response cache (rebuilt only when lists change)
_sync_cache: Optional[dict] = None
_sync_cache_time: float = 0
SYNC_CACHE_TTL = 300  # 5 minutes


def invalidate_sync_cache():
    """Invalidate the cached SYNC response (call after lists refresh)."""
    global _sync_cache, _sync_cache_time
    _sync_cache = None
    _sync_cache_time = 0
    logger.debug("SYNC cache invalidated")


def _build_sync_payload() -> dict:
    """Build the SYNC device list payload (expensive, cached)."""
    devices = []

    # Device 1: Task Commands (using InputSelector for better automation support)
    devices.append({
        "id": "task-commands",
        "type": "action.devices.types.REMOTECONTROL",
        "traits": ["action.devices.traits.OnOff", "action.devices.traits.InputSelector"],
        "name": {
            "name": "Task Commands"
        },
        "willReportState": False,
        "attributes": {
            "availableInputs": [
                {"key": "next", "names": [{"name_synonym": ["next", "done", "complete"], "lang": "en"}]},
                {"key": "skip", "names": [{"name_synonym": ["skip"], "lang": "en"}]},
                {"key": "repeat", "names": [{"name_synonym": ["repeat", "again"], "lang": "en"}]},
                {"key": "stop", "names": [{"name_synonym": ["stop", "end", "cancel"], "lang": "en"}]},
                {"key": "refresh", "names": [{"name_synonym": ["refresh", "reload"], "lang": "en"}]}
            ],
            "orderedInputs": False,
            "commandOnlyInputSelector": True,
            "commandOnlyOnOff": True
        },
        "deviceInfo": {
            "manufacturer": "Task Relay",
            "model": "Control",
            "swVersion": "3.2.0"
        },
        "otherDeviceIds": [
            {"deviceId": "task-relay-local"},
            {"deviceId": "task-commands"}
        ],
        "customData": {
            "localPort": 5000,
            "proxyDeviceId": "task-relay-local"
        }
    })

    # Device 2: Task Lists (using InputSelector for better automation support)
    tasks_client = get_tasks()
    list_inputs = [{"key": "none", "names": [{"name_synonym": ["none", "no routine"], "lang": "en"}]}]
    for lst in (tasks_client.get_cached_lists() if tasks_client else []):
        list_name = lst.get("title", "Unknown")
        slug = slugify(list_name)
        list_inputs.append({
            "key": slug,
            "names": [{"name_synonym": [list_name.lower(), slug], "lang": "en"}]
        })

    devices.append({
        "id": "task-lists",
        "type": "action.devices.types.REMOTECONTROL",
        "traits": ["action.devices.traits.OnOff", "action.devices.traits.InputSelector"],
        "name": {
            "name": "Task Lists"
        },
        "willReportState": False,
        "attributes": {
            "availableInputs": list_inputs,
            "orderedInputs": False,
            "commandOnlyInputSelector": True,
            "commandOnlyOnOff": True
        },
        "deviceInfo": {
            "manufacturer": "Task Relay",
            "model": "Routine",
            "swVersion": "3.2.0"
        },
        "otherDeviceIds": [
            {"deviceId": "task-relay-local"},
            {"deviceId": "task-lists"}
        ],
        "customData": {
            "localPort": 5000,
            "proxyDeviceId": "task-relay-local"
        }
    })

    # NOTE: Task Broadcast toggle REMOVED for three-account isolation model
    # Google Assistant broadcast is disabled - only TTS cast is used

    logger.info(f"SYNC: 2 devices (Task Commands, Task Lists with {len(list_inputs) - 1} routines)")

    return {
        "agentUserId": HOMEGRAPH_AGENT_USER_ID,
        "devices": devices
    }


def _handle_sync(body: dict) -> dict:
    """
    Handle SYNC - returns all devices.

    Two-Device Architecture (TTS-only mode):
    1. Task Commands - OnOff + Modes (next, skip, repeat, stop, refresh)
    2. Task Lists - OnOff + Modes (one mode per cached routine)

    NOTE: Task Broadcast device REMOVED for three-account isolation.
    Google Assistant broadcast is disabled - only TTS cast is used.

    CACHE-ONLY: No API calls. Returns devices from lists_cache.
    Response is cached for up to 5 minutes.
    """
    global _sync_cache, _sync_cache_time

    request_id = body.get('requestId', 'sync')

    now = time.time()
    if _sync_cache is not None and (now - _sync_cache_time) < SYNC_CACHE_TTL:
        logger.info("SYNC: returning cached response")
        return {
            "requestId": request_id,
            "payload": _sync_cache
        }

    # Rebuild and cache
    _sync_cache = _build_sync_payload()
    _sync_cache_time = now

    return {
        "requestId": request_id,
        "payload": _sync_cache
    }


def _execute_command(mode: str) -> dict:
    """Execute a command based on the current command mode."""
    guard = get_guard()
    if not guard.should_execute(mode):
        logger.info(f"Command debounced: {mode}")
        return {"success": True, "debounced": True}

    if mode == "next":
        return _handle_next()
    elif mode == "skip":
        return _handle_skip()
    elif mode == "repeat":
        return _handle_repeat()
    elif mode == "stop":
        return _handle_stop()
    elif mode == "refresh":
        return _handle_refresh()
    else:
        logger.warning(f"Unknown command mode: {mode}")
        return {"success": False, "error": "unknown_mode"}


def _execute_list_activation(mode_slug: str) -> dict:
    """Find list by slug and activate it."""
    tasks_client = get_tasks()
    if not tasks_client:
        broadcast("Tasks not configured")
        return {"success": False, "error": "not_configured"}

    cached_lists = tasks_client.get_cached_lists() or []
    for lst in cached_lists:
        if slugify(lst.get('title', '')) == mode_slug:
            return _handle_activate(lst['id'])

    logger.warning(f"List not found for slug: {mode_slug}")
    broadcast("List not found")
    return {"success": False, "error": "list_not_found"}


def _handle_execute(body: dict) -> dict:
    """
    Handle EXECUTE - route commands to handlers.

    Device routing (TTS-only mode):
    - task-commands: SetModes to set command, OnOff to execute
    - task-lists: SetModes to set routine, OnOff to activate

    NOTE: task-broadcast device REMOVED for three-account isolation.
    """
    global _command_mode, _list_mode

    try:
        command = body.get('inputs', [{}])[0].get('payload', {}).get('commands', [{}])[0]
        device_ids = [d.get('id') for d in command.get('devices', [])]
        execution = command.get('execution', [{}])[0]
    except (IndexError, KeyError, TypeError):
        return _smarthome_error(body, 'protocolError')

    cmd = execution.get('command', '')
    params = execution.get('params', {})

    logger.info(f"EXECUTE: {cmd} devices={device_ids} params={params}")

    # Handle SetModes command (set mode without executing)
    if cmd == 'action.devices.commands.SetModes':
        mode_settings = params.get("updateModeSettings", {})

        if 'task-commands' in device_ids:
            new_mode = mode_settings.get("command")
            if new_mode:
                _command_mode = new_mode
                logger.info(f"COMMAND_MODE: set to {_command_mode}")
            return {
                "requestId": body.get('requestId', 'unknown'),
                "payload": {
                    "commands": [{
                        "ids": ["task-commands"],
                        "status": "SUCCESS",
                        "states": {
                            "on": False,
                            "online": True,
                            "currentModeSettings": {"command": _command_mode}
                        }
                    }]
                }
            }

        if 'task-lists' in device_ids:
            new_mode = mode_settings.get("routine")
            if new_mode:
                _list_mode = new_mode if new_mode != "none" else None
                logger.info(f"LIST_MODE: set to {_list_mode}")
            return {
                "requestId": body.get('requestId', 'unknown'),
                "payload": {
                    "commands": [{
                        "ids": ["task-lists"],
                        "status": "SUCCESS",
                        "states": {
                            "on": False,
                            "online": True,
                            "currentModeSettings": {"routine": _list_mode or "none"}
                        }
                    }]
                }
            }

        return _smarthome_error(body, 'deviceNotFound', device_ids)

    # Handle SetInput command (InputSelector trait - for automation support)
    # NOTE: For stop/refresh, execute immediately on SetInput to avoid race condition
    # with OnOff command (Google doesn't guarantee action order in automations)
    if cmd == 'action.devices.commands.SetInput':
        new_input = params.get("newInput")

        if 'task-commands' in device_ids:
            if new_input:
                _command_mode = new_input
                logger.info(f"COMMAND_MODE (SetInput): set to {_command_mode}")
                # Execute command immediately on SetInput - don't wait for OnOff
                # This fixes race condition where OnOff arrives before SetInput
                # OnOff will be ignored for task-commands (just acknowledges)
                _execute_command(new_input)
                logger.info(f"COMMAND_MODE (SetInput): executed {new_input}")
            return {
                "requestId": body.get('requestId', 'unknown'),
                "payload": {
                    "commands": [{
                        "ids": ["task-commands"],
                        "status": "SUCCESS",
                        "states": {
                            "on": False,
                            "online": True,
                            "currentInput": _command_mode
                        }
                    }]
                }
            }

        if 'task-lists' in device_ids:
            if new_input:
                _list_mode = new_input if new_input != "none" else None
                logger.info(f"LIST_MODE (SetInput): set to {_list_mode}")
                # Execute activation immediately on SetInput - don't wait for OnOff
                # This fixes race condition where OnOff arrives before SetInput
                # OnOff will be ignored for task-lists (just acknowledges)
                if _list_mode:
                    _execute_list_activation(_list_mode)
                    logger.info(f"LIST_MODE (SetInput): activated {_list_mode}")
            return {
                "requestId": body.get('requestId', 'unknown'),
                "payload": {
                    "commands": [{
                        "ids": ["task-lists"],
                        "status": "SUCCESS",
                        "states": {
                            "on": False,
                            "online": True,
                            "currentInput": _list_mode or "none"
                        }
                    }]
                }
            }

        return _smarthome_error(body, 'deviceNotFound', device_ids)

    # Handle OnOff commands
    if cmd == 'action.devices.commands.OnOff':
        # Task Commands — skip execution, SetInput already handled it
        # This avoids race condition where OnOff arrives before SetInput
        if 'task-commands' in device_ids:
            if params.get('on'):
                # Command already executed by SetInput - just acknowledge
                logger.info(f"OnOff: task-commands acknowledged (command executed by SetInput)")
            else:
                # Turn off = stop (direct voice command without SetInput)
                _handle_stop()
            return {
                "requestId": body.get('requestId', 'unknown'),
                "payload": {
                    "commands": [{
                        "ids": ["task-commands"],
                        "status": "SUCCESS",
                        "states": {
                            "on": False,
                            "online": True,
                            "currentModeSettings": {"command": _command_mode}
                        }
                    }]
                }
            }

        # Task Lists — skip activation on ON (SetInput already handled it)
        # This avoids race condition where OnOff arrives before SetInput
        if 'task-lists' in device_ids:
            if params.get('on'):
                # Activation already executed by SetInput - just acknowledge
                logger.info(f"OnOff: task-lists acknowledged (activation executed by SetInput)")
            else:
                # Turn off = stop
                _handle_stop()
            return {
                "requestId": body.get('requestId', 'unknown'),
                "payload": {
                    "commands": [{
                        "ids": ["task-lists"],
                        "status": "SUCCESS",
                        "states": {
                            "on": False,
                            "online": True,
                            "currentModeSettings": {"routine": _list_mode or "none"}
                        }
                    }]
                }
            }

        logger.warning(f"Unknown device: {device_ids}")
        return _smarthome_error(body, 'deviceNotFound', device_ids)

    return _smarthome_error(body, 'commandNotSupported', device_ids)


# =============================================================================
# OTHER ENDPOINTS
# =============================================================================

@app.route('/local-home/index.html', methods=['GET'])
def local_home_html():
    """Serve Local Home SDK test page."""
    return """<html>
  <head>
    <script src="//www.gstatic.com/eureka/smarthome/smarthome_sdk.js"></script>
    <script src="/local-home/bundle.js"></script>
  </head>
  <body>
    <h1>Task Relay Local Home App</h1>
    <p>This page loads the Local Home SDK for testing.</p>
  </body>
</html>"""


@app.route('/local-home/log', methods=['POST'])
def local_home_log():
    """Receive logs from Local Home SDK app for debugging."""
    data = request.get_json() or {}
    msg = data.get('message', 'no message')
    level = data.get('level', 'INFO')
    logger.info(f"[LOCAL-HOME-APP] [{level}] {msg}")
    return jsonify({"status": "logged"})


@app.route('/local-home/devices', methods=['GET'])
def local_home_devices():
    """Return all device IDs for REACHABLE_DEVICES handler."""
    # 2 devices only (task-broadcast removed for TTS-only mode)
    device_ids = ["task-commands", "task-lists"]
    return jsonify({"devices": device_ids})


@app.route('/local-home/bundle.js', methods=['GET'])
def local_home_bundle():
    """Serve Local Home SDK bundle."""
    # Check multiple locations for the bundle
    bundle_paths = [
        BASE_DIR / "local-home" / "bundle.js",           # Production: ~/google-home-task-relay/local-home/
        BASE_DIR.parent / "local-home-app" / "dist" / "bundle.js",  # Dev: ../local-home-app/dist/
        Path(__file__).parent.parent / "local-home-app" / "dist" / "bundle.js",  # Relative to server.py
    ]
    for bundle_path in bundle_paths:
        if bundle_path.exists():
            logger.info(f"Serving Local Home bundle from: {bundle_path}")
            return send_file(bundle_path, mimetype='application/javascript')
    logger.warning(f"Local Home bundle not found in any location: {bundle_paths}")
    return "// Bundle not found", 404, {'Content-Type': 'application/javascript'}


@app.route('/tts/<filename>', methods=['GET'])
def serve_tts(filename):
    """Serve cached TTS audio files for Chromecast playback. No auth required (LAN access)."""
    caster = get_tts_caster()
    path = caster.cache.get_path_for_hash(filename)
    if path is None:
        return "Not found", 404
    return send_file(path, mimetype="audio/mpeg")


# Cached placeholder image for title-only casts
_placeholder_cache = None


@app.route('/title', methods=['GET'])
def serve_title_page():
    """Serve a simple HTML page displaying a title - for URL Cast Receiver."""
    title = request.args.get('text', 'Task')
    # Escape HTML entities for safety
    from html import escape
    safe_title = escape(title)
    html = f'''<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        body {{
            background: #1e1e1e;
            color: #ffffff;
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
            display: flex;
            align-items: center;
            justify-content: center;
            min-height: 100vh;
            padding: 40px;
        }}
        h1 {{
            font-size: clamp(36px, 8vw, 72px);
            font-weight: 600;
            text-align: center;
            line-height: 1.3;
            max-width: 90%;
            word-wrap: break-word;
        }}
    </style>
</head>
<body>
    <h1>{safe_title}</h1>
</body>
</html>'''
    return html, 200, {'Content-Type': 'text/html; charset=utf-8'}


@app.route('/placeholder.jpg', methods=['GET'])
def serve_placeholder():
    """Serve minimal dark placeholder image for title-only display casts."""
    global _placeholder_cache
    from io import BytesIO

    if _placeholder_cache is None:
        # Generate a small dark gray placeholder image
        from PIL import Image
        img = Image.new('RGB', (100, 100), (30, 30, 30))
        buf = BytesIO()
        img.save(buf, format='JPEG', quality=50)
        _placeholder_cache = buf.getvalue()

    return send_file(BytesIO(_placeholder_cache), mimetype="image/jpeg")


@app.route('/test-tts', methods=['POST'])
def test_tts():
    """Test TTS cast functionality."""
    if not verify_token():
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json() or {}
    message = data.get('message', 'Testing TTS cast')

    try:
        result = broadcast(message, tts_segments=[message])
        return jsonify({
            "success": result.get("success", False),
            "message": message,
            "result": result
        })
    except Exception as e:
        logger.error(f"Test TTS failed: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route('/health', methods=['GET'])
def health():
    """Health check endpoint."""
    from worker import get_worker

    state = get_state()
    tasks_client = get_tasks()

    cached_lists = []
    if tasks_client:
        cached_lists = tasks_client.get_cached_lists() or []

    worker = get_worker()
    return jsonify({
        "status": "ok",
        "version": "3.2.0",
        "architecture": "tts-only",
        "active_routine": state.state.list_name if state.active else None,
        "cached_lists": len(cached_lists),
        "output_mode": "tts_cast",  # Locked - Google Assistant broadcast disabled
        "worker": worker.get_stats(),
        "latency": get_latency_stats()
    })


@app.route('/debug/lists', methods=['GET'])
def debug_lists():
    """Debug: Show cached lists and their mode slugs."""
    if not verify_token():
        return jsonify({"error": "Unauthorized"}), 401

    tasks_client = get_tasks()
    if not tasks_client:
        return jsonify({"error": "Tasks API not configured"}), 500

    cached_lists = tasks_client.get_cached_lists() or []

    lists_info = []
    for lst in cached_lists:
        list_id = lst.get("id")
        title = lst.get("title", "Unknown")
        lists_info.append({
            "id": list_id,
            "title": title,
            "mode_slug": slugify(title) if title else None
        })

    return jsonify({
        "cached_lists": lists_info,
        "count": len(lists_info),
        "current_command_mode": _command_mode,
        "current_list_mode": _list_mode,
        "hint": "Use Automations: Set Task Lists routine to '<slug>' + Turn on Task Lists"
    })


@app.route('/debug/state', methods=['GET'])
def debug_state():
    """Debug: Show current routine state."""
    if not verify_token():
        return jsonify({"error": "Unauthorized"}), 401

    state = get_state()
    return jsonify(state.get_status())


@app.route('/debug/queue', methods=['GET'])
def debug_queue():
    """Debug: Show background worker queue status."""
    if not verify_token():
        return jsonify({"error": "Unauthorized"}), 401

    from worker import get_worker
    return jsonify(get_worker().get_stats())


@app.route('/debug/sync_payload', methods=['GET'])
def debug_sync_payload():
    """Debug: Show exact SYNC response that Google receives."""
    if not verify_token():
        return jsonify({"error": "Unauthorized"}), 401

    # Build the same response as _handle_sync()
    return jsonify(_handle_sync({"requestId": "debug"}))


# =============================================================================
# STARTUP
# =============================================================================

def initialize():
    """Initialize services on startup."""
    logger.info("=" * 50)
    logger.info("Google Home Task Relay v3.2.0 starting...")
    logger.info("Architecture: TTS-Only (Three-Account Isolation Model)")
    logger.info("Google Assistant broadcast: DISABLED for account safety")
    logger.info("=" * 50)

    # NOTE: Google Assistant initialization REMOVED for account safety
    # The assistant module is not loaded in TTS-only mode

    # Initialize Tasks API (Google Tasks or Todoist)
    from tasks_api import get_task_provider
    provider = get_task_provider()

    try:
        tasks = get_tasks()
        if tasks:
            provider_name = "Todoist" if provider == "todoist" else "Google Tasks"
            logger.info(f"✓ {provider_name} API initialized")
            # Load lists cache on boot
            cached = tasks.get_cached_lists()
            if cached:
                logger.info(f"✓ Lists cache: {len(cached)} lists")
            else:
                logger.info("✓ Lists cache empty (say 'refresh' to populate)")
            # Schedule daily midnight refresh (no immediate refresh — uses disk cache)
            from worker import start_daily_refresh, start_nightly_reset, start_nightly_stop
            start_daily_refresh(_do_full_refresh)

            # Schedule nightly routine stop at 11:55 PM (all providers)
            start_nightly_stop(_silent_stop_routine)
            logger.info("✓ Nightly routine stop scheduled (11:55 PM)")

            # For Todoist: schedule nightly reset at 11:57 PM
            if provider == "todoist":
                start_nightly_reset(tasks.complete_due_today_routines)
                logger.info("✓ Todoist nightly reset scheduled (11:57 PM)")
        else:
            logger.warning("⚠ Tasks API not configured")
    except Exception as e:
        logger.error(f"✗ Tasks API init failed: {e}")

    # Initialize State
    get_state()
    logger.info("✓ State manager initialized (no auto-resume)")

    # Initialize TTS Cast (only output method - no broadcast fallback)
    try:
        caster = get_tts_caster()
        logger.info(f"✓ TTS Cast initialized — Chromecast target: '{caster.device_name}'")
        # Pre-warm Chromecast in background
        caster.pre_warm()
        logger.info("✓ Chromecast pre-warm started")
        # Pre-cache static phrases in background
        caster.pre_cache_static()
        logger.info("✓ TTS static phrase caching started")
    except Exception as e:
        logger.warning(f"⚠ TTS Cast init: {e} (will retry on use)")

    # Initialize push notifications (ntfy.sh)
    notifier = get_notification_manager()
    if notifier.enabled:
        from worker import start_routine_reminder
        start_routine_reminder(notifier.check_routine_started)
        logger.info(f"✓ Push notifications enabled (topic: {NTFY_TOPIC})")
    else:
        logger.info("✓ Push notifications disabled (no NTFY_TOPIC)")

    logger.info(f"✓ Output mode: TTS Cast only (broadcast disabled)")
    logger.info(f"✓ Binding to: {BIND_HOST}:5000")
    logger.info("=" * 50)
    logger.info("Ready. Say 'ok google refresh' to start.")
    logger.info("=" * 50)


# =============================================================================
# MAIN
# =============================================================================

if __name__ == "__main__":
    initialize()
    app.run(host=BIND_HOST, port=5000, debug=False)
