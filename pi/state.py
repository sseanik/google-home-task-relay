#!/usr/bin/env python3
"""
State Management for Task Relay v3

Manages routine state: which list is active, current task index, etc.
State is kept in RAM for speed with async persistence to disk.
"""

import os
import pickle
import logging
import threading
from pathlib import Path
from typing import Optional
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone

logger = logging.getLogger("task-relay")

# State file locations
DEFAULT_STATE_FILE = Path("/mnt/ramdisk/state.pkl")
FALLBACK_STATE_FILE = Path(__file__).parent / "state.pkl"
DISK_STATE_BACKUP = Path.home() / ".config" / "task-relay" / "state.pkl"


@dataclass
class RoutineState:
    """Represents the current active routine state."""
    list_id: str
    list_name: str
    slug: str
    current_index: int = 0
    tasks: list = field(default_factory=list)

    started_at: Optional[str] = None  # ISO timestamp

    def __post_init__(self):
        if self.started_at is None:
            self.started_at = datetime.now(timezone.utc).isoformat()

    @property
    def current_task_id(self) -> Optional[str]:
        """Get current task ID for recovery."""
        task = self.current_task
        return task["id"] if task else None

    @property
    def current_task(self) -> Optional[dict]:
        """Get the current task."""
        if 0 <= self.current_index < len(self.tasks):
            return self.tasks[self.current_index]
        return None

    @property
    def next_task(self) -> Optional[dict]:
        """Get the next task (or None if at end)."""
        next_idx = self.current_index + 1
        if next_idx < len(self.tasks):
            return self.tasks[next_idx]
        return None

    @property
    def is_complete(self) -> bool:
        """Check if all tasks are done."""
        return self.current_index >= len(self.tasks) - 1

    def advance(self) -> Optional[dict]:
        """
        Move to next task.

        Returns:
            The new current task, or None if routine is complete
        """
        if self.current_index < len(self.tasks) - 1:
            self.current_index += 1
            return self.current_task
        return None

    def skip_current(self) -> dict:
        """
        Skip current task (move it to end of list).

        Returns:
            The new current task
        """
        if len(self.tasks) > 1:
            skipped = self.tasks.pop(self.current_index)
            self.tasks.append(skipped)
            # Adjust index if we were at the end
            if self.current_index >= len(self.tasks):
                self.current_index = 0
        return self.current_task

    def update_tasks(self, fresh_tasks: list[dict]):
        """
        Update task list while preserving current position deterministically.

        Rules for handling reorders/edits/completions:
        1. If current_task_id still exists AND is incomplete: keep it as current
        2. Else: current = first incomplete task in list
        3. This avoids weird jumps when tasks are reordered

        Args:
            fresh_tasks: Fresh task list from API (should only contain incomplete tasks)
        """
        if not fresh_tasks:
            return

        current_id = self.current_task["id"] if self.current_task else None

        # Build ID -> index lookup for fresh tasks
        id_to_index = {t["id"]: i for i, t in enumerate(fresh_tasks)}

        # Determine new position
        if current_id and current_id in id_to_index:
            # Rule 1: Current task still exists - keep it
            new_index = id_to_index[current_id]
            logger.debug(f"Current task {current_id} found at new index {new_index}")
        else:
            # Rule 2: Current task gone (completed/deleted) - start from first
            new_index = 0
            logger.debug(f"Current task {current_id} not found, resetting to index 0")

        self.tasks = fresh_tasks
        self.current_index = new_index

        logger.debug(f"Tasks updated: {len(fresh_tasks)} tasks, current index: {new_index}")

    def to_dict(self) -> dict:
        """Convert to dictionary for JSON serialization."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "RoutineState":
        """Create from dictionary."""
        return cls(**data)


class StateManager:
    """
    Manages routine state with RAM-first, async-persist strategy.

    All reads are from RAM for minimal latency.
    Writes are async to disk via worker queue to avoid blocking.
    State persisted to both ramdisk (fast) and disk (survives reboot).
    """

    def __init__(self, state_file: Path = None):
        """
        Initialize the state manager.

        Args:
            state_file: Path to state persistence file (ramdisk)
        """
        self.state_file = state_file or DEFAULT_STATE_FILE
        if not self.state_file.parent.exists():
            self.state_file = FALLBACK_STATE_FILE

        self._state: Optional[RoutineState] = None
        self._lock = threading.Lock()

        # Load existing state from disk (try ramdisk first, then disk backup)
        self._load_from_disk()

    def _load_from_disk(self):
        """
        Load caches from disk on boot, but DO NOT resume active routine.

        Per design: Pi reboot requires explicit activation.
        This prevents confusion from stale routines resuming unexpectedly.
        """
        # Check if there was a saved state (for logging only)
        for state_path in [self.state_file, DISK_STATE_BACKUP]:
            if state_path.exists():
                try:
                    with open(state_path, 'rb') as f:
                        data = pickle.load(f)
                    if data:
                        old_routine = data.get('list_name', 'unknown')
                        logger.info(
                            f"Found saved state from {state_path}: {old_routine} "
                            f"(NOT resuming - explicit activation required)"
                        )
                        # Delete stale state files
                        try:
                            state_path.unlink()
                        except Exception:
                            pass
                except Exception as e:
                    logger.warning(f"Failed to check state from {state_path}: {e}")

        # Always start with no active routine (explicit activation required)
        self._state = None
        logger.info("Boot: No active routine (explicit activation required)")

    def _save_to_disk(self):
        """Save state atomically (temp + fsync + rename) to prevent corruption."""
        data = self._state.to_dict() if self._state else None

        for state_path in [self.state_file, DISK_STATE_BACKUP]:
            try:
                state_path.parent.mkdir(parents=True, exist_ok=True)
                temp_path = state_path.with_suffix('.tmp')

                # Write to temp file with fsync
                with open(temp_path, 'wb') as f:
                    pickle.dump(data, f, protocol=pickle.HIGHEST_PROTOCOL)
                    f.flush()
                    os.fsync(f.fileno())

                # Atomic rename (POSIX guarantees this is atomic)
                temp_path.rename(state_path)
            except Exception as e:
                logger.warning(f"Failed to save state to {state_path}: {e}")

    def _save_async(self):
        """Save state via background worker queue (non-blocking)."""
        from worker import submit_state_save
        submit_state_save(self._save_to_disk)

    def _delete_state_files_async(self):
        """Delete state files via background worker (non-blocking)."""
        from worker import submit_state_save

        def _delete():
            for state_path in [self.state_file, DISK_STATE_BACKUP]:
                if state_path.exists():
                    try:
                        state_path.unlink()
                    except Exception as e:
                        logger.warning(f"Failed to delete state file {state_path}: {e}")
            logger.info("Routine cleared")

        submit_state_save(_delete)

    @property
    def active(self) -> bool:
        """Check if there's an active routine."""
        return self._state is not None

    @property
    def state(self) -> Optional[RoutineState]:
        """Get the current state."""
        return self._state

    def activate(
        self,
        list_id: str,
        list_name: str,
        slug: str,
        tasks: list[dict]
    ) -> RoutineState:
        """
        Activate a new routine.

        Args:
            list_id: Google Tasks list ID
            list_name: Human-readable list name
            slug: URL-safe slug for the list
            tasks: List of task dicts with 'id' and 'title'

        Returns:
            The new RoutineState
        """
        with self._lock:
            self._state = RoutineState(
                list_id=list_id,
                list_name=list_name,
                slug=slug,
                current_index=0,
                tasks=tasks
            )
            self._save_async()
            logger.info(f"Activated routine: {list_name} ({len(tasks)} tasks)")
            return self._state

    def done(self) -> tuple[dict, Optional[dict], bool]:
        """
        Mark current task as done and advance.

        Returns:
            Tuple of (completed_task, next_task, is_complete)
        """
        with self._lock:
            if not self._state:
                raise ValueError("No active routine")

            completed = self._state.current_task
            is_last = self._state.is_complete

            if is_last:
                # Last task - clear state (inline to avoid deadlock)
                self._state = None
                # Delete state files outside lock via background worker
                self._delete_state_files_async()
                return completed, None, True
            else:
                next_task = self._state.advance()
                self._save_async()
                return completed, next_task, False

    def skip(self) -> tuple[dict, dict]:
        """
        Skip current task.

        Returns:
            Tuple of (skipped_task, new_current_task)
        """
        with self._lock:
            if not self._state:
                raise ValueError("No active routine")

            skipped = self._state.current_task
            new_current = self._state.skip_current()
            self._save_async()
            return skipped, new_current

    def repeat(self) -> dict:
        """
        Get current task for repeating.

        Returns:
            Current task dict
        """
        if not self._state:
            raise ValueError("No active routine")
        return self._state.current_task

    def update_tasks(self, fresh_tasks: list[dict]):
        """
        Update the active routine's task list with fresh data.

        Preserves current position by finding current task ID in new list.
        Used for live refresh to catch user reorders/edits.

        Args:
            fresh_tasks: Fresh task list from Google Tasks API
        """
        with self._lock:
            if not self._state:
                raise ValueError("No active routine")

            self._state.update_tasks(fresh_tasks)
            self._save_async()

    def clear(self):
        """Clear the active routine and delete state files (async, non-blocking)."""
        with self._lock:
            self._state = None
            # Delete state files via background worker (non-blocking)
            self._delete_state_files_async()

    def get_status(self) -> dict:
        """Get current status as dict."""
        if not self._state:
            return {"active": False}

        return {
            "active": True,
            "list_id": self._state.list_id,
            "list_name": self._state.list_name,
            "current_index": self._state.current_index,
            "current_task": self._state.current_task,
            "current_task_id": self._state.current_task_id,
            "next_task": self._state.next_task,
            "total_tasks": len(self._state.tasks),
            "is_complete": self._state.is_complete,
            "started_at": self._state.started_at,
        }


# Global state manager instance
_state_manager: Optional[StateManager] = None


def get_state_manager() -> StateManager:
    """Get the global state manager instance."""
    global _state_manager
    if _state_manager is None:
        _state_manager = StateManager()
    return _state_manager
