"""
TTS Cast Module — Google Cloud TTS → Chromecast direct audio playback.

Three classes:
  TTSCache          — Filesystem cache with LRU eviction
  ChromecastManager — Persistent connection with lazy reconnect
  TTSCaster         — Orchestrator (synthesize + cast)

Usage:
  from tts_cast import get_tts_caster
  caster = get_tts_caster()
  result = caster.cast_message("Hello world")
"""

import hashlib
import json
import logging
import os
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional
from xml.sax.saxutils import escape as xml_escape

logger = logging.getLogger("task-relay")

# =============================================================================
# CONFIGURATION
# =============================================================================

CONFIG_DIR = Path.home() / ".config" / "task-relay"
RAMDISK_CACHE = Path("/mnt/ramdisk/tts_cache")
FALLBACK_CACHE = CONFIG_DIR / "tts_cache"

TTS_LANGUAGE_CODE = os.environ.get("TTS_LANGUAGE_CODE", "en-AU")
TTS_VOICE_NAME = os.environ.get("TTS_VOICE_NAME", "en-AU-Chirp3-HD-Leda")
TTS_SPEAKING_RATE = float(os.environ.get("TTS_SPEAKING_RATE", "1.0"))

# Trailing silence after TTS speech (keeps title visible on Nest Hub)
# Set to 0 to disable. Uses SSML breaks (max 10s each, can chain multiple)
TTS_TRAILING_SILENCE = float(os.environ.get("TTS_TRAILING_SILENCE", "10.0"))

# Leading silence before TTS speech (prevents muffled start on Chromecast)
# Chromecast needs time to initialize audio; without this, first syllables get cut off
TTS_LEADING_SILENCE = float(os.environ.get("TTS_LEADING_SILENCE", "0.3"))

# Chromecast device for audio - defaults to 'Broadcast Speakers' for speaker group
CHROMECAST_DEVICE = os.environ.get("CHROMECAST_DEVICE", os.environ.get("BROADCAST_ROOM", "Broadcast Speakers"))

# Direct IP connection to Chromecast (optional - avoids mDNS discovery/conflicts)
CHROMECAST_IP = os.environ.get("CHROMECAST_IP", "")

# Fallback device IP if primary device/group fails (e.g., Nest Hub)
CHROMECAST_FALLBACK_IP = os.environ.get("CHROMECAST_FALLBACK_IP", "")

# Connection timeout for Chromecast (seconds) - fail fast if device unreachable
CHROMECAST_CONNECT_TIMEOUT = float(os.environ.get("CHROMECAST_CONNECT_TIMEOUT", "5"))

# Server's own address for Chromecast to fetch audio from
LOCAL_IP = os.environ.get("LOCAL_HOME_PI_HOST", "127.0.0.1")
SERVER_PORT = int(os.environ.get("LOCAL_HOME_PI_PORT", "5000"))

MAX_CACHE_FILES = 150  # Balanced for Pi Zero (TTS files are small ~15KB each)
CHROMECAST_REDISCOVERY_COOLDOWN = 30  # seconds

# Voice fallback: switch to Neural2 when Chirp 3 HD free tier is exhausted
# Google's free tiers are per-SKU (separate limits) and reset monthly
TTS_VOICE_FALLBACK = os.environ.get("TTS_VOICE_FALLBACK", "en-AU-Neural2-A")
TTS_FREE_TIER_LIMIT = int(os.environ.get("TTS_FREE_TIER_LIMIT", "900000"))  # 900K buffer under 1M

# Static phrases pre-cached on startup (one TTS API call each, then cached forever)
STATIC_PHRASES = [
    "Activated. First task is",
    "Next task is",
    "Skipped. Next task is",
    "The task is",
    "stopped.",
    "completed!",
    "is still active. Say stop first.",
    "Refreshed Task Lists.",
    "No routine active",
]


# =============================================================================
# TTSCache
# =============================================================================

class TTSCache:
    """Filesystem cache with LRU eviction for TTS audio files."""

    def __init__(self):
        # Prefer ramdisk, fall back to config dir
        if RAMDISK_CACHE.parent.exists() and os.access(str(RAMDISK_CACHE.parent), os.W_OK):
            self.cache_dir = RAMDISK_CACHE
        else:
            self.cache_dir = FALLBACK_CACHE

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.cache_dir / "manifest.json"
        self._lock = threading.Lock()
        self._manifest = self._load_manifest()
        logger.info(f"TTS cache dir: {self.cache_dir} ({len(self._manifest)} entries)")

    @staticmethod
    def _hash_message(message: str) -> str:
        """SHA-256 hash (16 hex chars) of normalized message."""
        normalized = message.strip().lower()
        return hashlib.sha256(normalized.encode()).hexdigest()[:16]

    @staticmethod
    def _url_for_hash(h: str) -> str:
        """Build serving URL for a given hash."""
        return f"http://{LOCAL_IP}:{SERVER_PORT}/tts/{h}.mp3"

    def _load_manifest(self) -> dict:
        """Load LRU manifest: {hash: last_access_time}."""
        if self.manifest_path.exists():
            try:
                with open(self.manifest_path, "r") as f:
                    return json.load(f)
            except (json.JSONDecodeError, OSError):
                pass
        return {}

    def _save_manifest(self):
        """Save manifest atomically."""
        tmp = self.manifest_path.with_suffix(".tmp")
        with open(tmp, "w") as f:
            json.dump(self._manifest, f)
        tmp.rename(self.manifest_path)

    def _evict(self):
        """Evict oldest entries if over limit."""
        while len(self._manifest) > MAX_CACHE_FILES:
            oldest = min(self._manifest, key=self._manifest.get)
            path = self.cache_dir / f"{oldest}.mp3"
            path.unlink(missing_ok=True)
            del self._manifest[oldest]

    def lookup(self, message: str) -> tuple[str, Optional[str]]:
        """
        Check cache for message.

        Returns (hash, url) if cached, (hash, None) if not.
        Always returns the hash so callers can avoid recomputing it.
        """
        h = self._hash_message(message)
        path = self.cache_dir / f"{h}.mp3"
        if path.exists():
            # Update LRU timestamp in memory only (no disk I/O on reads)
            with self._lock:
                self._manifest[h] = time.time()
            return h, self._url_for_hash(h)
        return h, None

    def put(self, h: str, audio_bytes: bytes) -> str:
        """
        Store audio bytes by pre-computed hash. Returns serving URL.

        Atomic write (temp file + rename) to avoid partial reads.
        Manifest is persisted here (the only write-path).
        """
        path = self.cache_dir / f"{h}.mp3"

        # Atomic: write temp, rename
        fd, tmp_path = tempfile.mkstemp(dir=str(self.cache_dir), suffix=".tmp")
        fd_closed = False
        try:
            os.write(fd, audio_bytes)
            os.close(fd)
            fd_closed = True
            Path(tmp_path).rename(path)
        except Exception:
            if not fd_closed:
                os.close(fd)
            Path(tmp_path).unlink(missing_ok=True)
            raise

        with self._lock:
            self._manifest[h] = time.time()
            self._evict()
            self._save_manifest()

        return self._url_for_hash(h)

    def get_path_for_hash(self, filename: str) -> Optional[Path]:
        """Return path for a cache filename (e.g., 'abc123.mp3')."""
        path = self.cache_dir / filename
        if path.exists() and path.parent == self.cache_dir:
            return path
        return None

    def read_bytes(self, h: str) -> Optional[bytes]:
        """Read cached MP3 bytes by hash."""
        path = self.cache_dir / f"{h}.mp3"
        if path.exists():
            return path.read_bytes()
        return None

    @staticmethod
    def composite_hash(segment_hashes: list[str]) -> str:
        """Compute cache key for a composite of segments."""
        combined = ":".join(segment_hashes)
        return hashlib.sha256(combined.encode()).hexdigest()[:16]

    def lookup_by_hash(self, h: str) -> Optional[str]:
        """Check cache by hash directly. Returns URL or None."""
        path = self.cache_dir / f"{h}.mp3"
        if path.exists():
            with self._lock:
                self._manifest[h] = time.time()
            return self._url_for_hash(h)
        return None

    def invalidate_message(self, message: str):
        """Remove a specific message from cache."""
        h = self._hash_message(message)
        path = self.cache_dir / f"{h}.mp3"
        with self._lock:
            if h in self._manifest:
                del self._manifest[h]
                path.unlink(missing_ok=True)
                self._save_manifest()
                logger.debug(f"TTS cache invalidated: {message[:40]}")


# =============================================================================
# ChromecastManager
# =============================================================================

class ChromecastManager:
    """Persistent Chromecast connection with lazy reconnect."""

    def __init__(self, device_name: str = None, device_ip: str = None, fallback_ip: str = None):
        self._cast = None
        self._browser = None
        self._lock = threading.Lock()
        self._last_discovery: float = 0
        self._device_name = device_name or CHROMECAST_DEVICE
        self._device_ip = device_ip or CHROMECAST_IP  # Configured IP (if any)
        self._fallback_ip = fallback_ip or CHROMECAST_FALLBACK_IP  # Fallback device IP
        self._discovered_ip = None  # IP discovered via mDNS (saved for reconnects)
        self._using_fallback = False  # Track if we're on fallback device
        self._keepalive_active = False  # Keepalive thread running
        self._keepalive_thread = None
        self._keepalive_stop = threading.Event()
        self._ip_cache_file = CONFIG_DIR / "chromecast_ip.json"
        self._load_cached_ip()

    def _load_cached_ip(self):
        """Load previously discovered IP from disk cache."""
        if self._ip_cache_file.exists():
            try:
                with open(self._ip_cache_file, "r") as f:
                    data = json.load(f)
                # Only use cached IP if device name matches
                if data.get("name") == self._device_name:
                    self._discovered_ip = data.get("ip")
                    logger.info(f"Chromecast IP loaded from cache: {self._discovered_ip}")
            except (json.JSONDecodeError, OSError) as e:
                logger.debug(f"Could not load cached Chromecast IP: {e}")

    def _save_cached_ip(self, ip: str):
        """Persist discovered IP to disk for faster startup."""
        try:
            with open(self._ip_cache_file, "w") as f:
                json.dump({"ip": ip, "name": self._device_name}, f)
            logger.debug(f"Chromecast IP saved to cache: {ip}")
        except OSError as e:
            logger.warning(f"Could not save Chromecast IP cache: {e}")

    def _cleanup_cast(self):
        """Safely disconnect and clean up the current cast connection."""
        with self._lock:
            if self._cast:
                try:
                    self._cast.disconnect(timeout=2)
                except Exception:
                    pass  # Ignore disconnect errors
                self._cast = None
            if self._browser:
                try:
                    self._browser.stop_discovery()
                except Exception:
                    pass
                self._browser = None

    def connect(self, timeout: float = None) -> bool:
        """Connect to Chromecast by IP (preferred) or discover by name."""
        if timeout is None:
            timeout = CHROMECAST_CONNECT_TIMEOUT
        import pychromecast
        from pychromecast.models import CastInfo, HostServiceInfo
        from uuid import UUID

        with self._lock:
            now = time.time()
            if now - self._last_discovery < CHROMECAST_REDISCOVERY_COOLDOWN and self._cast is None:
                logger.debug("Chromecast discovery on cooldown")
                return False

            self._last_discovery = now

        # Clean up any existing connection first
        self._cleanup_cast()

        # Use configured IP, or previously discovered IP
        ip_to_use = self._device_ip or self._discovered_ip

        # Direct IP connection (no mDNS, no conflict with avahi)
        if ip_to_use:
            logger.info(f"Chromecast: connecting to IP {ip_to_use}...")
            try:
                # pychromecast API requires CastInfo with HostServiceInfo for IP-based connection
                # UUID can be a placeholder - device responds regardless
                host_service = HostServiceInfo(ip_to_use, 8009)
                cast_info = CastInfo(
                    services={host_service},
                    uuid=UUID("00000000-0000-0000-0000-000000000000"),
                    model_name="Google Cast",
                    friendly_name=self._device_name,
                    host=ip_to_use,
                    port=8009,
                    cast_type="cast",
                    manufacturer="Google Inc."
                )
                cast = pychromecast.get_chromecast_from_cast_info(cast_info, zconf=None)
                cast.wait(timeout=timeout)

                with self._lock:
                    self._cast = cast

                logger.info(f"Chromecast connected via IP: {cast.name}")
                return True

            except Exception as e:
                logger.warning(f"Chromecast IP connect failed: {e}, will try mDNS discovery")
                # Clear discovered IP so we do fresh discovery
                self._discovered_ip = None

        # mDNS discovery by name
        logger.info(f"Chromecast: discovering '{self._device_name}'...")
        try:
            chromecasts, browser = pychromecast.get_listed_chromecasts(
                friendly_names=[self._device_name]
            )
            if not chromecasts:
                browser.stop_discovery()
                logger.warning(f"Chromecast '{self._device_name}' not found")
                # Try fallback device if available
                if self._fallback_ip:
                    return self._connect_fallback(timeout)
                return False

            cast = chromecasts[0]
            cast.wait(timeout=timeout)

            # Save the discovered IP for future reconnects (avoids mDNS next time)
            if hasattr(cast, 'cast_info') and cast.cast_info.host:
                self._discovered_ip = cast.cast_info.host
                self._save_cached_ip(cast.cast_info.host)
                logger.info(f"Chromecast IP saved for reconnects: {self._discovered_ip}")

            # Stop the browser immediately - we have the connection now
            # This releases the mDNS port and avoids conflict with avahi
            browser.stop_discovery()

            with self._lock:
                self._cast = cast
                self._browser = None
                self._using_fallback = False

            logger.info(f"Chromecast connected: {cast.name}")
            return True

        except Exception as e:
            logger.error(f"Chromecast connect failed: {e}")
            # Try fallback device if available
            if self._fallback_ip:
                return self._connect_fallback(timeout)
            return False

    def _connect_fallback(self, timeout: float = 10) -> bool:
        """Connect to fallback device by IP."""
        import pychromecast
        from pychromecast.models import CastInfo, HostServiceInfo
        from uuid import UUID

        logger.info(f"Chromecast: trying fallback device at {self._fallback_ip}...")
        try:
            # pychromecast API requires CastInfo with HostServiceInfo for IP-based connection
            host_service = HostServiceInfo(self._fallback_ip, 8009)
            cast_info = CastInfo(
                services={host_service},
                uuid=UUID("00000000-0000-0000-0000-000000000000"),
                model_name="Google Cast",
                friendly_name="Fallback Device",
                host=self._fallback_ip,
                port=8009,
                cast_type="cast",
                manufacturer="Google Inc."
            )
            cast = pychromecast.get_chromecast_from_cast_info(cast_info, zconf=None)
            cast.wait(timeout=timeout)

            with self._lock:
                self._cast = cast
                self._using_fallback = True

            logger.info(f"Chromecast fallback connected: {cast.name}")
            return True

        except Exception as e:
            logger.error(f"Chromecast fallback connect failed: {e}")
            return False

    def _ensure_connected(self) -> bool:
        """Ensure Chromecast connection is healthy before casting."""
        cast = self._cast
        if cast is None:
            return self.connect()
        try:
            _ = cast.status  # Accesses cached status — triggers heartbeat check
            return True
        except Exception:
            logger.warning("Chromecast: stale connection detected, reconnecting")
            self._cleanup_cast()
            return self.connect()

    def cast_url(self, url: str, content_type: str = "audio/mpeg", title: str = None, fast: bool = False) -> bool:
        """Cast a media URL to the Chromecast. Reconnects if needed.

        Fire-and-forget: sends the play command without waiting for playback
        confirmation. The Chromecast fetches the media from the Pi's endpoints
        independently.

        Uses stream_type="NONE" for images (required for display),
        and "BUFFERED" for audio/video.

        If fast=True, skips title/metadata for faster audio-only playback
        (no Default Media Receiver UI initialization).
        """
        if not self._ensure_connected():
            return False
        cast = self._cast

        # Images require stream_type="NONE", audio/video use "BUFFERED"
        is_image = content_type.startswith("image/")
        stream_type = "NONE" if is_image else "BUFFERED"

        # Fast mode: skip metadata for audio-only (faster, no UI)
        if fast and not is_image:
            title = None
            metadata = None
        elif is_image:
            # For images, add photo metadata so Chromecast displays properly
            metadata = {
                'metadataType': 4,  # METADATA_TYPE_PHOTO
                'title': title or 'Task',
            }
        elif title:
            # For audio with title, add metadata so Nest Hub displays the title
            metadata = {
                'metadataType': 0,  # METADATA_TYPE_GENERIC
                'title': title,
            }
        else:
            metadata = None

        try:
            mc = cast.media_controller
            mc.play_media(
                url,
                content_type,
                stream_type=stream_type,
                title=title,
                metadata=metadata,
                autoplay=True,
            )
            # For images, wait for the command to be processed
            if is_image:
                mc.block_until_active(timeout=5)
            logger.info(f"Chromecast: playing {url} (stream_type={stream_type}, fast={fast})")
            return True

        except Exception as e:
            logger.warning(f"Chromecast error ({type(e).__name__}), reconnecting: {e}")
            # Clean up the broken connection and try fresh
            self._cleanup_cast()
            if self.connect():
                try:
                    mc = self._cast.media_controller
                    mc.play_media(
                        url,
                        content_type,
                        stream_type=stream_type,
                        title=title,
                        metadata=metadata,
                        autoplay=True,
                    )
                    if is_image:
                        mc.block_until_active(timeout=5)
                    return True
                except Exception as e2:
                    logger.error(f"Chromecast retry failed: {e2}")
            return False

    @property
    def device_name(self) -> str:
        """Return the configured Chromecast device name."""
        return self._device_name

    def pre_warm(self):
        """Pre-warm connection in background thread."""
        def _warm():
            self.connect()  # Uses CHROMECAST_CONNECT_TIMEOUT
        threading.Thread(target=_warm, daemon=True, name="chromecast-prewarm").start()

    def disconnect(self):
        """Clean up connections."""
        self.stop_keepalive()
        self._cleanup_cast()

    def launch_media_app(self) -> bool:
        """
        Ensure Chromecast is connected and ready.

        The Default Media Receiver app auto-launches when play_media() is called,
        so this just ensures we have an active connection for faster first cast.
        """
        cast = self._cast
        if cast is None:
            if not self.connect():
                return False
            cast = self._cast

        # Connection is ready - media app will launch automatically on first cast
        logger.debug("Chromecast: connection ready for media casting")
        return True

    def start_keepalive(self, interval_seconds: int = 60):
        """
        Start keepalive thread to maintain Chromecast connection during routine.

        Periodically pings the connection to prevent it from going idle.
        Call stop_keepalive() when routine ends.
        """
        if self._keepalive_active:
            return  # Already running

        self._keepalive_active = True
        self._keepalive_stop.clear()

        def _keepalive_loop():
            logger.info(f"Chromecast keepalive started (interval={interval_seconds}s)")
            while self._keepalive_active:
                try:
                    # Ensure connection is alive
                    if self._cast is None:
                        self.connect(timeout=10)
                    elif self._cast:
                        # Ping the device to keep connection warm
                        # Accessing status triggers a status update
                        _ = self._cast.status
                        logger.debug("Chromecast keepalive: connection OK")
                except Exception as e:
                    logger.warning(f"Chromecast keepalive error: {e}")
                    # Try to reconnect
                    self._cleanup_cast()
                    self.connect(timeout=10)

                # Wait with instant wakeup on stop (no 1s polling)
                self._keepalive_stop.wait(timeout=interval_seconds)

            logger.info("Chromecast keepalive stopped")

        self._keepalive_thread = threading.Thread(
            target=_keepalive_loop, daemon=True, name="chromecast-keepalive"
        )
        self._keepalive_thread.start()

    def stop_keepalive(self):
        """Stop the keepalive thread."""
        self._keepalive_active = False
        self._keepalive_stop.set()
        if self._keepalive_thread:
            self._keepalive_thread = None


# =============================================================================
# MP3 Helpers
# =============================================================================

def _strip_mp3_metadata(data: bytes) -> bytes:
    """
    Strip ID3v2 tags and Xing/Info metadata frames from MP3 data.

    When concatenating MP3 files, the first file's Xing/Info header declares
    a total frame count for only that segment. Smart players (like Chromecast)
    stop playback at that count, cutting off subsequent segments. Stripping
    these headers produces a clean stream of pure MPEG audio frames that
    concatenate correctly.
    """
    pos = 0

    # Skip ID3v2 tag if present (starts with "ID3", 10-byte header + body)
    if len(data) > 10 and data[:3] == b'ID3':
        size = ((data[6] & 0x7F) << 21 | (data[7] & 0x7F) << 14 |
                (data[8] & 0x7F) << 7 | (data[9] & 0x7F))
        pos = 10 + size

    # Scan for MPEG frames, skipping any Xing/Info metadata frame
    while pos < len(data) - 4:
        # Look for MPEG sync word: 0xFF followed by 0xE0+
        if data[pos] != 0xFF or (data[pos + 1] & 0xE0) != 0xE0:
            pos += 1
            continue

        # Parse MPEG frame header (4 bytes, big-endian)
        hdr = (data[pos] << 24) | (data[pos + 1] << 16) | (data[pos + 2] << 8) | data[pos + 3]
        ver = (hdr >> 19) & 3       # 3=MPEG1, 2=MPEG2, 0=MPEG2.5
        br_idx = (hdr >> 12) & 0xF  # bitrate index
        sr_idx = (hdr >> 10) & 3    # sample rate index
        pad = (hdr >> 9) & 1        # padding flag

        # Calculate frame length (Layer III only)
        if ver == 3:  # MPEG1
            br = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0][br_idx]
            sr = [44100, 48000, 32000, 0][sr_idx]
            flen = (144 * br * 1000 // sr + pad) if br and sr else 0
        elif ver in (2, 0):  # MPEG2 / MPEG2.5
            br = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0][br_idx]
            sr_table = {2: [22050, 24000, 16000, 0], 0: [11025, 12000, 8000, 0]}
            sr = sr_table.get(ver, [0, 0, 0, 0])[sr_idx]
            flen = (72 * br * 1000 // sr + pad) if br and sr else 0
        else:
            flen = 0

        if flen == 0:
            pos += 1
            continue

        # Check if this frame is a Xing/Info metadata frame
        frame = data[pos:pos + flen]
        if b'Xing' in frame or b'Info' in frame:
            pos += flen  # Skip metadata frame
            continue

        # Found first real audio frame
        break

    return data[pos:]


# =============================================================================
# TTSCaster
# =============================================================================

class TTSCaster:
    """Orchestrator: synthesize via Google Cloud TTS, cast via Chromecast."""

    def __init__(self):
        self.cache = TTSCache()
        # Chromecast for audio (speaker group)
        self.chromecast = ChromecastManager()
        self._tts_client = None
        self._tts_module = None
        self._tts_lock = threading.Lock()
        self._char_usage = self._load_char_usage()

    def _get_tts_client(self):
        """Lazy-init Google Cloud TTS client."""
        if self._tts_client is None:
            with self._tts_lock:
                if self._tts_client is None:
                    from google.cloud import texttospeech
                    self._tts_module = texttospeech
                    self._tts_client = texttospeech.TextToSpeechClient()
                    logger.info("Google Cloud TTS client initialized")
        return self._tts_client

    # ── Voice usage tracking ────────────────────────────────────────────

    def _load_char_usage(self) -> dict:
        """Load per-month character usage. Auto-resets on new month."""
        path = CONFIG_DIR / "tts_char_usage.json"
        current_month = datetime.now().strftime("%Y-%m")
        if path.exists():
            try:
                with open(path, "r") as f:
                    data = json.load(f)
                if data.get("month") == current_month:
                    logger.info(
                        f"TTS char usage loaded ({current_month}): "
                        + ", ".join(f"{k}={v}" for k, v in data.items() if k != "month")
                    )
                    return data
                logger.info(f"TTS char usage reset for new month: {current_month}")
            except (json.JSONDecodeError, OSError):
                pass
        return {"month": current_month}

    def _save_char_usage(self):
        """Persist character usage to disk."""
        path = CONFIG_DIR / "tts_char_usage.json"
        try:
            with open(path, "w") as f:
                json.dump(self._char_usage, f)
        except Exception as e:
            logger.warning(f"Failed to save char usage: {e}")

    def _select_voice(self, text_length: int) -> tuple[str, str]:
        """Select voice based on monthly usage. Returns (voice_name, language_code)."""
        primary_usage = self._char_usage.get(TTS_VOICE_NAME, 0)
        if primary_usage + text_length <= TTS_FREE_TIER_LIMIT:
            return TTS_VOICE_NAME, TTS_LANGUAGE_CODE

        # Primary voice over free tier, fall back
        logger.warning(
            f"TTS voice {TTS_VOICE_NAME} at {primary_usage:,} chars "
            f"(limit {TTS_FREE_TIER_LIMIT:,}), using fallback {TTS_VOICE_FALLBACK}"
        )
        return TTS_VOICE_FALLBACK, TTS_LANGUAGE_CODE

    # ── Synthesis ───────────────────────────────────────────────────────

    def synthesize(self, message: str) -> str:
        """
        Synthesize message to audio, return serving URL.

        Cache hit: returns URL immediately (no API call, no char usage).
        Cache miss: calls Google Cloud TTS, caches result, tracks usage.
        Automatically falls back to Neural2 if Chirp 3 HD free tier is exhausted.
        """
        h, url = self.cache.lookup(message)
        if url:
            logger.debug(f"TTS cache HIT: {message[:40]}")
            return url

        # Cache miss — synthesize
        t0 = time.perf_counter()
        client = self._get_tts_client()
        voice_name, lang_code = self._select_voice(len(message))

        tts = self._tts_module
        # Leading pause (500ms) gives Chromecast time to initialize audio before speech starts
        # Trailing pause (250ms) prevents audio clipping in MP3 concatenation
        # Note: For persistent display, we add silence AFTER synthesis to preserve caching
        ssml = f'<speak><break time="500ms"/>{xml_escape(message)}<break time="250ms"/></speak>'
        synthesis_input = tts.SynthesisInput(ssml=ssml)
        voice = tts.VoiceSelectionParams(
            language_code=lang_code,
            name=voice_name,
        )
        audio_config = tts.AudioConfig(
            audio_encoding=tts.AudioEncoding.MP3,
            speaking_rate=TTS_SPEAKING_RATE,
        )

        response = client.synthesize_speech(
            input=synthesis_input, voice=voice, audio_config=audio_config
        )

        # Cache the result
        url = self.cache.put(h, response.audio_content)

        # Track character usage (only on cache miss = actual API call)
        self._char_usage[voice_name] = self._char_usage.get(voice_name, 0) + len(message)
        self._save_char_usage()

        elapsed = (time.perf_counter() - t0) * 1000
        logger.info(f"TTS synthesized: {message[:40]} ({elapsed:.0f}ms, {len(response.audio_content)} bytes, voice={voice_name})")
        return url

    def synthesize_segments(self, segments: list[str]) -> str:
        """
        Build a composite message from individually-cached segments.

        Each segment is synthesized individually (cache-first).
        Composite is built by concatenating MP3 bytes — zero TTS API calls
        if all segments are already cached.

        Returns serving URL for the composite.
        """
        # Synthesize each segment (cache-first), collect hashes
        segment_hashes = []
        for seg in segments:
            h, url = self.cache.lookup(seg)
            if not url:
                self.synthesize(seg)
            segment_hashes.append(h)

        # Single segment — return its URL directly, no composite needed
        if len(segment_hashes) == 1:
            return self.cache._url_for_hash(segment_hashes[0])

        # Check composite cache
        comp_hash = self.cache.composite_hash(segment_hashes)
        comp_url = self.cache.lookup_by_hash(comp_hash)
        if comp_url:
            logger.info(f"TTS composite cache HIT: {len(segments)} segments")
            return comp_url

        # Build composite by concatenating MP3 audio frames
        # Strip ID3 tags and Xing/Info metadata from each segment so the
        # Chromecast doesn't stop playback at the first segment's declared duration
        parts = []
        for h in segment_hashes:
            data = self.cache.read_bytes(h)
            if data is None:
                raise RuntimeError(f"Segment {h} missing from cache after synthesis")
            parts.append(_strip_mp3_metadata(data))

        composite_bytes = b"".join(parts)
        url = self.cache.put(comp_hash, composite_bytes)
        logger.info(f"TTS composite built: {len(segments)} segments, {len(composite_bytes)} bytes")
        return url

    def synthesize_silence(self, duration_seconds: float = 5.0) -> str:
        """
        Synthesize a silence segment (cacheable).

        Uses SSML breaks to create silence. Google TTS supports up to 10s per break.
        Returns the serving URL for the silence audio.
        """
        # Create a unique cache key for this silence duration
        silence_key = f"__silence_{duration_seconds}s__"
        h, url = self.cache.lookup(silence_key)
        if url:
            return url

        # Synthesize silence using SSML breaks
        client = self._get_tts_client()
        tts = self._tts_module

        # Use multiple breaks if needed (max 10s per break)
        breaks = ""
        remaining = duration_seconds
        while remaining > 0:
            break_time = min(remaining, 10.0)
            breaks += f'<break time="{break_time}s"/>'
            remaining -= break_time

        ssml = f'<speak>{breaks}</speak>'
        synthesis_input = tts.SynthesisInput(ssml=ssml)
        voice = tts.VoiceSelectionParams(
            language_code=TTS_LANGUAGE_CODE,
            name=TTS_VOICE_NAME,
        )
        audio_config = tts.AudioConfig(
            audio_encoding=tts.AudioEncoding.MP3,
        )

        response = client.synthesize_speech(
            input=synthesis_input, voice=voice, audio_config=audio_config
        )

        url = self.cache.put(h, response.audio_content)
        logger.info(f"TTS silence synthesized: {duration_seconds}s ({len(response.audio_content)} bytes)")
        return url

    def synthesize_with_silence(
        self,
        segments: list[str],
        trailing_seconds: float = None,
        leading_seconds: float = None,
    ) -> str:
        """
        Synthesize segments with leading and trailing silence.

        Leading silence prevents muffled start on Chromecast (device needs time to init audio).
        Trailing silence keeps title visible on Nest Hub.

        Returns URL for composite audio with silence bookending the speech.
        """
        if trailing_seconds is None:
            trailing_seconds = TTS_TRAILING_SILENCE
        if leading_seconds is None:
            leading_seconds = TTS_LEADING_SILENCE

        # No silence needed — just return regular composite
        if trailing_seconds <= 0 and leading_seconds <= 0:
            return self.synthesize_segments(segments)

        # FAST PATH: Check composite cache first using pre-computed hashes
        # This avoids multiple cache lookups when composite already exists
        leading_key = f"__silence_{leading_seconds}s__" if leading_seconds > 0 else None
        trailing_key = f"__silence_{trailing_seconds}s__" if trailing_seconds > 0 else None

        # Compute hashes without cache lookups (hash is deterministic)
        segment_hashes = []
        if leading_key:
            segment_hashes.append(self.cache._hash_message(leading_key))
        for seg in segments:
            segment_hashes.append(self.cache._hash_message(seg))
        if trailing_key:
            segment_hashes.append(self.cache._hash_message(trailing_key))

        comp_hash = self.cache.composite_hash(segment_hashes)
        comp_url = self.cache.lookup_by_hash(comp_hash)
        if comp_url:
            logger.info(f"TTS composite+silence cache HIT: {len(segments)} segments")
            return comp_url

        # SLOW PATH: Composite not cached, need to build it
        # Ensure all segments are synthesized
        if leading_key:
            _, url = self.cache.lookup(leading_key)
            if not url:
                self.synthesize_silence(leading_seconds)

        for seg in segments:
            _, url = self.cache.lookup(seg)
            if not url:
                self.synthesize(seg)

        if trailing_key:
            _, url = self.cache.lookup(trailing_key)
            if not url:
                self.synthesize_silence(trailing_seconds)

        # Build composite
        parts = []
        for h in segment_hashes:
            data = self.cache.read_bytes(h)
            if data is None:
                raise RuntimeError(f"Segment {h} missing from cache")
            parts.append(_strip_mp3_metadata(data))

        composite_bytes = b"".join(parts)
        url = self.cache.put(comp_hash, composite_bytes)
        silence_desc = []
        if leading_seconds > 0:
            silence_desc.append(f"{leading_seconds}s lead")
        if trailing_seconds > 0:
            silence_desc.append(f"{trailing_seconds}s trail")
        logger.info(f"TTS composite+silence built: {len(segments)} segments + {', '.join(silence_desc)}")
        return url

    def cast_message(self, message: str, segments: list[str] = None, display_title: str = None) -> dict:
        """
        Synthesize + cast message. Returns result dict.

        If segments is provided, builds composite from cached segments.
        If display_title is provided, adds trailing silence to keep title visible.

        On success: {"success": True, "method": "tts_cast", "url": ...}
        On failure: {"success": False, "error": ...}
        """
        t0 = time.perf_counter()

        try:
            # Synthesize audio - add trailing silence if we have a title to display
            if segments:
                if display_title and TTS_TRAILING_SILENCE > 0:
                    audio_url = self.synthesize_with_silence(segments)
                else:
                    audio_url = self.synthesize_segments(segments)
            else:
                audio_url = self.synthesize(message)
            t_synth = time.perf_counter()

            # Always cast audio to speaker group (Broadcast Speakers)
            ok = self.chromecast.cast_url(audio_url, title=display_title)
            t_cast = time.perf_counter()

            logger.info(
                f"TTS_CAST_TIMING synth={(t_synth-t0)*1000:.0f}ms "
                f"cast={(t_cast-t_synth)*1000:.0f}ms "
                f"total={(t_cast-t0)*1000:.0f}ms"
                + (f" segments={len(segments)}" if segments else "")
                + (f" title='{display_title[:30]}'" if display_title else "")
                + (f" +{TTS_TRAILING_SILENCE}s silence" if display_title and TTS_TRAILING_SILENCE > 0 else "")
            )

            if ok:
                return {"success": True, "method": "tts_cast", "url": audio_url}
            else:
                return {"success": False, "error": "cast_failed"}

        except Exception as e:
            logger.error(f"TTS cast error: {e}")
            return {"success": False, "error": str(e)}

    @property
    def device_name(self) -> str:
        """Return the Chromecast device name."""
        return self.chromecast.device_name

    def pre_warm(self):
        """Pre-warm Chromecast connection."""
        self.chromecast.pre_warm()

    def start_routine_mode(self):
        """
        Prepare Chromecast for fast, repeated casting during a routine.

        - Starts keepalive to maintain connection
        - Pre-launches media app for instant playback
        """
        self.chromecast.start_keepalive(interval_seconds=45)
        # Launch media app in background
        threading.Thread(
            target=self.chromecast.launch_media_app,
            daemon=True,
            name="chromecast-launch"
        ).start()

    def stop_routine_mode(self):
        """Stop keepalive when routine ends."""
        self.chromecast.stop_keepalive()

    def pre_cache_static(self):
        """Pre-cache all static phrases in background thread."""
        def _precache():
            self._get_tts_client()  # Pre-init before first synthesis
            for phrase in STATIC_PHRASES:
                try:
                    self.synthesize(phrase)
                except Exception as e:
                    logger.warning(f"Pre-cache static failed for '{phrase}': {e}")
            logger.info(f"TTS static phrases cached: {len(STATIC_PHRASES)}")

        threading.Thread(target=_precache, daemon=True, name="tts-precache-static").start()

    def pre_cache_routine(self, routine_name: str, task_titles: list[str]):
        """
        Pre-cache routine name, all task titles, and composites WITH silence in background.

        Pre-caches the exact composites that voice commands use (with leading+trailing silence).
        After this completes, every "done"/"skip" response is a pure cache HIT — no building
        composites at runtime, just serving the pre-built audio file.
        """
        def _precache():
            t0 = time.perf_counter()

            # Pre-cache silence segments first (used in all composites)
            try:
                if TTS_LEADING_SILENCE > 0:
                    self.synthesize_silence(TTS_LEADING_SILENCE)
                if TTS_TRAILING_SILENCE > 0:
                    self.synthesize_silence(TTS_TRAILING_SILENCE)
            except Exception as e:
                logger.warning(f"Pre-cache silence failed: {e}")

            # Synthesize routine name
            try:
                self.synthesize(routine_name)
            except Exception as e:
                logger.warning(f"Pre-cache routine name failed: {e}")

            # Synthesize all task titles
            for title in task_titles:
                try:
                    self.synthesize(title)
                except Exception as e:
                    logger.warning(f"Pre-cache failed for '{title[:30]}': {e}")

            # Build composites WITH silence (matching what voice commands actually use)
            # This is the key optimization — pre-build the exact audio files that will be served
            composites_built = 0
            try:
                for title in task_titles:
                    # "Next task is <title>" with leading+trailing silence (done command)
                    self.synthesize_with_silence(["Next task is", title])
                    # "Skipped. Next task is <title>" with leading+trailing silence (skip command)
                    self.synthesize_with_silence(["Skipped. Next task is", title])
                    # "The task is <title>" with leading+trailing silence (repeat command)
                    self.synthesize_with_silence(["The task is", title])
                    composites_built += 3

                # Completion messages
                self.synthesize_with_silence([routine_name, "completed!"])
                self.synthesize_with_silence([routine_name, "stopped."])
                composites_built += 2

                # First task activation: "<routine_name> Activated. First task is <title>"
                if task_titles:
                    self.synthesize_with_silence([routine_name, "Activated. First task is", task_titles[0]])
                    composites_built += 1

            except Exception as e:
                logger.warning(f"Pre-cache composites failed: {e}")

            elapsed = (time.perf_counter() - t0) * 1000
            logger.info(
                f"TTS routine pre-cached: {routine_name} "
                f"({len(task_titles)} tasks, {composites_built} composites+silence, {elapsed:.0f}ms)"
            )

        threading.Thread(target=_precache, daemon=True, name="tts-precache-routine").start()

    def prefetch_next_task(self, title: str):
        """
        Prefetch TTS for next task in background (only if not cached).

        Called after advancing to a new task to pre-warm the cache for
        the subsequent "done" command. Only synthesizes if cache miss.
        """
        def _prefetch():
            # Check if already cached (fast path)
            _, url = self.cache.lookup(title)
            if url:
                return  # Already cached, nothing to do

            # Cache miss - synthesize in background
            try:
                self.synthesize(title)
                # Also pre-build the composite with silence
                self.synthesize_with_silence(["Next task is", title])
                logger.debug(f"TTS prefetch completed: {title[:30]}")
            except Exception as e:
                logger.warning(f"TTS prefetch failed for '{title[:30]}': {e}")

        threading.Thread(target=_prefetch, daemon=True, name="tts-prefetch").start()


# =============================================================================
# SINGLETON
# =============================================================================

_tts_caster: Optional[TTSCaster] = None


def get_tts_caster() -> TTSCaster:
    """Get or create the singleton TTSCaster instance."""
    global _tts_caster
    if _tts_caster is None:
        _tts_caster = TTSCaster()
    return _tts_caster
