#!/usr/bin/env python3
"""
Background Worker Queue for Task Relay v3

Single background worker thread to handle all async operations:
- Task cache refresh
- Google Tasks API completion calls
- Disk writes (state, cache)

This avoids race conditions and reduces resource churn on Pi Zero W.
"""

import logging
import os
import queue
import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Optional

logger = logging.getLogger("task-relay")


class JobType(Enum):
    """Types of background jobs."""
    CACHE_REFRESH = "cache_refresh"
    TASK_COMPLETE = "task_complete"
    STATE_SAVE = "state_save"
    CACHE_SAVE = "cache_save"
    LISTS_REFRESH = "lists_refresh"


# Job timeout - kill jobs that take longer than this (prevents queue blocking)
JOB_TIMEOUT_SECONDS = float(os.environ.get("WORKER_JOB_TIMEOUT", "30"))


@dataclass
class Job:
    """A job to be executed by the background worker."""
    job_type: JobType
    func: Callable
    args: tuple = ()
    kwargs: Optional[dict] = None
    priority: int = 0  # Lower = higher priority
    created_at: Optional[float] = None

    def __post_init__(self):
        if self.kwargs is None:
            self.kwargs = {}
        if self.created_at is None:
            self.created_at = time.time()

    def __lt__(self, other):
        """For priority queue ordering."""
        return self.priority < other.priority


class BackgroundWorker:
    """
    Single background worker thread for all async operations.

    Thread-safe job queue with priority support.
    Avoids spawning many threads on resource-constrained Pi Zero W.
    """

    def __init__(self, max_queue_size: int = 100):
        """
        Initialize the background worker.

        Args:
            max_queue_size: Maximum pending jobs before dropping
        """
        self._queue: queue.PriorityQueue = queue.PriorityQueue(maxsize=max_queue_size)
        self._worker_thread: Optional[threading.Thread] = None
        self._running = False
        self._lock = threading.Lock()

        # Metrics
        self._jobs_processed = 0
        self._jobs_failed = 0
        self._jobs_dropped = 0

    def start(self):
        """Start the background worker thread."""
        with self._lock:
            if self._running:
                return

            self._running = True
            self._worker_thread = threading.Thread(
                target=self._worker_loop,
                name="BackgroundWorker",
                daemon=True
            )
            self._worker_thread.start()
            logger.info("Background worker started")

    def stop(self):
        """Stop the background worker thread."""
        with self._lock:
            self._running = False

        # Wait for current job to finish
        if self._worker_thread and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=5.0)
            logger.info("Background worker stopped")

    def submit(
        self,
        job_type: JobType,
        func: Callable,
        *args,
        priority: int = 5,
        **kwargs
    ) -> bool:
        """
        Submit a job to the background worker.

        Args:
            job_type: Type of job for logging/metrics
            func: Function to call
            *args: Positional arguments
            priority: Job priority (0=highest, 10=lowest)
            **kwargs: Keyword arguments

        Returns:
            True if job was queued, False if queue is full
        """
        job = Job(
            job_type=job_type,
            func=func,
            args=args,
            kwargs=kwargs,
            priority=priority
        )

        try:
            self._queue.put_nowait((job.priority, job))
            return True
        except queue.Full:
            self._jobs_dropped += 1
            logger.warning(f"Job queue full, dropping {job_type.value} job")
            return False

    def _worker_loop(self):
        """Main worker loop - processes jobs from queue."""
        while self._running:
            try:
                # Block with timeout to allow checking _running flag
                try:
                    _, job = self._queue.get(timeout=1.0)
                except queue.Empty:
                    continue

                # Execute the job with timing
                job_start = time.time()
                try:
                    job.func(*job.args, **job.kwargs)
                    elapsed = time.time() - job_start
                    self._jobs_processed += 1
                    if elapsed > JOB_TIMEOUT_SECONDS:
                        logger.warning(
                            f"Job {job.job_type.value} took {elapsed:.1f}s "
                            f"(timeout threshold: {JOB_TIMEOUT_SECONDS}s)"
                        )
                    else:
                        logger.debug(f"Completed {job.job_type.value} job in {elapsed:.1f}s")
                except Exception as e:
                    self._jobs_failed += 1
                    logger.error(f"Job {job.job_type.value} failed: {e}")

                self._queue.task_done()

            except Exception as e:
                logger.error(f"Worker loop error: {e}")

    def get_stats(self) -> dict:
        """Get worker statistics."""
        return {
            "running": self._running,
            "queue_size": self._queue.qsize(),
            "jobs_processed": self._jobs_processed,
            "jobs_failed": self._jobs_failed,
            "jobs_dropped": self._jobs_dropped
        }


# Global worker instance
_worker: Optional[BackgroundWorker] = None
_global_lock = threading.Lock()


def get_worker() -> BackgroundWorker:
    """Get the global background worker instance."""
    global _worker
    if _worker is None:
        with _global_lock:
            if _worker is None:
                _worker = BackgroundWorker()
                _worker.start()
    return _worker


def submit_job(
    job_type: JobType,
    func: Callable,
    *args,
    priority: int = 5,
    **kwargs
) -> bool:
    """Convenience function to submit a job to the global worker."""
    return get_worker().submit(job_type, func, *args, priority=priority, **kwargs)


# Convenience functions for common job types
def submit_cache_refresh(func: Callable, *args, **kwargs) -> bool:
    """Submit a cache refresh job (lower priority than task completion)."""
    return submit_job(JobType.CACHE_REFRESH, func, *args, priority=7, **kwargs)


def submit_task_complete(func: Callable, *args, **kwargs) -> bool:
    """Submit a task completion job (high priority — user just completed a task)."""
    return submit_job(JobType.TASK_COMPLETE, func, *args, priority=3, **kwargs)


def submit_state_save(func: Callable, *args, **kwargs) -> bool:
    """Submit a state save job (high priority)."""
    return submit_job(JobType.STATE_SAVE, func, *args, priority=3, **kwargs)


def submit_cache_save(func: Callable, *args, **kwargs) -> bool:
    """Submit a cache save job (medium-low priority)."""
    return submit_job(JobType.CACHE_SAVE, func, *args, priority=6, **kwargs)


def submit_lists_refresh(func: Callable, *args, **kwargs) -> bool:
    """Submit a lists cache refresh job (low priority)."""
    return submit_job(JobType.LISTS_REFRESH, func, *args, priority=8, **kwargs)


# Daily refresh scheduler
_periodic_timer: Optional[threading.Timer] = None
_nightly_reset_timer: Optional[threading.Timer] = None
_nightly_stop_timer: Optional[threading.Timer] = None
_routine_reminder_timer: Optional[threading.Timer] = None
DAILY_REFRESH_HOUR = 0  # 12:00 AM (midnight) — recurring tasks reset here
NIGHTLY_RESET_HOUR = 23  # 11:57 PM — complete Todoist routines before midnight
NIGHTLY_RESET_MINUTE = 57
NIGHTLY_STOP_HOUR = 23  # 11:55 PM — stop any active routine before nightly reset
NIGHTLY_STOP_MINUTE = 55
ROUTINE_REMINDER_HOUR = 18  # 6:00 PM — remind to start routine if not started
ROUTINE_REMINDER_MINUTE = 0


def _seconds_until_next(hour: int, minute: int = 0) -> float:
    """Calculate seconds until next occurrence of given hour:minute."""
    import datetime as _dt
    now = _dt.datetime.now()
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += _dt.timedelta(days=1)
    return (target - now).total_seconds()


def start_daily_refresh(refresh_func: Callable):
    """
    Schedule daily refresh at midnight local time.

    No immediate refresh on boot — startup loads from disk cache.

    Args:
        refresh_func: Function to call (e.g., _do_full_refresh from server.py)
    """
    global _periodic_timer

    def _schedule_next():
        global _periodic_timer
        submit_lists_refresh(refresh_func, silent=True)
        delay = _seconds_until_next(DAILY_REFRESH_HOUR)
        _periodic_timer = threading.Timer(delay, _schedule_next)
        _periodic_timer.daemon = True
        _periodic_timer.start()
        logger.info(f"Daily refresh scheduled in {delay / 3600:.1f} hours")

    delay = _seconds_until_next(DAILY_REFRESH_HOUR, 0)
    _periodic_timer = threading.Timer(delay, _schedule_next)
    _periodic_timer.daemon = True
    _periodic_timer.start()
    logger.info(f"Daily midnight refresh scheduled in {delay / 3600:.1f} hours")


def start_nightly_reset(reset_func: Callable):
    """
    Schedule nightly reset at 11:57 PM local time for Todoist provider.

    This completes all parent tasks due today so recurring tasks reset
    before midnight.

    Args:
        reset_func: Function to call (e.g., complete_due_today_routines)
    """
    global _nightly_reset_timer

    def _schedule_next():
        global _nightly_reset_timer
        try:
            reset_func()
        except Exception as e:
            logger.error(f"Nightly reset failed: {e}")
        delay = _seconds_until_next(NIGHTLY_RESET_HOUR, NIGHTLY_RESET_MINUTE)
        _nightly_reset_timer = threading.Timer(delay, _schedule_next)
        _nightly_reset_timer.daemon = True
        _nightly_reset_timer.start()
        logger.info(f"Nightly reset scheduled in {delay / 3600:.1f} hours")

    delay = _seconds_until_next(NIGHTLY_RESET_HOUR, NIGHTLY_RESET_MINUTE)
    _nightly_reset_timer = threading.Timer(delay, _schedule_next)
    _nightly_reset_timer.daemon = True
    _nightly_reset_timer.start()
    logger.info(f"Nightly reset (11:57 PM) scheduled in {delay / 3600:.1f} hours")


def start_nightly_stop(stop_func: Callable):
    """
    Schedule nightly routine stop at 11:55 PM local time.

    Silently stops any active routine before the nightly reset cycle,
    ensuring no routine is left active at midnight.

    Args:
        stop_func: Function to call (e.g., _silent_stop_routine from server.py)
    """
    global _nightly_stop_timer

    def _schedule_next():
        global _nightly_stop_timer
        try:
            stop_func()
        except Exception as e:
            logger.error(f"Nightly routine stop failed: {e}")
        delay = _seconds_until_next(NIGHTLY_STOP_HOUR, NIGHTLY_STOP_MINUTE)
        _nightly_stop_timer = threading.Timer(delay, _schedule_next)
        _nightly_stop_timer.daemon = True
        _nightly_stop_timer.start()
        logger.info(f"Nightly routine stop scheduled in {delay / 3600:.1f} hours")

    delay = _seconds_until_next(NIGHTLY_STOP_HOUR, NIGHTLY_STOP_MINUTE)
    _nightly_stop_timer = threading.Timer(delay, _schedule_next)
    _nightly_stop_timer.daemon = True
    _nightly_stop_timer.start()
    logger.info(f"Nightly routine stop (11:55 PM) scheduled in {delay / 3600:.1f} hours")


def start_routine_reminder(check_func: Callable):
    """
    Schedule daily 6 PM routine reminder.

    Calls check_func which sends a push notification if no routine
    was started today, then resets the flag for tomorrow.

    Args:
        check_func: Function to call (e.g., NotificationManager.check_routine_started)
    """
    global _routine_reminder_timer

    def _schedule_next():
        global _routine_reminder_timer
        try:
            check_func()
        except Exception as e:
            logger.error(f"Routine reminder check failed: {e}")
        delay = _seconds_until_next(ROUTINE_REMINDER_HOUR, ROUTINE_REMINDER_MINUTE)
        _routine_reminder_timer = threading.Timer(delay, _schedule_next)
        _routine_reminder_timer.daemon = True
        _routine_reminder_timer.start()
        logger.info(f"Routine reminder scheduled in {delay / 3600:.1f} hours")

    delay = _seconds_until_next(ROUTINE_REMINDER_HOUR, ROUTINE_REMINDER_MINUTE)
    _routine_reminder_timer = threading.Timer(delay, _schedule_next)
    _routine_reminder_timer.daemon = True
    _routine_reminder_timer.start()
    logger.info(f"Routine reminder (6 PM) scheduled in {delay / 3600:.1f} hours")
