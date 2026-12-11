// @vitest-environment happy-dom
/**
 * CADE WebSocket client: output sequence tracking for delta reconnects, the
 * set-project handshake, and the foreground liveness probe.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { WebSocketClient } from "./websocket";
import { MessageType } from "@core/platform/protocol";

type FakeListener = (...args: any[]) => void;

class FakeWebSocket {
  static instances: FakeWebSocket[] = [];
  readonly url: string;
  onopen: FakeListener | null = null;
  onclose: FakeListener | null = null;
  onerror: FakeListener | null = null;
  onmessage: FakeListener | null = null;
  sent: string[] = [];
  closed = false;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }
  send(data: string): void {
    this.sent.push(data);
  }
  close(): void {
    this.closed = true;
    this.onclose?.({ code: 1000 });
  }
  simulateOpen(): void {
    this.onopen?.({});
  }
  simulateMessage(data: unknown): void {
    this.onmessage?.({ data: JSON.stringify(data) });
  }
  simulateClose(code = 1006): void {
    this.closed = true;
    this.onclose?.({ code });
  }
  sentJson(): any[] {
    return this.sent.map((s) => JSON.parse(s));
  }
}

function connectedClient(sessionId = "tab-1"): { client: WebSocketClient; socket: FakeWebSocket } {
  const client = new WebSocketClient("ws://test/ws");
  client.sendSetProject("/proj", { sessionId, label: "my tab" });
  client.connect();
  const socket = FakeWebSocket.instances[FakeWebSocket.instances.length - 1]!;
  socket.simulateOpen();
  socket.simulateMessage({ type: MessageType.CONNECTED, workingDir: "/proj", connectionId: "c1" });
  return { client, socket };
}

beforeEach(() => {
  FakeWebSocket.instances = [];
  vi.stubGlobal("WebSocket", FakeWebSocket);
  vi.useFakeTimers();
});

afterEach(() => {
  vi.clearAllTimers();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("set-project handshake", () => {
  it("carries the tab label", () => {
    const { socket } = connectedClient();
    const setProject = socket.sentJson().find((m) => m.type === MessageType.SET_PROJECT);
    expect(setProject.label).toBe("my tab");
    expect(setProject.lastSeq).toBeUndefined();
  });

  it("hands back the last seen sequence per terminal on reconnect", () => {
    const { client, socket } = connectedClient();
    socket.simulateMessage({ type: MessageType.OUTPUT, data: "a", sessionKey: "claude", seq: 7 });
    socket.simulateMessage({ type: MessageType.OUTPUT, data: "b", sessionKey: "manual", seq: 3 });
    socket.simulateMessage({ type: MessageType.OUTPUT, data: "synthetic" }); // no seq: ignored
    expect(client.getLastSeq()).toEqual({ claude: 7, manual: 3 });

    socket.simulateClose();
    vi.advanceTimersByTime(5000);
    const next = FakeWebSocket.instances[1]!;
    next.simulateOpen();
    const setProject = next.sentJson().find((m) => m.type === MessageType.SET_PROJECT);
    expect(setProject.lastSeq).toEqual({ claude: 7, manual: 3 });
  });

  it("takes the sequence from a cold-attach scrollback too", () => {
    const { client, socket } = connectedClient();
    socket.simulateMessage({
      type: MessageType.SESSION_RESTORED, sessionId: "tab-1", scrollback: "x", sessionKey: "claude", seq: 42,
    });
    expect(client.getLastSeq()).toEqual({ claude: 42 });
  });

  it("announces the handshake in the URL, so the backend waits for it", () => {
    // A page reconnecting every tab at once can take seconds to send the
    // handshakes; a backend that gave up would attach the tab to nothing.
    const { socket } = connectedClient();
    expect(new URL(socket.url).searchParams.get("handshake")).toBe("1");
  });

  it("announces nothing when it has no project to name", () => {
    const client = new WebSocketClient("ws://test/ws");
    client.connect();
    const socket = FakeWebSocket.instances[FakeWebSocket.instances.length - 1]!;
    expect(new URL(socket.url).searchParams.has("handshake")).toBe(false);
  });

  it("forgets positions when pointed at a different session", () => {
    const { client, socket } = connectedClient();
    socket.simulateMessage({ type: MessageType.OUTPUT, data: "a", sessionKey: "claude", seq: 7 });
    client.sendSetProject("/other", { sessionId: "tab-2" });
    expect(client.getLastSeq()).toEqual({});
  });
});

describe("renaming a session", () => {
  it("sends the new label to the backend", () => {
    const { client, socket } = connectedClient();
    client.sendSetLabel("api server", true);
    expect(socket.sent.map((m) => JSON.parse(m))).toContainEqual({
      type: MessageType.SET_LABEL,
      label: "api server",
      labelCustom: true,
    });
  });
});

describe("asking for the agent to be started", () => {
  const handshakeFor = (startAgent?: boolean) => {
    const client = new WebSocketClient("ws://test/ws");
    client.sendSetProject("/proj", { sessionId: "tab-1", agent: "codex", ...(startAgent !== undefined && { startAgent }) });
    client.connect();
    const socket = FakeWebSocket.instances[FakeWebSocket.instances.length - 1]!;
    socket.simulateOpen();
    return JSON.parse(socket.sent[0]!);
  };

  it("is sent with the handshake for a tab opened from the picker", () => {
    expect(handshakeFor(true)).toMatchObject({ agent: "codex", startAgent: true });
  });

  it("is left out for any other tab", () => {
    expect(handshakeFor()).not.toHaveProperty("startAgent");
    expect(handshakeFor(false)).not.toHaveProperty("startAgent");
  });
});

describe("telling the backend which handoff a tab is on", () => {
  it("sends it with every handshake, and nothing when the tab is on none", () => {
    const first = new WebSocketClient("ws://test/ws");
    first.sendSetProject("/proj", { sessionId: "tab-1", handoff: "docs/plans/handoff/x.md" });
    first.connect();
    const socket = FakeWebSocket.instances[FakeWebSocket.instances.length - 1]!;
    socket.simulateOpen();
    expect(JSON.parse(socket.sent[0]!).handoff).toBe("docs/plans/handoff/x.md");

    const second = new WebSocketClient("ws://test/ws");
    second.sendSetProject("/proj", { sessionId: "tab-2" });
    second.connect();
    const other = FakeWebSocket.instances[FakeWebSocket.instances.length - 1]!;
    other.simulateOpen();
    expect(JSON.parse(other.sent[0]!)).not.toHaveProperty("handoff");
  });
});

describe("closing a tab", () => {
  it("tells the backend, so the session ends with the tab", () => {
    const { client, socket } = connectedClient();
    client.sendCloseSession();
    expect(socket.sent.map((m) => JSON.parse(m))).toContainEqual({ type: MessageType.CLOSE_SESSION });
  });
});

describe("moving a session between tab groups", () => {
  it("sends the group, and an empty one to leave a group", () => {
    const { client, socket } = connectedClient();
    client.sendSetGroup("Work");
    client.sendSetGroup(null);
    const sent = socket.sent.map((m) => JSON.parse(m));
    expect(sent).toContainEqual({ type: MessageType.SET_GROUP, group: "Work" });
    expect(sent).toContainEqual({ type: MessageType.SET_GROUP, group: "" });
  });
});

describe("reopening tabs after an upgrade reload", () => {
  it("is asked for once by the page that reloaded, then forgotten", () => {
    expect(WebSocketClient.takeResumeAfterUpgrade()).toBe(false);
    WebSocketClient.markResumeAfterUpgrade();
    expect(WebSocketClient.takeResumeAfterUpgrade()).toBe(true);
    expect(WebSocketClient.takeResumeAfterUpgrade()).toBe(false);
  });
});

describe("upgrade reload opt-in", () => {
  afterEach(() => {
    delete (window as any).__TAURI__;
    delete (window as any).__LIVE_FRONTEND__;
  });

  function handshake(): Record<string, unknown> {
    const { socket } = connectedClient();
    return JSON.parse(socket.sent.find((m) => m.includes(MessageType.SET_PROJECT))!);
  }

  it("asks to be reloaded on upgrade when the backend serves the page", () => {
    expect(handshake().reloadOnUpgrade).toBe(true);
  });

  it("does not ask in a desktop window running the interface built into the app", () => {
    (window as any).__TAURI__ = true;
    expect(handshake().reloadOnUpgrade).toBeUndefined();
  });

  it("asks in a desktop window whose shell loader fetched the page from the backend", () => {
    (window as any).__TAURI__ = true;
    (window as any).__LIVE_FRONTEND__ = true;
    expect(handshake().reloadOnUpgrade).toBe(true);
  });
});

describe("build identity", () => {
  const announceUpdate = WebSocketClient.onBuildChanged;

  beforeEach(() => {
    WebSocketClient.resetKnownBuild();
    WebSocketClient.onBuildChanged = announceUpdate;
  });

  const connectWith = (versions: { buildVersion?: string; frontendVersion?: string }) => {
    const { socket } = connectedClient();
    socket.simulateMessage({ type: MessageType.CONNECTED, workingDir: "/proj", ...versions });
  };

  it("leaves the page alone when an upgrade changed only the backend", () => {
    const changes: string[] = [];
    WebSocketClient.onBuildChanged = (_from, to) => changes.push(to);
    connectWith({ buildVersion: "aaa", frontendVersion: "ui-1" });
    connectWith({ buildVersion: "bbb", frontendVersion: "ui-1" });
    expect(changes).toEqual([]);
  });

  it("notices a new interface even when the backend build id is unchanged", () => {
    const changes: string[] = [];
    WebSocketClient.onBuildChanged = (_from, to) => changes.push(to);
    connectWith({ buildVersion: "aaa", frontendVersion: "ui-1" });
    connectWith({ buildVersion: "aaa", frontendVersion: "ui-2" });
    expect(changes).toEqual(["ui-2"]);
  });

  it("announces a new interface instead of reloading the page", () => {
    const reload = vi.fn();
    const location = Object.getOwnPropertyDescriptor(window, "location")!;
    Object.defineProperty(window, "location", { configurable: true, value: { ...window.location, reload } });
    try {
      let announced = 0;
      const stop = WebSocketClient.onUpdateReady(() => announced++);
      connectWith({ buildVersion: "aaa", frontendVersion: "ui-1" });
      expect(WebSocketClient.isUpdateReady()).toBe(false);

      connectWith({ buildVersion: "bbb", frontendVersion: "ui-2" });
      expect(WebSocketClient.isUpdateReady()).toBe(true);
      expect(announced).toBe(1);
      expect(reload).not.toHaveBeenCalled();

      // The reload the user asks for reopens their tabs without the start screen.
      WebSocketClient.reloadForUpdate();
      expect(reload).toHaveBeenCalledTimes(1);
      expect(WebSocketClient.takeResumeAfterUpgrade()).toBe(true);
      stop();
    } finally {
      Object.defineProperty(window, "location", location);
    }
  });

  it("judges a backend that reports no interface identity by its build id", () => {
    const changes: Array<[string, string]> = [];
    WebSocketClient.onBuildChanged = (from, to) => changes.push([from, to]);

    const client = new WebSocketClient("ws://test/ws");
    client.sendSetProject("/proj", { sessionId: "tab-1" });
    client.connect();
    const first = FakeWebSocket.instances[0]!;
    first.simulateOpen();
    first.simulateMessage({ type: MessageType.CONNECTED, workingDir: "/proj", buildVersion: "aaa" });
    // Another tab on the same page, same build: nothing happens.
    const other = new WebSocketClient("ws://test/ws");
    other.sendSetProject("/proj", { sessionId: "tab-2" });
    other.connect();
    const second = FakeWebSocket.instances[1]!;
    second.simulateOpen();
    second.simulateMessage({ type: MessageType.CONNECTED, workingDir: "/proj", buildVersion: "aaa" });
    expect(changes).toEqual([]);

    first.simulateClose();
    vi.advanceTimersByTime(5000);
    const next = FakeWebSocket.instances[2]!;
    next.simulateOpen();
    next.simulateMessage({ type: MessageType.CONNECTED, workingDir: "/proj", buildVersion: "bbb" });
    expect(changes).toEqual([["aaa", "bbb"]]);
  });

  it("ignores a connected message that carries no build id", () => {
    const changes: string[] = [];
    WebSocketClient.onBuildChanged = (_from, to) => changes.push(to);
    const { socket } = connectedClient();
    socket.simulateMessage({ type: MessageType.CONNECTED, workingDir: "/proj", buildVersion: "aaa" });
    socket.simulateMessage({ type: MessageType.CONNECTED, workingDir: "/proj" });
    expect(changes).toEqual([]);
  });

  it("treats the upgrading notice as handled", () => {
    const { socket } = connectedClient();
    expect(() => socket.simulateMessage({ type: MessageType.UPGRADING })).not.toThrow();
  });
});

describe("liveness probe", () => {
  it("pings when connected and is satisfied by a pong", () => {
    const { client, socket } = connectedClient();
    client.probeLiveness();
    const ping = socket.sentJson().find((m) => m.type === MessageType.PING);
    expect(ping).toBeDefined();

    socket.simulateMessage({ type: MessageType.PONG, t: ping.t });
    vi.advanceTimersByTime(10_000);
    expect(socket.closed).toBe(false);
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it("treats an unanswered ping as a dead socket and reconnects", () => {
    const { client, socket } = connectedClient();
    client.probeLiveness();
    vi.advanceTimersByTime(3000);
    expect(socket.closed).toBe(true);
    expect(FakeWebSocket.instances).toHaveLength(2);
  });

  it("reconnects immediately when waiting out a backoff", () => {
    const { client, socket } = connectedClient();
    socket.simulateClose();
    expect(FakeWebSocket.instances).toHaveLength(1);
    client.probeLiveness();
    expect(FakeWebSocket.instances).toHaveLength(2);
  });

  it("does nothing for a client the tab has closed", () => {
    const { client } = connectedClient();
    client.disconnect();
    client.probeLiveness();
    vi.advanceTimersByTime(10_000);
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it("runs on page foreground", () => {
    const { socket } = connectedClient();
    Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
    expect(socket.sentJson().some((m) => m.type === MessageType.PING)).toBe(true);
  });
});
