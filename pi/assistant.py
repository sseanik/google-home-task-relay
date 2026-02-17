#!/usr/bin/env python3
"""
Google Assistant SDK Wrapper for Task Relay v3

Minimal wrapper around Google Assistant gRPC SDK to send broadcast commands
to Google Home devices using native Google voice.

Based on Google's official textinput.py sample.
"""

import json
import logging
import time
import threading
import google.auth.transport.grpc
import google.auth.transport.requests
import google.oauth2.credentials

from google.assistant.embedded.v1alpha2 import embedded_assistant_pb2
from google.assistant.embedded.v1alpha2 import embedded_assistant_pb2_grpc

logger = logging.getLogger("task-relay")

# Google Assistant API constants
ASSISTANT_API_ENDPOINT = "embeddedassistant.googleapis.com"
GRPC_DEADLINE = 10  # 10 seconds - broadcasts typically complete in <2s


class GoogleAssistant:
    """
    Google Assistant SDK client for sending text commands and broadcasts.

    Uses the Embedded Assistant gRPC API to send text queries to Google Assistant.
    This allows us to use native Google voice for TTS responses.
    """

    def __init__(
        self,
        credentials_path: str,
        device_model_id: str,
        device_id: str,
        language_code: str = "en-AU"
    ):
        """
        Initialize the Google Assistant client.

        Args:
            credentials_path: Path to OAuth2 credentials JSON file
            device_model_id: Registered device model ID from Google Cloud Console
            device_id: Unique device instance ID
            language_code: Language for responses (en-AU for Australian English)
        """
        self.device_model_id = device_model_id
        self.device_id = device_id
        self.language_code = language_code
        self.conversation_state = None

        # Load credentials
        with open(credentials_path, 'r') as f:
            credentials_data = json.load(f)

        self.credentials = google.oauth2.credentials.Credentials(
            token=credentials_data.get('access_token'),
            refresh_token=credentials_data.get('refresh_token'),
            token_uri=credentials_data.get('token_uri', 'https://oauth2.googleapis.com/token'),
            client_id=credentials_data.get('client_id'),
            client_secret=credentials_data.get('client_secret'),
            scopes=credentials_data.get('scopes', ['https://www.googleapis.com/auth/assistant-sdk-prototype'])
        )

        # Refresh credentials if needed
        http_request = google.auth.transport.requests.Request()
        self.credentials.refresh(http_request)

        # Create gRPC channel
        self.channel = google.auth.transport.grpc.secure_authorized_channel(
            self.credentials,
            http_request,
            ASSISTANT_API_ENDPOINT
        )

        # Create Assistant stub
        self.assistant = embedded_assistant_pb2_grpc.EmbeddedAssistantStub(self.channel)

        logger.info(f"Google Assistant initialized (model: {device_model_id})")

    def _create_assist_config(self, text_query: str) -> embedded_assistant_pb2.AssistConfig:
        """Create the AssistConfig for a text query."""
        return embedded_assistant_pb2.AssistConfig(
            audio_out_config=embedded_assistant_pb2.AudioOutConfig(
                encoding=embedded_assistant_pb2.AudioOutConfig.LINEAR16,
                sample_rate_hertz=16000,
                volume_percentage=100,
            ),
            dialog_state_in=embedded_assistant_pb2.DialogStateIn(
                language_code=self.language_code,
                conversation_state=self.conversation_state,
                is_new_conversation=self.conversation_state is None,
            ),
            device_config=embedded_assistant_pb2.DeviceConfig(
                device_id=self.device_id,
                device_model_id=self.device_model_id,
            ),
            text_query=text_query,
        )

    def assist(self, text_query: str, new_conversation: bool = False, early_break: bool = False, fire_and_forget: bool = False) -> dict:
        """
        Send a text command to Google Assistant.

        Args:
            text_query: The text command to send
            new_conversation: Force a new conversation (recommended for commands)
            early_break: Stop reading stream early once command is accepted (faster)
            fire_and_forget: Don't wait for any response - fastest but no confirmation

        Returns:
            dict with 'success', 'text_response', and optional 'error'
        """
        t_start = time.time()

        try:
            # Force new conversation if requested
            if new_conversation:
                self.conversation_state = None

            config = self._create_assist_config(text_query)

            # Create the request
            request = embedded_assistant_pb2.AssistRequest(config=config)

            if fire_and_forget:
                # Fire-and-forget: start the call in a thread and return immediately
                def _async_call():
                    try:
                        for response in self.assistant.Assist(iter([request]), GRPC_DEADLINE):
                            # Just consume first response to confirm delivery
                            break
                    except Exception as e:
                        logger.error(f"Fire-and-forget broadcast failed: {e}")

                thread = threading.Thread(target=_async_call, daemon=True)
                thread.start()

                t_end = time.time()
                logger.info(f"Fire-and-forget sent in {(t_end-t_start)*1000:.0f}ms: {text_query[:50]}...")

                return {
                    "success": True,
                    "text_response": None,
                    "query": text_query,
                    "fire_and_forget": True
                }

            # Send request and process response
            text_response = None

            response_count = 0
            for response in self.assistant.Assist(iter([request]), GRPC_DEADLINE):
                response_count += 1

                if response.dialog_state_out.conversation_state:
                    self.conversation_state = response.dialog_state_out.conversation_state

                if response.dialog_state_out.supplemental_display_text:
                    text_response = response.dialog_state_out.supplemental_display_text

                # For early_break: exit after first response
                # For broadcasts, we just need to confirm Google received the command
                # The audio stream (104+ chunks) is just "Broadcasting now" which we don't use
                # Break after 1 response - fastest possible
                if early_break and response_count >= 1:
                    t_break = time.time()
                    logger.info(f"Early break after {response_count} responses in {(t_break-t_start)*1000:.0f}ms")
                    break

            t_end = time.time()
            logger.info(f"Assistant command sent in {(t_end-t_start)*1000:.0f}ms: {text_query[:50]}...")

            return {
                "success": True,
                "text_response": text_response,
                "query": text_query
            }

        except Exception as e:
            logger.error(f"Assistant command failed: {e}")
            return {
                "success": False,
                "error": str(e),
                "query": text_query
            }

    def broadcast(self, message: str, target: str = None, fire_and_forget: bool = False) -> dict:
        """
        Send a broadcast message to Google Home devices.

        Args:
            message: The message to broadcast
            target: Optional target device/room (e.g., "kitchen display", "bedroom")
                   If None, broadcasts to all devices in home
            fire_and_forget: Don't wait for response - fastest but no confirmation

        Returns:
            dict with 'success' and optional 'error'
        """
        if target:
            command = f"broadcast to {target}, {message}"
        else:
            command = f"broadcast {message}"

        # Use early_break + new_conversation for faster, more predictable broadcasts
        # fire_and_forget skips waiting entirely for maximum speed
        return self.assist(command, new_conversation=True, early_break=True, fire_and_forget=fire_and_forget)


def create_assistant(
    credentials_path: str = None,
    device_model_id: str = None,
    device_id: str = None
) -> GoogleAssistant:
    """
    Factory function to create a GoogleAssistant instance.

    Uses environment variables or config file for defaults.
    """
    import os
    from pathlib import Path

    # Default paths
    config_dir = Path.home() / ".config" / "task-relay"

    if credentials_path is None:
        credentials_path = os.environ.get(
            "GOOGLE_ASSISTANT_CREDENTIALS",
            str(config_dir / "credentials.json")
        )

    if device_model_id is None:
        device_model_id = os.environ.get(
            "GOOGLE_ASSISTANT_DEVICE_MODEL",
            "task-relay-pi"
        )

    if device_id is None:
        device_id = os.environ.get(
            "GOOGLE_ASSISTANT_DEVICE_ID",
            "task-relay-pi-001"
        )

    return GoogleAssistant(
        credentials_path=credentials_path,
        device_model_id=device_model_id,
        device_id=device_id
    )
