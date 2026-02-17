#!/usr/bin/env python3
"""
Google Tasks API Client for Task Relay v3

Handles marking tasks as complete in Google Tasks.
Runs in background to avoid blocking voice responses.

Features:
- Write-through disk cache for instant startup after reboot
- Cache-first retrieval with async background refresh
- Skip fetch if cache is recent (< CACHE_FRESH_SECONDS)
- Background task completion via worker queue
"""

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Optional
from datetime import datetime, timezone

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from utils import slugify

logger = logging.getLogger("task-relay")

# Scopes for Google Tasks API
SCOPES = ["https://www.googleapis.com/auth/tasks"]

# Default cache file location (on ramdisk for speed, with disk backup)
DEFAULT_CACHE_FILE = "/mnt/ramdisk/tasks_cache.json"
DISK_CACHE_BACKUP = Path.home() / ".config" / "task-relay" / "tasks_cache.json"

# Cache freshness threshold - skip API fetch if cache is newer than this
CACHE_FRESH_SECONDS = float(os.environ.get("CACHE_FRESH_SECONDS", "5.0"))


class TasksAPIClient:
    """
    Google Tasks API client for managing task completion status.

    All operations are designed to run in background threads to avoid
    blocking the voice response path.
    """

    def __init__(self, credentials_path: str, cache_file: str = None):
        """
        Initialize the Tasks API client.

        Args:
            credentials_path: Path to OAuth2 credentials JSON file
            cache_file: Path to cache file (default: ramdisk with disk backup)
        """
        self.credentials_path = Path(credentials_path)
        self._service = None
        self._credentials = None
        self._lock = threading.Lock()

        # Cache file paths
        self._cache_file = Path(cache_file) if cache_file else Path(DEFAULT_CACHE_FILE)
        self._cache_backup = DISK_CACHE_BACKUP

        # Task cache: list_id -> {"tasks": [...], "updated_at": timestamp}
        self._cache: dict[str, dict] = {}
        self._cache_lock = threading.Lock()

        # Lists cache: list_id -> {"name": "...", "slug": "..."}
        # Separate from task cache for fast SYNC responses
        self._lists_cache: dict[str, dict] = {}
        self._lists_cache_lock = threading.Lock()

        # Load cache from disk on startup (hot path)
        self._load_cache_from_disk()
        self._load_lists_cache_from_disk()

        # Load and refresh credentials
        self._load_credentials()

    def _load_credentials(self):
        """Load credentials from file and refresh if needed."""
        if not self.credentials_path.exists():
            raise FileNotFoundError(f"Credentials file not found: {self.credentials_path}")

        with open(self.credentials_path, 'r') as f:
            creds_data = json.load(f)

        self._credentials = Credentials(
            token=creds_data.get('access_token'),
            refresh_token=creds_data.get('refresh_token'),
            token_uri=creds_data.get('token_uri', 'https://oauth2.googleapis.com/token'),
            client_id=creds_data.get('client_id'),
            client_secret=creds_data.get('client_secret'),
            scopes=creds_data.get('scopes', SCOPES)
        )

        # Refresh if expired
        if self._credentials.expired or not self._credentials.valid:
            self._credentials.refresh(Request())
            self._save_credentials()

    def _save_credentials(self):
        """Save refreshed credentials back to file."""
        try:
            creds_data = {
                'access_token': self._credentials.token,
                'refresh_token': self._credentials.refresh_token,
                'token_uri': self._credentials.token_uri,
                'client_id': self._credentials.client_id,
                'client_secret': self._credentials.client_secret,
                'scopes': list(self._credentials.scopes) if self._credentials.scopes else SCOPES
            }
            with open(self.credentials_path, 'w') as f:
                json.dump(creds_data, f, indent=2)
        except Exception as e:
            logger.error(f"Failed to save credentials: {e}")

    def _load_cache_from_disk(self):
        """Load task cache from disk on startup for hot path."""
        # Try ramdisk first, then disk backup
        for cache_path in [self._cache_file, self._cache_backup]:
            try:
                if cache_path.exists():
                    with open(cache_path, 'r') as f:
                        data = json.load(f)
                    with self._cache_lock:
                        self._cache = data
                    logger.info(f"Loaded task cache from {cache_path}: {len(data)} lists")
                    return
            except Exception as e:
                logger.warning(f"Failed to load cache from {cache_path}: {e}")
        logger.info("No existing task cache found, starting fresh")

    def _save_cache_to_disk(self):
        """Write-through cache persistence."""
        with self._cache_lock:
            data = self._cache.copy()

        # Save to both ramdisk (fast) and disk backup (survives reboot)
        for cache_path in [self._cache_file, self._cache_backup]:
            try:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                with open(cache_path, 'w') as f:
                    json.dump(data, f)
            except Exception as e:
                logger.warning(f"Failed to save cache to {cache_path}: {e}")

    @property
    def service(self):
        """Get or create the Tasks API service with 10s timeout."""
        if self._service is None:
            with self._lock:
                if self._service is None:
                    import httplib2
                    from google_auth_httplib2 import AuthorizedHttp
                    http = AuthorizedHttp(
                        self._credentials,
                        http=httplib2.Http(timeout=10),
                    )
                    self._service = build('tasks', 'v1', http=http)
        return self._service

    def complete_task(self, task_list_id: str, task_id: str) -> dict:
        """
        Mark a task as completed with 1 retry on transient failure.

        Uses patch() for a single API call instead of get() + update().

        Args:
            task_list_id: The task list ID
            task_id: The task ID

        Returns:
            dict with 'success' and optional 'error'
        """
        for attempt in range(2):
            try:
                result = self.service.tasks().patch(
                    tasklist=task_list_id,
                    task=task_id,
                    body={
                        'status': 'completed',
                        'completed': datetime.now(timezone.utc).isoformat()
                    }
                ).execute()

                logger.info(f"Task completed: {result.get('title', task_id)}")
                return {"success": True, "task": result}

            except HttpError as e:
                if attempt == 0 and e.resp.status in (429, 500, 503):
                    delay = 1 * (2 ** attempt)  # Exponential backoff: 1s, 2s
                    logger.warning(f"Tasks API error (retrying in {delay}s): {e}")
                    time.sleep(delay)
                    continue
                logger.error(f"Tasks API error: {e}")
                return {"success": False, "error": str(e)}
            except Exception as e:
                if attempt == 0:
                    delay = 1 * (2 ** attempt)  # Exponential backoff: 1s, 2s
                    logger.warning(f"Task completion failed (retrying in {delay}s): {e}")
                    time.sleep(delay)
                    continue
                logger.error(f"Failed to complete task: {e}")
                return {"success": False, "error": str(e)}

    def complete_task_async(self, task_list_id: str, task_id: str):
        """
        Mark a task as completed via background worker queue.

        This is the primary method to use - fire and forget.
        Uses the worker queue to avoid spawning many threads.
        """
        from worker import submit_task_complete

        def _complete():
            result = self.complete_task(task_list_id, task_id)
            if not result["success"]:
                logger.error(f"Background task completion failed: {result.get('error')}")

        submit_task_complete(_complete)

    def get_task_lists(self) -> list[dict]:
        """
        Get all task lists.

        Returns:
            List of task list dicts with 'id' and 'title'
        """
        try:
            results = self.service.tasklists().list(maxResults=100).execute()
            lists = results.get('items', [])
            return [{"id": lst['id'], "title": lst['title']} for lst in lists]
        except HttpError as e:
            logger.error(f"Failed to get task lists: {e}")
            return []

    def get_cached_lists(self) -> list[dict]:
        """
        Get all lists from cache (no API call).

        Returns list of {id, title} for SYNC toggle generation.
        Cache-only for maximum speed.
        """
        with self._lists_cache_lock:
            return [
                {"id": list_id, "title": entry.get("name", "")}
                for list_id, entry in self._lists_cache.items()
                if entry.get("name")
            ]

    def get_list_info(self, list_id: str) -> Optional[dict]:
        """
        Get info for a specific list from cache.

        Args:
            list_id: The Google Tasks list ID

        Returns:
            {"name": "...", "slug": "..."} or None if not found
        """
        with self._lists_cache_lock:
            entry = self._lists_cache.get(list_id)
            if entry:
                return {"name": entry.get("name"), "slug": entry.get("slug")}
            return None

    def refresh_lists_cache(self):
        """
        Refresh the lists cache from Google Tasks API.

        Call on boot, periodically, and when list not found.
        """
        try:
            lists = self.get_task_lists()
            with self._lists_cache_lock:
                self._lists_cache.clear()
                for lst in lists:
                    self._lists_cache[lst['id']] = {
                        "name": lst['title'],
                        "slug": slugify(lst['title'])
                    }
            logger.info(f"Lists cache refreshed: {len(lists)} lists")
            self._save_lists_cache_to_disk()
        except Exception as e:
            logger.error(f"Failed to refresh lists cache: {e}")

    def _save_lists_cache_to_disk(self):
        """Persist lists cache to disk."""
        from worker import submit_cache_save

        def _save():
            with self._lists_cache_lock:
                data = self._lists_cache.copy()

            lists_cache_path = self._cache_backup.parent / "lists_cache.json"
            try:
                with open(lists_cache_path, 'w') as f:
                    json.dump(data, f)
            except Exception as e:
                logger.warning(f"Failed to save lists cache: {e}")

        submit_cache_save(_save)

    def _load_lists_cache_from_disk(self):
        """Load lists cache from disk on startup."""
        lists_cache_path = self._cache_backup.parent / "lists_cache.json"
        try:
            if lists_cache_path.exists():
                with open(lists_cache_path, 'r') as f:
                    data = json.load(f)
                with self._lists_cache_lock:
                    self._lists_cache = data
                logger.info(f"Loaded lists cache from disk: {len(data)} lists")
        except Exception as e:
            logger.warning(f"Failed to load lists cache: {e}")

    def get_tasks(self, task_list_id: str, include_completed: bool = False) -> list[dict]:
        """
        Get all tasks in a list, sorted by manual order.

        Args:
            task_list_id: The task list ID
            include_completed: Whether to include completed tasks

        Returns:
            List of task dicts with 'id', 'title', 'status', sorted by position
        """
        try:
            results = self.service.tasks().list(
                tasklist=task_list_id,
                showCompleted=include_completed,
                showHidden=False,
                maxResults=100
            ).execute()

            tasks = results.get('items', [])

            # Sort by position field to preserve manual ordering
            # Position is a string that sorts lexicographically
            tasks_sorted = sorted(tasks, key=lambda t: t.get('position', ''))

            return [
                {
                    "id": t['id'],
                    "title": t['title'],
                    "status": t.get('status', 'needsAction'),
                    "position": t.get('position', '')
                }
                for t in tasks_sorted
            ]
        except HttpError as e:
            logger.error(f"Failed to get tasks: {e}")
            return []

    def get_tasks_cached(self, task_list_id: str) -> list[dict]:
        """
        Get tasks with cache-first strategy for immediate response (HOT PATH).

        Returns cached tasks immediately if available. Only triggers
        async refresh if cache is stale (> CACHE_FRESH_SECONDS).
        If no cache exists, fetches synchronously (COLD PATH).

        Args:
            task_list_id: The task list ID

        Returns:
            List of task dicts with 'id', 'title', 'status'
        """
        from worker import submit_cache_refresh

        with self._cache_lock:
            cached_entry = self._cache.get(task_list_id)

        if cached_entry and cached_entry.get("tasks"):
            # HOT PATH: Return cached immediately
            # Only refresh if cache is stale to avoid redundant API calls
            is_stale = True
            updated_at = cached_entry.get("updated_at")
            if updated_at is not None:
                try:
                    # Handle both Unix epoch (float) and legacy ISO format (string)
                    if isinstance(updated_at, (int, float)):
                        age = time.time() - updated_at
                    else:
                        # Legacy ISO format - parse it
                        age = (datetime.now(timezone.utc) - datetime.fromisoformat(updated_at)).total_seconds()
                    is_stale = age >= CACHE_FRESH_SECONDS
                except (ValueError, TypeError):
                    pass  # Invalid timestamp, treat as stale

            if is_stale:
                logger.debug(f"Cache HIT (stale) for list {task_list_id}, triggering async refresh")
                submit_cache_refresh(self._refresh_cache, task_list_id)
            else:
                logger.debug(f"Cache HIT (fresh) for list {task_list_id}, skipping refresh")
            return cached_entry["tasks"]

        # COLD PATH: No cache - must fetch synchronously
        logger.info(f"Cache MISS for list {task_list_id}, fetching synchronously")
        tasks = self.get_tasks(task_list_id)
        self._update_cache(task_list_id, tasks)
        return tasks

    def refresh_cache(self, task_list_id: str):
        """Refresh the task cache for a specific list with write-through to disk."""
        for attempt in range(2):
            try:
                tasks = self.get_tasks(task_list_id)
                self.update_cache(task_list_id, tasks)
                logger.debug(f"Cache refreshed for list {task_list_id}: {len(tasks)} tasks")
                return
            except Exception as e:
                if attempt == 0:
                    logger.warning(f"Cache refresh retry for {task_list_id}: {e}")
                    time.sleep(1)
                else:
                    logger.error(f"Failed to refresh cache for {task_list_id}: {e}")

    # Alias for internal use and backward compatibility
    _refresh_cache = refresh_cache

    def update_cache(self, task_list_id: str, tasks: list[dict]):
        """Update cache with write-through to disk."""
        from worker import submit_cache_save

        with self._cache_lock:
            self._cache[task_list_id] = {
                "tasks": tasks,
                "updated_at": time.time()  # Unix epoch for fast comparison
            }
        # Write-through to disk via worker queue
        submit_cache_save(self._save_cache_to_disk)

    # Alias for internal use and backward compatibility
    _update_cache = update_cache

    def get_tasks_snapshot(self) -> dict[str, dict[str, str]]:
        """
        Get a snapshot of all cached tasks for change detection.

        Returns:
            {list_id: {task_id: task_title}} for all cached lists
        """
        with self._cache_lock:
            result = {}
            for list_id, entry in self._cache.items():
                result[list_id] = {
                    t["id"]: t["title"] for t in entry.get("tasks", [])
                }
            return result

    def invalidate_cache(self, task_list_id: str = None):
        """
        Invalidate the task cache (memory and disk).

        Args:
            task_list_id: Specific list to invalidate, or None for all
        """
        from worker import submit_cache_save

        with self._cache_lock:
            if task_list_id:
                self._cache.pop(task_list_id, None)
            else:
                self._cache.clear()
        # Update disk cache via worker queue
        submit_cache_save(self._save_cache_to_disk)
        logger.debug(f"Cache invalidated: {task_list_id or 'all'}")


# Global client instance (can be TasksAPIClient or TodoistAPIClient)
_tasks_client = None


def get_tasks_client(credentials_path: str = None):
    """
    Get the global Tasks API client instance.

    Supports both Google Tasks and Todoist providers via TASK_PROVIDER env var.
    Default is 'google' for backward compatibility.

    Args:
        credentials_path: Path to credentials (only used for Google Tasks)

    Returns:
        TasksAPIClient or TodoistAPIClient depending on TASK_PROVIDER
    """
    global _tasks_client
    if _tasks_client is None:
        provider = os.environ.get("TASK_PROVIDER", "google").lower()

        if provider == "todoist":
            from todoist_api import TodoistAPIClient
            api_token = os.environ.get("TODOIST_API_TOKEN")
            if not api_token:
                raise ValueError(
                    "TODOIST_API_TOKEN environment variable is required when TASK_PROVIDER=todoist"
                )
            _tasks_client = TodoistAPIClient(api_token)
            logger.info("Task Provider: Todoist")
        else:
            if credentials_path is None:
                credentials_path = os.environ.get(
                    "GOOGLE_TASKS_CREDENTIALS",
                    str(Path.home() / ".config" / "task-relay" / "tasks_credentials.json")
                )
            _tasks_client = TasksAPIClient(credentials_path)
            logger.info("Task Provider: Google Tasks")
    return _tasks_client


def get_task_provider() -> str:
    """Get the current task provider name."""
    return os.environ.get("TASK_PROVIDER", "google").lower()
