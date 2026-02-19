#!/usr/bin/env python3
"""
Push Notifications for Task Relay via ntfy.sh

Sends task notifications to phone. Three notification types:
1. Task advance — push current task title on "next"
2. 1-hour reminder — if stuck on a task for 1 hour, remind (repeats hourly)
3. 6 PM routine reminder — nudge to start if no routine activated today

Opt-in: set NTFY_TOPIC in .env to enable. Empty = disabled.
"""

import logging
import os
import threading
from typing import Optional

import requests

logger = logging.getLogger("task-relay")

# Configuration
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")

# Reminder interval (seconds)
TASK_REMINDER_INTERVAL = 3600  # 1 hour


class NotificationManager:
    """Manages push notifications via ntfy.sh."""

    def __init__(self):
        self.enabled = bool(NTFY_TOPIC)
        self._url = f"{NTFY_SERVER}/{NTFY_TOPIC}" if self.enabled else None

        # Task reminder state
        self._reminder_stop = threading.Event()
        self._reminder_thread: Optional[threading.Thread] = None
        self._reminder_task: Optional[str] = None

        # Routine tracking (reset daily by 6 PM check)
        self._routine_started_today = False

    def send(self, title: str, message: str, priority: int = 3) -> bool:
        """
        Send a push notification via ntfy.sh.

        Args:
            title: Notification title
            message: Notification body
            priority: 1-5 (1=min, 3=default, 5=max)

        Returns:
            True if sent successfully, False otherwise
        """
        if not self.enabled:
            return False

        try:
            response = requests.post(
                self._url,
                data=message.encode("utf-8"),
                headers={
                    "Title": title,
                    "Priority": str(priority),
                },
                timeout=5,
            )
            response.raise_for_status()
            logger.info(f"NOTIFY: sent '{title}' — {message}")
            return True
        except Exception as e:
            logger.warning(f"NOTIFY: failed to send '{title}': {e}")
            return False

    def start_task_reminder(self, task_title: str):
        """
        Start hourly reminder for current task.

        Auto-cancels any previous reminder. Uses threading.Event.wait()
        for instant cancellation (same pattern as Chromecast keepalive).
        """
        # Stop existing reminder first
        self.stop_task_reminder()

        if not self.enabled:
            return

        self._reminder_task = task_title
        self._reminder_stop = threading.Event()
        stop_event = self._reminder_stop  # Local capture for this thread

        def _reminder_loop():
            while not stop_event.is_set():
                # Wait for interval (interruptible)
                stop_event.wait(timeout=TASK_REMINDER_INTERVAL)
                if stop_event.is_set():
                    break
                # Still on the same task after interval
                self.send(
                    "Task Reminder",
                    f"Still working on: {self._reminder_task}",
                    priority=4,
                )

        self._reminder_thread = threading.Thread(
            target=_reminder_loop,
            daemon=True,
            name="task-reminder",
        )
        self._reminder_thread.start()
        logger.debug(f"NOTIFY: task reminder started for '{task_title}'")

    def stop_task_reminder(self):
        """Stop the hourly task reminder instantly."""
        self._reminder_stop.set()
        self._reminder_thread = None
        self._reminder_task = None

    def mark_routine_started(self):
        """Flag that a routine was activated today."""
        self._routine_started_today = True

    def check_routine_started(self):
        """
        Called at 6 PM by scheduler. Sends reminder if no routine
        was started today, then resets the flag for tomorrow.
        """
        if not self._routine_started_today:
            self.send(
                "Routine Reminder",
                "Time to start your routine",
                priority=4,
            )
        # Reset for tomorrow
        self._routine_started_today = False


# Singleton
_instance: Optional[NotificationManager] = None
_lock = threading.Lock()


def get_notification_manager() -> NotificationManager:
    """Get the global NotificationManager instance."""
    global _instance
    if _instance is None:
        with _lock:
            if _instance is None:
                _instance = NotificationManager()
    return _instance
