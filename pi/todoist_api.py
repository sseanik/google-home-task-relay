#!/usr/bin/env python3
"""
Todoist API Client for Task Relay v3

Handles task management via Todoist API with parent task = routine, subtasks = tasks.
Drop-in replacement for TasksAPIClient with same interface.

Features:
- Write-through disk cache for instant startup after reboot
- Cache-first retrieval with async background refresh
- Auto-complete parent when last subtask is done
- Nightly reset for recurring routines
"""

import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

import requests

from utils import slugify

logger = logging.getLogger("task-relay")

# Default cache file locations
DEFAULT_CACHE_FILE = "/mnt/ramdisk/todoist_tasks_cache.json"
DISK_CACHE_BACKUP = Path.home() / ".config" / "task-relay" / "todoist_tasks_cache.json"
LISTS_CACHE_FILE = Path.home() / ".config" / "task-relay" / "todoist_lists_cache.json"

# Cache freshness threshold
CACHE_FRESH_SECONDS = float(os.environ.get("CACHE_FRESH_SECONDS", "5.0"))

# Todoist API base URL
TODOIST_API_BASE = "https://api.todoist.com/api/v1"


class TodoistAPIClient:
    """
    Todoist API client for managing routines as parent tasks with subtasks.

    Compatible interface with TasksAPIClient for drop-in replacement.
    """

    def __init__(self, api_token: str, cache_file: str = None):
        """
        Initialize the Todoist API client.

        Args:
            api_token: Todoist API token
            cache_file: Path to cache file (default: ramdisk with disk backup)
        """
        self.api_token = api_token
        self._session = requests.Session()
        self._session.headers.update({
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
            "Connection": "keep-alive"
        })
        # Enable connection pooling for faster subsequent requests
        adapter = requests.adapters.HTTPAdapter(
            pool_connections=2,
            pool_maxsize=2,
            max_retries=0  # We handle retries manually
        )
        self._session.mount("https://", adapter)
        self._lock = threading.Lock()

        # Cache file paths
        self._cache_file = Path(cache_file) if cache_file else Path(DEFAULT_CACHE_FILE)
        self._cache_backup = DISK_CACHE_BACKUP
        self._lists_cache_file = LISTS_CACHE_FILE

        # Task cache: list_id (parent task id) -> {"tasks": [...], "updated_at": timestamp}
        self._cache: dict[str, dict] = {}
        self._cache_lock = threading.Lock()

        # Lists cache: list_id -> {"name": "...", "slug": "..."}
        self._lists_cache: dict[str, dict] = {}
        self._lists_cache_lock = threading.Lock()

        # Load cache from disk on startup
        self._load_cache_from_disk()
        self._load_lists_cache_from_disk()

        # If lists exist but tasks don't, pre-fetch tasks in background
        if self._lists_cache and not self._cache:
            self._prefetch_all_tasks()

    def _api_request(self, method: str, endpoint: str, **kwargs) -> Optional[dict | list]:
        """Make an API request with retry logic.

        For GET requests returning paginated results, automatically unwraps
        the 'results' key from the v1 API response envelope.
        """
        url = f"{TODOIST_API_BASE}/{endpoint}"
        for attempt in range(2):
            try:
                response = self._session.request(method, url, timeout=5, **kwargs)
                response.raise_for_status()
                if response.status_code == 204:
                    return {}
                data = response.json()
                # v1 API wraps GET results in {"results": [...], "next_cursor": ...}
                if isinstance(data, dict) and "results" in data:
                    return data["results"]
                return data
            except requests.exceptions.HTTPError as e:
                if attempt == 0 and e.response.status_code in (429, 500, 503):
                    delay = 1 * (2 ** attempt)  # Exponential backoff: 1s, 2s
                    logger.warning(f"Todoist API error (retrying in {delay}s): {e}")
                    time.sleep(delay)
                    continue
                logger.error(f"Todoist API error: {e}")
                return None
            except requests.exceptions.RequestException as e:
                if attempt == 0:
                    delay = 1 * (2 ** attempt)  # Exponential backoff: 1s, 2s
                    logger.warning(f"Todoist request failed (retrying in {delay}s): {e}")
                    time.sleep(delay)
                    continue
                logger.error(f"Todoist request failed: {e}")
                return None
        return None

    def _sync_command(self, command_type: str, args: dict) -> Optional[dict]:
        """Execute a single Todoist Sync API command with retry logic."""
        command = {
            "type": command_type,
            "uuid": str(uuid.uuid4()),
            "args": args
        }
        url = "https://api.todoist.com/api/v1/sync"
        payload = {"commands": json.dumps([command])}
        # Sync API expects form-encoded data, not JSON
        headers = {"Content-Type": "application/x-www-form-urlencoded"}

        for attempt in range(2):
            try:
                response = self._session.post(url, data=payload, headers=headers, timeout=10)
                response.raise_for_status()
                result = response.json()
                sync_status = result.get("sync_status", {})
                cmd_status = sync_status.get(command["uuid"])
                if cmd_status == "ok":
                    logger.debug(f"Sync API {command_type}: ok (args={args})")
                    return result
                else:
                    logger.warning(f"Sync API {command_type}: unexpected status {cmd_status} (args={args})")
                    return result
            except requests.exceptions.HTTPError as e:
                if attempt == 0 and e.response.status_code in (429, 500, 503):
                    delay = 1 * (2 ** attempt)
                    logger.warning(f"Sync API error (retrying in {delay}s): {e}")
                    time.sleep(delay)
                    continue
                logger.error(f"Sync API error: {e}")
                return None
            except requests.exceptions.RequestException as e:
                if attempt == 0:
                    delay = 1 * (2 ** attempt)
                    logger.warning(f"Sync API request failed (retrying in {delay}s): {e}")
                    time.sleep(delay)
                    continue
                logger.error(f"Sync API request failed: {e}")
                return None
        return None

    def _sync_batch_commands(self, commands_list: list[tuple[str, dict]]) -> Optional[dict]:
        """Execute multiple Sync API commands in a single request."""
        if not commands_list:
            return {}
        commands = [
            {"type": cmd_type, "uuid": str(uuid.uuid4()), "args": args}
            for cmd_type, args in commands_list
        ]
        url = "https://api.todoist.com/api/v1/sync"
        payload = {"commands": json.dumps(commands)}
        headers = {"Content-Type": "application/x-www-form-urlencoded"}

        for attempt in range(2):
            try:
                response = self._session.post(url, data=payload, headers=headers, timeout=10)
                response.raise_for_status()
                result = response.json()
                sync_status = result.get("sync_status", {})
                ok_count = sum(1 for s in sync_status.values() if s == "ok")
                logger.debug(f"Sync API batch: {ok_count}/{len(commands)} ok")
                return result
            except requests.exceptions.HTTPError as e:
                if attempt == 0 and e.response.status_code in (429, 500, 503):
                    delay = 1 * (2 ** attempt)
                    logger.warning(f"Sync API batch error (retrying in {delay}s): {e}")
                    time.sleep(delay)
                    continue
                logger.error(f"Sync API batch error: {e}")
                return None
            except requests.exceptions.RequestException as e:
                if attempt == 0:
                    delay = 1 * (2 ** attempt)
                    logger.warning(f"Sync API batch request failed (retrying in {delay}s): {e}")
                    time.sleep(delay)
                    continue
                logger.error(f"Sync API batch request failed: {e}")
                return None
        return None

    def _sync_complete_item(self, task_id: str) -> Optional[dict]:
        """Complete a task via Sync API (marks checked but keeps in items list)."""
        return self._sync_command("item_complete", {"id": task_id})

    def _sync_complete_recurring(self, task_id: str) -> Optional[dict]:
        """Complete a recurring parent task with subtask reset via Sync API."""
        result = self._sync_command("item_update_date_complete", {"id": task_id, "reset_subtasks": 1})
        if result is not None:
            logger.info(f"Sync API: recurring task {task_id} completed with subtask reset")
        return result

    def _load_cache_from_disk(self):
        """Load task cache from disk on startup."""
        for cache_path in [self._cache_file, self._cache_backup]:
            try:
                if cache_path.exists():
                    with open(cache_path, 'r') as f:
                        data = json.load(f)
                    with self._cache_lock:
                        self._cache = data
                    logger.info(f"Loaded Todoist task cache from {cache_path}: {len(data)} lists")
                    return
            except Exception as e:
                logger.warning(f"Failed to load cache from {cache_path}: {e}")
        logger.info("No existing Todoist task cache found, starting fresh")

    def _save_cache_to_disk(self):
        """Write-through cache persistence."""
        with self._cache_lock:
            data = self._cache.copy()

        for cache_path in [self._cache_file, self._cache_backup]:
            try:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                with open(cache_path, 'w') as f:
                    json.dump(data, f)
            except Exception as e:
                logger.warning(f"Failed to save cache to {cache_path}: {e}")

    def _load_lists_cache_from_disk(self):
        """Load lists cache from disk on startup."""
        try:
            if self._lists_cache_file.exists():
                with open(self._lists_cache_file, 'r') as f:
                    data = json.load(f)
                with self._lists_cache_lock:
                    self._lists_cache = data
                logger.info(f"Loaded Todoist lists cache from disk: {len(data)} lists")
        except Exception as e:
            logger.warning(f"Failed to load lists cache: {e}")

    def _prefetch_all_tasks(self):
        """Pre-fetch tasks for all cached lists in background."""
        from worker import submit_cache_refresh

        def _do_prefetch():
            with self._lists_cache_lock:
                list_ids = list(self._lists_cache.keys())

            logger.info(f"Todoist: pre-fetching tasks for {len(list_ids)} lists")
            for list_id in list_ids:
                try:
                    tasks = self.get_tasks(list_id)
                    self._update_cache(list_id, tasks)
                except Exception as e:
                    logger.warning(f"Todoist prefetch failed for {list_id}: {e}")
            logger.info("Todoist: pre-fetch complete")

        submit_cache_refresh(_do_prefetch)

    def _save_lists_cache_to_disk(self):
        """Persist lists cache to disk."""
        from worker import submit_cache_save

        def _save():
            with self._lists_cache_lock:
                data = self._lists_cache.copy()
            try:
                self._lists_cache_file.parent.mkdir(parents=True, exist_ok=True)
                with open(self._lists_cache_file, 'w') as f:
                    json.dump(data, f)
            except Exception as e:
                logger.warning(f"Failed to save lists cache: {e}")

        submit_cache_save(_save)

    def get_task_lists(self) -> list[dict]:
        """
        Get all parent tasks (routines) from Todoist Inbox.

        Returns:
            List of task list dicts with 'id' and 'title'
        """
        # Get all tasks without a parent (these are parent/routine tasks)
        tasks = self._api_request("GET", "tasks")
        if tasks is None:
            return []

        # Filter to only parent tasks (no parent_id) and sort by order
        parent_tasks = [t for t in tasks if t.get("parent_id") is None]
        parent_tasks.sort(key=lambda t: t.get("child_order", 0))

        return [{"id": t["id"], "title": t["content"]} for t in parent_tasks]

    def get_cached_lists(self) -> list[dict]:
        """
        Get all lists from cache (no API call).

        Returns list of {id, title} for SYNC toggle generation.
        """
        with self._lists_cache_lock:
            return [
                {"id": list_id, "title": entry.get("name", "")}
                for list_id, entry in self._lists_cache.items()
                if entry.get("name")
            ]

    def get_list_info(self, list_id: str) -> Optional[dict]:
        """
        Get info for a specific list (parent task) from cache.

        Args:
            list_id: The parent task ID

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
        Refresh the lists cache from Todoist API.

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
            logger.info(f"Todoist lists cache refreshed: {len(lists)} lists")
            self._save_lists_cache_to_disk()
        except Exception as e:
            logger.error(f"Failed to refresh Todoist lists cache: {e}")

    def get_tasks(self, task_list_id: str, include_completed: bool = False) -> list[dict]:
        """
        Get all subtasks of a parent task, sorted by order.

        Args:
            task_list_id: The parent task ID (routine)
            include_completed: Whether to include completed tasks (not supported by Todoist REST API)

        Returns:
            List of task dicts with 'id', 'title', 'status'
        """
        # Get subtasks of this parent
        tasks = self._api_request("GET", "tasks", params={"parent_id": task_list_id})
        if tasks is None:
            return []

        # Sort by order
        tasks.sort(key=lambda t: t.get("child_order", 0))

        return [
            {
                "id": t["id"],
                "title": t["content"],
                "status": "needsAction",  # Todoist REST API only returns active tasks
                "position": str(t.get("child_order", 0)),
                "labels": t.get("labels", [])
            }
            for t in tasks
        ]

    def get_tasks_cached(self, task_list_id: str) -> list[dict]:
        """
        Get tasks with cache-first strategy.

        Returns cached tasks immediately if available. Only triggers
        async refresh if cache is stale.
        """
        from worker import submit_cache_refresh

        with self._cache_lock:
            cached_entry = self._cache.get(task_list_id)

        if cached_entry and cached_entry.get("tasks"):
            is_stale = True
            updated_at = cached_entry.get("updated_at")
            if updated_at is not None:
                try:
                    if isinstance(updated_at, (int, float)):
                        age = time.time() - updated_at
                    else:
                        from datetime import datetime, timezone
                        age = (datetime.now(timezone.utc) - datetime.fromisoformat(updated_at)).total_seconds()
                    is_stale = age >= CACHE_FRESH_SECONDS
                except (ValueError, TypeError):
                    pass

            if is_stale:
                logger.debug(f"Todoist cache HIT (stale) for list {task_list_id}, triggering async refresh")
                submit_cache_refresh(self._refresh_cache, task_list_id)
            else:
                logger.debug(f"Todoist cache HIT (fresh) for list {task_list_id}, skipping refresh")
            return cached_entry["tasks"]

        # Cold path - fetch synchronously
        logger.info(f"Todoist cache MISS for list {task_list_id}, fetching synchronously")
        tasks = self.get_tasks(task_list_id)
        self._update_cache(task_list_id, tasks)
        return tasks

    def complete_task(self, list_id: str, task_id: str, is_last: bool = False) -> dict:
        """
        Mark a subtask as completed.

        Auto-completes the parent when is_last=True (determined by state manager).

        Args:
            list_id: The parent task ID (routine)
            task_id: The subtask ID
            is_last: Whether this is the last subtask (skip API check)

        Returns:
            dict with 'success' and optional 'error'
        """
        # Complete the subtask via Sync API (keeps item in list for reset_subtasks)
        result = self._sync_complete_item(task_id)
        if result is None:
            return {"success": False, "error": "Failed to complete task"}

        logger.info(f"Todoist task completed: {task_id}")

        # Auto-complete parent when last subtask is done (state-driven, no GET needed)
        if is_last:
            parent_result = self._sync_complete_recurring(list_id)
            if parent_result is not None:
                logger.info(f"Todoist parent task auto-completed (subtasks will reset): {list_id}")
            else:
                logger.warning(f"Failed to auto-complete parent task: {list_id}")

        return {"success": True}

    def complete_task_async(self, task_list_id: str, task_id: str, is_last: bool = False):
        """
        Mark a task as completed via background worker queue.

        Fire and forget - uses worker queue to avoid spawning threads.
        """
        from worker import submit_task_complete

        def _complete():
            result = self.complete_task(task_list_id, task_id, is_last=is_last)
            if not result["success"]:
                logger.error(f"Background task completion failed: {result.get('error')}")

        submit_task_complete(_complete)

    def refresh_cache(self, task_list_id: str):
        """Refresh the task cache for a specific list."""
        for attempt in range(2):
            try:
                tasks = self.get_tasks(task_list_id)
                self.update_cache(task_list_id, tasks)
                logger.debug(f"Todoist cache refreshed for list {task_list_id}: {len(tasks)} tasks")
                return
            except Exception as e:
                if attempt == 0:
                    logger.warning(f"Todoist cache refresh retry for {task_list_id}: {e}")
                    time.sleep(1)
                else:
                    logger.error(f"Failed to refresh Todoist cache for {task_list_id}: {e}")

    _refresh_cache = refresh_cache

    def update_cache(self, task_list_id: str, tasks: list[dict]):
        """Update cache with write-through to disk."""
        from worker import submit_cache_save

        with self._cache_lock:
            self._cache[task_list_id] = {
                "tasks": tasks,
                "updated_at": time.time()
            }
        submit_cache_save(self._save_cache_to_disk)

    _update_cache = update_cache

    def invalidate_cache(self, task_list_id: str = None):
        """
        Invalidate the task cache.

        Args:
            task_list_id: Specific list to invalidate, or None for all
        """
        from worker import submit_cache_save

        with self._cache_lock:
            if task_list_id:
                self._cache.pop(task_list_id, None)
            else:
                self._cache.clear()
        submit_cache_save(self._save_cache_to_disk)
        logger.debug(f"Todoist cache invalidated: {task_list_id or 'all'}")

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

    def complete_due_today_routines(self):
        """
        Complete all parent tasks due today (for nightly reset).

        Called at 11:50 PM to ensure recurring routines reset.
        For each parent task due today:
        1. Complete all remaining subtasks
        2. Complete the parent task
        Todoist's recurring task system recreates them for the next occurrence.
        """
        from datetime import date

        today_str = date.today().isoformat()
        logger.info(f"Todoist nightly reset: checking for routines due {today_str}")

        # Get all parent tasks (no parent_id)
        tasks = self._api_request("GET", "tasks")
        if tasks is None:
            logger.error("Todoist nightly reset: failed to get tasks")
            return

        parent_tasks = [t for t in tasks if t.get("parent_id") is None]
        completed_count = 0

        for parent in parent_tasks:
            due = parent.get("due")
            if not due:
                continue

            due_date = due.get("date", "")
            is_recurring = due.get("is_recurring", False)

            # Only process if due today (or overdue) and is a recurring task
            if not is_recurring:
                continue
            if due_date > today_str:
                continue

            parent_id = parent["id"]
            parent_name = parent["content"]
            logger.info(f"Todoist nightly reset: completing '{parent_name}' (due: {due_date})")

            # Complete all remaining subtasks in a single batch Sync API call
            subtasks = self._api_request("GET", "tasks", params={"parent_id": parent_id})
            if subtasks:
                batch = [("item_complete", {"id": s["id"]}) for s in subtasks]
                self._sync_batch_commands(batch)
                logger.debug(f"  Batch-completed {len(subtasks)} subtasks")

            # Complete the recurring parent (with subtask reset)
            result = self._sync_complete_recurring(parent_id)
            if result is not None:
                completed_count += 1
                logger.info(f"  Parent task completed (subtasks will reset for next occurrence)")
            else:
                logger.warning(f"  Failed to complete parent task: {parent_name}")

        logger.info(f"Todoist nightly reset: completed {completed_count} routines")

        # Invalidate caches so next activation gets fresh tasks
        self.invalidate_cache()
        self.refresh_lists_cache()
