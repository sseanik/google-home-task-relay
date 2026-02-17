#!/usr/bin/env python3
"""
Idempotency and Debounce for Task Relay v3

Prevents double-speaking and duplicate command execution:
- Event-based idempotency: don't re-announce the same event twice
- Time-based debounce: ignore duplicate commands within a window

Google devices sometimes fire duplicate EXECUTE calls, and users may
repeat themselves. This module ensures we don't double-announce.
"""

import logging
import threading
import time
from collections import deque
from typing import Optional

logger = logging.getLogger("task-relay")

# Debounce window in seconds
DEBOUNCE_WINDOW = 2.0

# Maximum event IDs to track (memory limit)
MAX_EVENT_HISTORY = 100


class IdempotencyGuard:
    """
    Guards against duplicate announcements and commands.

    Features:
    - Event-based idempotency: track event_ids to prevent re-announcements
    - Time-based debounce: ignore duplicate commands within window
    - Thread-safe for concurrent requests
    """

    def __init__(self, debounce_window: float = DEBOUNCE_WINDOW):
        """
        Initialize the guard.

        Args:
            debounce_window: Seconds to ignore duplicate commands
        """
        self.debounce_window = debounce_window

        # Event history for idempotency (event_id -> timestamp)
        self._events: dict[str, float] = {}
        self._events_lock = threading.Lock()

        # Last command timestamps for debounce (command -> timestamp)
        self._last_commands: dict[str, float] = {}
        self._commands_lock = threading.Lock()

        # Event queue for cleanup (FIFO)
        self._event_queue: deque[str] = deque(maxlen=MAX_EVENT_HISTORY)

    def should_announce(self, event_id: str) -> bool:
        """
        Check if this event should be announced (idempotency check).

        Returns True if this is a new event, False if already announced.
        Marks the event as announced if returning True.

        Args:
            event_id: Unique event identifier (e.g., "START#1234567890", "NEXT#task-id")
        """
        now = time.time()

        with self._events_lock:
            if event_id in self._events:
                # Already announced this event
                elapsed = now - self._events[event_id]
                logger.warning(f"Duplicate event blocked: {event_id} (announced {elapsed:.1f}s ago)")
                return False

            # New event - mark as announced
            # Clean up evicted entry before appending (deque maxlen auto-evicts
            # the oldest, but the _events dict still holds a reference)
            if len(self._event_queue) == self._event_queue.maxlen:
                evicted = self._event_queue[0]
                self._events.pop(evicted, None)
            self._events[event_id] = now
            self._event_queue.append(event_id)

        return True

    def should_execute(self, command: str) -> bool:
        """
        Check if this command should be executed (debounce check).

        Returns True if enough time has passed since last identical command,
        False if within debounce window.

        Args:
            command: Command name (e.g., "done", "skip", "activate")
        """
        now = time.time()

        with self._commands_lock:
            last_time = self._last_commands.get(command, 0)
            elapsed = now - last_time

            if elapsed < self.debounce_window:
                logger.warning(f"Command debounced: {command} (only {elapsed:.2f}s since last)")
                return False

            # Update last command time
            self._last_commands[command] = now

        return True

    def check_and_mark(self, command: str, event_id: str) -> bool:
        """
        Combined check: debounce + idempotency.

        Returns True only if both checks pass.

        Args:
            command: Command name for debounce
            event_id: Event ID for idempotency
        """
        # Check debounce first (faster)
        if not self.should_execute(command):
            return False

        # Then check idempotency
        if not self.should_announce(event_id):
            return False

        return True

    def clear_event(self, event_id: str):
        """
        Clear a specific event from the idempotency tracker.

        Use this when a routine is stopped to allow it to be restarted.
        """
        with self._events_lock:
            if event_id in self._events:
                del self._events[event_id]
                # Also remove from queue if present
                try:
                    self._event_queue.remove(event_id)
                except ValueError:
                    pass  # Not in queue, that's fine
                logger.debug(f"Cleared event: {event_id}")


# Global instance
_guard: Optional[IdempotencyGuard] = None


def get_guard() -> IdempotencyGuard:
    """Get the global idempotency guard instance."""
    global _guard
    if _guard is None:
        _guard = IdempotencyGuard()
    return _guard


def generate_event_id(command: str, *args) -> str:
    """
    Generate a unique event ID for a command.

    Examples:
        generate_event_id("START", list_id) -> "START#list-id"
        generate_event_id("NEXT", task_id) -> "NEXT#task-id"
        generate_event_id("REPEAT", task_id) -> "REPEAT#task-id"
    """
    if args:
        return f"{command.upper()}#{'-'.join(str(a) for a in args)}"
    else:
        return f"{command.upper()}#{int(time.time() * 1000)}"
