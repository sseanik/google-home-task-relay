/**
 * Task Relay Local Home SDK App
 *
 * This app runs ON the Google Home device and handles EXECUTE intents locally,
 * forwarding commands directly to the Pi over LAN for minimum latency.
 *
 * Flow:
 * 1. Google Cloud sends EXECUTE intent to Google Home device
 * 2. Local Home SDK app (this code) intercepts the intent
 * 3. App forwards command to Pi via HTTP POST over LAN (~10-20ms)
 * 4. Pi sends broadcast command back to Google Assistant
 * 5. Target speakers speak with native Google voice
 *
 * Device Architecture (v3.2.0 - Two-Device InputSelector):
 * - task-commands: OnOff + InputSelector trait for control actions (next, skip, repeat, stop, refresh)
 * - task-lists: OnOff + InputSelector trait for routine selection (one input per task list)
 */

/// <reference path="./types/local-home-sdk.d.ts" />

import App = smarthome.App;
import IntentFlow = smarthome.IntentFlow;
import Intents = smarthome.Intents;

// Configuration - Injected at build time from .env file via webpack DefinePlugin
declare const process: { env: { PI_HOST: string; PI_TOKEN: string; PI_PORT: string; DEBUG_MODE?: string } };
const PI_HOST = process.env.PI_HOST;
const PI_PORT = parseInt(process.env.PI_PORT, 10);
const LOCAL_TOKEN = process.env.PI_TOKEN;
// Production mode: minimal logging for speed
const DEBUG_MODE = process.env.DEBUG_MODE === 'true';

// Static device list - 2 devices in v3.2.0 (task-broadcast removed for TTS-only mode)
const DEVICE_IDS = ['task-commands', 'task-lists'];

/**
 * Remote logging - sends logs to Pi for debugging
 * In production mode, only logs errors and key events
 */
function remoteLog(message: string, level: string = 'INFO', force: boolean = false): void {
  // In production, skip verbose INFO logs unless forced
  if (!DEBUG_MODE && level === 'INFO' && !force) {
    return;
  }

  console.log(`[TaskRelay] ${message}`);
  // Send to Pi asynchronously
  try {
    fetch(`http://${PI_HOST}:${PI_PORT}/local-home/log`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message, level })
    }).catch(() => { /* ignore fetch errors */ });
  } catch (e) {
    // Ignore - logging shouldn't break the app
  }
}

/**
 * Main Local Home SDK App
 */
class TaskRelayApp {
  private app: App;

  constructor() {
    this.app = new App('1.0.0');

    remoteLog('=== LOCAL HOME APP STARTING ===');

    // Register intent handlers
    this.app
      .onIdentify(this.handleIdentify.bind(this))
      .onReachableDevices(this.handleReachableDevices.bind(this))
      .onExecute(this.handleExecute.bind(this))
      .onQuery(this.handleQuery.bind(this))
      .listen();

    remoteLog(`Local Home SDK app initialized, Target Pi: ${PI_HOST}:${PI_PORT}`);
  }

  /**
   * Handle IDENTIFY intent - device discovery
   *
   * This is called when Google Home scans for local devices.
   * We respond with our device info if the mDNS data matches.
   */
  private async handleIdentify(
    request: IntentFlow.IdentifyRequest
  ): Promise<IntentFlow.IdentifyResponse> {
    if (DEBUG_MODE) {
      const device = request.inputs[0].payload.device;
      const scanData = device.mdnsScanData;
      remoteLog('========== IDENTIFY CALLED ==========');
      remoteLog(`Request ID: ${request.requestId}`);
      remoteLog(`Full device payload: ${JSON.stringify(device)}`);
      remoteLog(`mDNS scan data: ${JSON.stringify(scanData)}`);
      remoteLog(`scanData.serviceName: ${scanData?.serviceName}`);
      remoteLog(`scanData.type: ${scanData?.type}`);
      remoteLog(`scanData.name: ${scanData?.name}`);
      remoteLog(`scanData.txt: ${JSON.stringify(scanData?.txt)}`);
      const txtRecords = scanData?.txt || {};
      const deviceId = txtRecords['device_id'] || txtRecords['deviceId'];
      remoteLog(`TXT device_id: ${deviceId}`);
      remoteLog('Returning proxy device id: task-relay-local (isProxy: true, verificationId: task-relay-local)');
    }

    return {
      intent: Intents.IDENTIFY,
      requestId: request.requestId,
      payload: {
        device: {
          id: 'task-relay-local',
          verificationId: 'task-relay-local',
          isProxy: true,
          deviceInfo: {
            manufacturer: 'Task Relay',
            model: 'Pi Local',
            hwVersion: '1.0',
            swVersion: '3.0.0'
          }
        }
      }
    };
  }

  /**
   * Handle REACHABLE_DEVICES intent - report which devices can be controlled locally
   * v3.2.0: Static list of 2 devices (no HTTP call needed)
   */
  private async handleReachableDevices(
    request: IntentFlow.ReachableDevicesRequest
  ): Promise<IntentFlow.ReachableDevicesResponse> {
    remoteLog('========== REACHABLE_DEVICES CALLED ==========');
    remoteLog(`Request ID: ${request.requestId}`);

    const devices = DEVICE_IDS.map(id => ({ verificationId: id }));
    remoteLog(`Returning ${devices.length} reachable devices: ${DEVICE_IDS.join(', ')}`);

    return {
      intent: Intents.REACHABLE_DEVICES,
      requestId: request.requestId,
      payload: {
        devices: devices
      }
    };
  }

  /**
   * Handle EXECUTE intent - command execution
   *
   * This is the critical path for minimum latency.
   * We forward commands directly to the Pi's /smarthome endpoint.
   * Minimal logging in production for speed.
   */
  private async handleExecute(
    request: IntentFlow.ExecuteRequest
  ): Promise<IntentFlow.ExecuteResponse> {
    try {
      const command = request.inputs[0].payload.commands[0];
      const deviceIds = command.devices.map(d => d.id);

      // Debug logging only
      remoteLog('========== EXECUTE CALLED ==========');
      remoteLog(`Request ID: ${request.requestId}`);
      remoteLog(`Device IDs: ${deviceIds.join(', ')}`);
      remoteLog(`Execution: ${JSON.stringify(command.execution)}`);

      // Forward the entire Smart Home request to the Pi
      const result = await this.forwardToPi(request);
      remoteLog(`Execute success for devices: ${deviceIds.join(', ')}`);
      return result;
    } catch (error) {
      // Always log errors
      remoteLog(`Execute error: ${error}`, 'ERROR', true);

      const command = request.inputs[0].payload.commands[0];
      const deviceIds = command.devices.map(d => d.id);

      return {
        intent: Intents.EXECUTE,
        requestId: request.requestId,
        payload: {
          commands: [{
            ids: deviceIds,
            status: 'ERROR',
            errorCode: 'transientError'
          }]
        }
      };
    }
  }

  /**
   * Handle QUERY intent - device state queries
   *
   * Returns device state for all Task Relay devices.
   * Since our devices are command-only switches, we just report online status.
   */
  private async handleQuery(
    request: IntentFlow.QueryRequest
  ): Promise<IntentFlow.QueryResponse> {
    remoteLog('========== QUERY CALLED ==========');
    remoteLog(`Request ID: ${request.requestId}`);

    const devices = request.inputs[0].payload.devices;
    const deviceIds = devices.map(d => d.id);
    remoteLog(`Query for devices: ${deviceIds.join(', ')}`);

    const deviceStates: Record<string, { online: boolean; on: boolean; [key: string]: unknown }> = {};

    for (const device of devices) {
      // All devices report as online, off (command-only switches)
      deviceStates[device.id] = {
        on: false,
        online: true
      };
    }

    remoteLog(`Returning states for ${Object.keys(deviceStates).length} devices`);
    return {
      requestId: request.requestId,
      payload: {
        devices: deviceStates
      }
    };
  }

  /**
   * Forward the Smart Home request directly to the Pi
   *
   * This sends the exact same payload that Google would send to cloud fulfillment,
   * allowing the Pi to handle it identically.
   * Minimal logging for maximum speed.
   */
  private async forwardToPi(
    request: IntentFlow.ExecuteRequest
  ): Promise<IntentFlow.ExecuteResponse> {
    // Build the Smart Home request body
    const smarthomeRequest = {
      requestId: request.requestId,
      inputs: request.inputs
    };

    const requestBody = JSON.stringify(smarthomeRequest);

    // Debug logging only
    remoteLog(`Forwarding to Pi: ${PI_HOST}:${PI_PORT}`);
    remoteLog(`Request body: ${requestBody}`);

    // Use fetch() directly instead of DeviceManager.send() to avoid DEVICE_NOT_FOUND
    const url = `http://${PI_HOST}:${PI_PORT}/smarthome?token=${LOCAL_TOKEN}`;
    remoteLog(`Sending fetch to: ${url}`);

    const response = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Local-Home': 'true'
      },
      body: requestBody
    });

    remoteLog(`Response status: ${response.status}`);

    if (response.ok) {
      try {
        const piResponse = await response.json() as { payload: IntentFlow.ExecuteResponse['payload'] };
        remoteLog(`Pi response: ${JSON.stringify(piResponse)}`);

        return {
          intent: Intents.EXECUTE,
          requestId: request.requestId,
          payload: piResponse.payload
        };
      } catch (parseError) {
        remoteLog(`JSON parse error: ${parseError}`, 'ERROR', true);
        const command = request.inputs[0].payload.commands[0];
        const deviceIds = command.devices.map(d => d.id);
        return {
          intent: Intents.EXECUTE,
          requestId: request.requestId,
          payload: {
            commands: [{
              ids: deviceIds,
              status: 'ERROR',
              errorCode: 'transientError'
            }]
          }
        };
      }
    }

    // Always log errors
    const errorBody = await response.text();
    remoteLog(`HTTP error: status=${response.status}, body=${errorBody}`, 'ERROR', true);
    const command = request.inputs[0].payload.commands[0];
    const deviceIds = command.devices.map(d => d.id);

    return {
      intent: Intents.EXECUTE,
      requestId: request.requestId,
      payload: {
        commands: [{
          ids: deviceIds,
          status: 'ERROR',
          errorCode: 'deviceOffline'
        }]
      }
    };
  }
}

// Initialize the app
const taskRelayApp = new TaskRelayApp();

export { TaskRelayApp };
