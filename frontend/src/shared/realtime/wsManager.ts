/**
 * Unified module-scoped WebSocket connection manager for all QuantNest streams.
 *
 * Features:
 * - Singleton per path with reference-counted lazy connect/disconnect
 * - Module-scoped ping/pong heartbeat timers (zero per-component timer leaks)
 * - Full-jitter exponential backoff (`Math.random() * min(30s, 1s * 2^attempt)`)
 * - Automatic access-token refresh before connect/reconnect (never aborts silently)
 * - FIFO callback broadcast preventing message drops during bursts
 */
import { ensureFreshAccessToken, getWebSocketUrl } from "@/shared/services/api";

type ConnectionStatus = "disconnected" | "connecting" | "connected" | "error";

interface ChannelCallbacks {
  onMessage?: (payload: unknown) => void;
  onStatusChange?: (status: ConnectionStatus, isConnected: boolean) => void;
  onOpen?: (reconnected: boolean) => void;
}

interface ManagedChannel {
  path: string;
  socket: WebSocket | null;
  status: ConnectionStatus;
  isConnected: boolean;
  attempts: number;
  hasConnectedOnce: boolean;
  authRetryAttempted: boolean;
  intentionalClose: boolean;
  connectEpoch: number;
  reconnectTimer: ReturnType<typeof setTimeout> | null;
  pingInterval: ReturnType<typeof setInterval> | null;
  pongTimeout: ReturnType<typeof setTimeout> | null;
  subscribers: Set<ChannelCallbacks>;
}

const HEARTBEAT_INTERVAL_MS = 25_000;
const PONG_TIMEOUT_MS = 6_000;

function computeFullJitterDelay(attempt: number): number {
  const exp = Math.min(30_000, 1000 * 2 ** Math.min(attempt, 6));
  return Math.max(250, Math.round(Math.random() * exp));
}

class WebSocketManager {
  private channels = new Map<string, ManagedChannel>();

  private getOrCreate(path: string): ManagedChannel {
    let channel = this.channels.get(path);
    if (!channel) {
      channel = {
        path,
        socket: null,
        status: "disconnected",
        isConnected: false,
        attempts: 0,
        hasConnectedOnce: false,
        authRetryAttempted: false,
        intentionalClose: false,
        connectEpoch: 0,
        reconnectTimer: null,
        pingInterval: null,
        pongTimeout: null,
        subscribers: new Set(),
      };
      this.channels.set(path, channel);
    }
    return channel;
  }

  private clearTimers(channel: ManagedChannel): void {
    if (channel.reconnectTimer !== null) {
      clearTimeout(channel.reconnectTimer);
      channel.reconnectTimer = null;
    }
    if (channel.pingInterval !== null) {
      clearInterval(channel.pingInterval);
      channel.pingInterval = null;
    }
    if (channel.pongTimeout !== null) {
      clearTimeout(channel.pongTimeout);
      channel.pongTimeout = null;
    }
  }

  private setStatus(channel: ManagedChannel, status: ConnectionStatus, isConnected: boolean): void {
    channel.status = status;
    channel.isConnected = isConnected;
    channel.subscribers.forEach((sub) => {
      try {
        sub.onStatusChange?.(status, isConnected);
      } catch (error) {
        console.error(`WS status listener error on ${channel.path}:`, error);
      }
    });
  }

  private startHeartbeat(channel: ManagedChannel, socket: WebSocket): void {
    if (channel.pingInterval !== null) clearInterval(channel.pingInterval);
    if (channel.pongTimeout !== null) {
      clearTimeout(channel.pongTimeout);
      channel.pongTimeout = null;
    }
    channel.pingInterval = setInterval(() => {
      if (channel.socket !== socket || socket.readyState !== WebSocket.OPEN) return;
      try {
        socket.send(JSON.stringify({ type: "ping" }));
      } catch {
        return;
      }
      if (channel.pongTimeout !== null) clearTimeout(channel.pongTimeout);
      channel.pongTimeout = setTimeout(() => {
        if (channel.socket === socket && socket.readyState === WebSocket.OPEN) {
          socket.close(4000, "Ping timeout");
        }
      }, PONG_TIMEOUT_MS);
    }, HEARTBEAT_INTERVAL_MS);
  }

  private scheduleReconnect(channel: ManagedChannel): void {
    if (channel.intentionalClose || channel.subscribers.size === 0) return;
    if (channel.reconnectTimer !== null) return;
    const delay = computeFullJitterDelay(channel.attempts);
    channel.attempts += 1;
    channel.reconnectTimer = setTimeout(() => {
      channel.reconnectTimer = null;
      void this.connect(channel);
    }, delay);
  }

  private async connect(channel: ManagedChannel): Promise<void> {
    if (channel.intentionalClose || channel.subscribers.size === 0) return;
    if (channel.status === "connecting") return;
    if (
      channel.socket &&
      (channel.socket.readyState === WebSocket.OPEN ||
        channel.socket.readyState === WebSocket.CONNECTING)
    ) {
      return;
    }

    const epoch = ++channel.connectEpoch;
    this.setStatus(channel, "connecting", false);

    try {
      await ensureFreshAccessToken();
    } catch {
      if (epoch === channel.connectEpoch && !channel.intentionalClose && channel.subscribers.size > 0) {
        this.setStatus(channel, "disconnected", false);
        this.scheduleReconnect(channel);
      }
      return;
    }

    if (epoch !== channel.connectEpoch || channel.intentionalClose || channel.subscribers.size === 0) {
      return;
    }

    let socket: WebSocket;
    try {
      socket = new WebSocket(getWebSocketUrl(channel.path));
    } catch (error) {
      console.error(`WS creation failed for ${channel.path}:`, error);
      this.setStatus(channel, "error", false);
      this.scheduleReconnect(channel);
      return;
    }
    channel.socket = socket;

    socket.onopen = () => {
      if (channel.socket !== socket) return;
      const reconnected = channel.hasConnectedOnce || channel.attempts > 0;
      channel.hasConnectedOnce = true;
      channel.authRetryAttempted = false;
      channel.attempts = 0;
      if (channel.reconnectTimer !== null) {
        clearTimeout(channel.reconnectTimer);
        channel.reconnectTimer = null;
      }
      this.setStatus(channel, "connected", true);
      this.startHeartbeat(channel, socket);
      channel.subscribers.forEach((sub) => {
        try {
          sub.onOpen?.(reconnected);
        } catch (error) {
          console.error(`WS onOpen listener error on ${channel.path}:`, error);
        }
      });
    };

    socket.onmessage = (event: MessageEvent) => {
      if (channel.socket !== socket) return;
      let payload: unknown;
      try {
        payload = JSON.parse(String(event.data));
      } catch (error) {
        console.error(`WS JSON parse error on ${channel.path}:`, error);
        return;
      }
      if (payload && typeof payload === "object" && (payload as { type?: string }).type === "pong") {
        if (channel.pongTimeout !== null) {
          clearTimeout(channel.pongTimeout);
          channel.pongTimeout = null;
        }
        return;
      }
      channel.subscribers.forEach((sub) => {
        try {
          sub.onMessage?.(payload);
        } catch (error) {
          console.error(`WS onMessage listener error on ${channel.path}:`, error);
        }
      });
    };

    socket.onerror = () => {
      if (channel.socket !== socket) return;
      this.setStatus(channel, "error", false);
    };

    socket.onclose = (event: CloseEvent) => {
      if (channel.socket !== socket) return;
      channel.socket = null;
      if (channel.pingInterval !== null) {
        clearInterval(channel.pingInterval);
        channel.pingInterval = null;
      }
      if (channel.pongTimeout !== null) {
        clearTimeout(channel.pongTimeout);
        channel.pongTimeout = null;
      }
      this.setStatus(channel, "disconnected", false);
      if (!channel.intentionalClose && channel.subscribers.size > 0) {
        if (event.code !== 4401) {
          this.scheduleReconnect(channel);
        } else if (!channel.authRetryAttempted) {
          channel.authRetryAttempted = true;
          this.scheduleReconnect(channel);
        }
      }
    };
  }

  acquire(path: string, callbacks: ChannelCallbacks): () => void {
    const channel = this.getOrCreate(path);
    channel.intentionalClose = false;
    channel.subscribers.add(callbacks);

    // Sync initial connection status immediately to the new subscriber.
    callbacks.onStatusChange?.(channel.status, channel.isConnected);
    if (channel.socket?.readyState === WebSocket.OPEN) {
      callbacks.onOpen?.(false);
    } else {
      void this.connect(channel);
    }

    return () => {
      if (!channel.subscribers.delete(callbacks)) return;
      if (channel.subscribers.size === 0 && this.channels.get(path) === channel) {
        this.disconnect(path);
        this.channels.delete(path);
      }
    };
  }

  send(path: string, message: unknown): boolean {
    const channel = this.channels.get(path);
    if (channel?.socket?.readyState === WebSocket.OPEN) {
      try {
        channel.socket.send(JSON.stringify(message));
        return true;
      } catch (error) {
        console.error(`WS send error on ${path}:`, error);
      }
    }
    return false;
  }

  private disconnect(path: string): void {
    const channel = this.channels.get(path);
    if (!channel) return;
    channel.intentionalClose = true;
    channel.connectEpoch += 1;
    this.clearTimers(channel);
    if (channel.socket) {
      channel.socket.onopen = null;
      channel.socket.onmessage = null;
      channel.socket.onerror = null;
      channel.socket.onclose = null;
      channel.socket.close(1000, "Channel released");
      channel.socket = null;
    }
    channel.attempts = 0;
    this.setStatus(channel, "disconnected", false);
  }
}

export const wsManager = new WebSocketManager();
