/**
 * Type declarations for Google Local Home SDK
 *
 * These are the core types for building Local Home SDK apps.
 * The actual SDK runtime is provided by Google Home devices.
 *
 * See: https://developers.google.com/assistant/smarthome/develop/local
 */

declare namespace smarthome {
  class App {
    constructor(version: string);
    getDeviceManager(): DeviceManager;
    onIdentify(handler: (request: IntentFlow.IdentifyRequest) => Promise<IntentFlow.IdentifyResponse>): App;
    onExecute(handler: (request: IntentFlow.ExecuteRequest) => Promise<IntentFlow.ExecuteResponse>): App;
    onQuery(handler: (request: IntentFlow.QueryRequest) => Promise<IntentFlow.QueryResponse>): App;
    onReachableDevices(handler: (request: IntentFlow.ReachableDevicesRequest) => Promise<IntentFlow.ReachableDevicesResponse>): App;
    listen(): void;
  }

  interface DeviceManager {
    send(data: DataFlow.HttpRequestData): Promise<DataFlow.HttpResponseData>;
  }

  namespace Intents {
    const IDENTIFY: string;
    const EXECUTE: string;
    const QUERY: string;
    const REACHABLE_DEVICES: string;
  }

  namespace IntentFlow {
    interface IdentifyRequest {
      requestId: string;
      inputs: Array<{
        intent: string;
        payload: {
          device: {
            id?: string;
            mdnsScanData?: {
              name?: string;
              type?: string;
              serviceName?: string;
              txt?: Record<string, string>;
            };
            udpScanData?: {
              data: string;
            };
          };
        };
      }>;
    }

    interface IdentifyResponse {
      intent: string;
      requestId: string;
      payload: {
        device: {
          id: string;
          verificationId?: string;
          type?: string;
          isProxy?: boolean;
          isLocalOnly?: boolean;
          deviceInfo?: {
            manufacturer?: string;
            model?: string;
            hwVersion?: string;
            swVersion?: string;
          };
          customData?: Record<string, unknown>;
        };
      };
    }

    interface ExecuteRequest {
      requestId: string;
      inputs: Array<{
        intent: string;
        payload: {
          commands: Array<{
            devices: Array<{
              id: string;
              customData?: Record<string, unknown>;
            }>;
            execution: Array<{
              command: string;
              params?: Record<string, unknown>;
            }>;
          }>;
        };
      }>;
    }

    interface ExecuteResponse {
      intent: string;
      requestId: string;
      payload: {
        commands: Array<{
          ids: string[];
          status: 'SUCCESS' | 'PENDING' | 'OFFLINE' | 'EXCEPTIONS' | 'ERROR';
          states?: Record<string, unknown>;
          errorCode?: string;
        }>;
      };
    }

    interface QueryRequest {
      requestId: string;
      inputs: Array<{
        intent: string;
        payload: {
          devices: Array<{
            id: string;
            customData?: Record<string, unknown>;
          }>;
        };
      }>;
    }

    interface QueryResponse {
      requestId: string;
      payload: {
        devices: Record<string, {
          online: boolean;
          status?: string;
          [key: string]: unknown;
        }>;
      };
    }

    interface ReachableDevicesRequest {
      requestId: string;
      inputs: Array<{
        intent: string;
        payload: {
          device: {
            id: string;
          };
        };
      }>;
    }

    interface ReachableDevicesResponse {
      intent: string;
      requestId: string;
      payload: {
        devices: Array<{
          verificationId: string;
        }>;
      };
    }
  }

  namespace DataFlow {
    class HttpRequestData {
      protocol: string;
      requestId: string;
      deviceId: string;
      port: number;
      method: 'GET' | 'POST' | 'PUT' | 'DELETE' | string;
      path: string;
      data?: string;
      dataType?: string;
      additionalHeaders?: Record<string, string>;
      // Target device for routing - SDK uses this to find the IP from mDNS discovery
      targetDevice?: {
        id: string;
        customData?: Record<string, unknown>;
      };
    }

    interface HttpResponseData {
      httpResponse?: {
        statusCode?: number;
        body?: string;
        headers?: Record<string, string>;
      };
    }
  }

  namespace Execute {
    interface Request extends IntentFlow.ExecuteRequest {}
    interface Response extends IntentFlow.ExecuteResponse {}
  }
}
