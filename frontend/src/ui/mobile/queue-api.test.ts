// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from "vitest";
import { QUEUE_REQUEST_TIMEOUT_MS, queueApi } from "./queue-api";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const json = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(body), { status }));

describe("the queue's HTTP requests", () => {
  it("lists the sessions with their screens", async () => {
    const fetch = vi.fn((_url: string) => json({ sessions: [{ id: "s" }] }));
    vi.stubGlobal("fetch", fetch);
    expect(await queueApi.listSessions()).toEqual([{ id: "s" }]);
    expect(fetch.mock.calls[0]![0]).toMatch(/\/api\/sessions\?screens=true$/);
  });

  it("says it could not list rather than reporting no sessions", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("offline"))));
    expect(await queueApi.listSessions()).toBeNull();
    vi.stubGlobal("fetch", vi.fn(() => json({ error: "Unauthorized" }, 401)));
    expect(await queueApi.listSessions()).toBeNull();
  });

  it("gives up on a request that hangs", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", vi.fn((_url: string, init: RequestInit) =>
      new Promise((_resolve, reject) => init.signal!.addEventListener("abort", () => reject(new Error("aborted")))),
    ));
    const listed = queueApi.listSessions();
    vi.advanceTimersByTime(QUEUE_REQUEST_TIMEOUT_MS);
    expect(await listed).toBeNull();
  });

  it("fetches a page of a session's conversation, the latest or the one before an index", async () => {
    const page = { sessionId: "s", messages: [{ role: "user", text: "hi" }], start: 3, total: 4 };
    const fetch = vi.fn((_url: string) => json(page));
    vi.stubGlobal("fetch", fetch);
    expect(await queueApi.messages("s")).toEqual(page);
    expect(fetch.mock.calls[0]![0]).toMatch(/\/api\/sessions\/s\/messages$/);
    await queueApi.messages("s", 3);
    expect(fetch.mock.calls[1]![0]).toMatch(/\/api\/sessions\/s\/messages\?before=3$/);
    vi.stubGlobal("fetch", vi.fn(() => json({ error: "No such session" }, 404)));
    expect(await queueApi.messages("gone")).toBeNull();
  });

  it("requests a project file without losing any filename characters", async () => {
    const file = { path: "a & b#.png", content: "YWJj", fileType: "image", encoding: "base64" };
    const fetch = vi.fn((_url: string) => json(file));
    vi.stubGlobal("fetch", fetch);
    expect(await queueApi.file("other", file.path)).toEqual(file);
    expect(fetch.mock.calls[0]![0]).toMatch(/\/api\/sessions\/other\/file\?path=a\+%26\+b%23.png$/);
    vi.stubGlobal("fetch", vi.fn(() => json({}, 404)));
    expect(await queueApi.file("other", "gone")).toBeNull();
  });

  it("ends a session with DELETE, counting one already gone as ended", async () => {
    const fetch = vi.fn((_url: string, _init: RequestInit) => json({ status: "ended" }));
    vi.stubGlobal("fetch", fetch);
    expect(await queueApi.end("s")).toBeNull();
    expect(fetch.mock.calls[0]![0]).toMatch(/\/api\/sessions\/s$/);
    expect(fetch.mock.calls[0]![1].method).toBe("DELETE");
    vi.stubGlobal("fetch", vi.fn(() => json({ error: "No such session" }, 404)));
    expect(await queueApi.end("gone")).toBeNull();
    vi.stubGlobal("fetch", vi.fn(() => json({ error: "Unauthorized" }, 401)));
    expect(await queueApi.end("s")).toBe("CADE refused it (401)");
  });

  it("sends the displayed choices only for queued button taps", async () => {
    const fetch = vi.fn((_url: string, _init: RequestInit) => json({ ok: true }));
    vi.stubGlobal("fetch", fetch);
    const question = { title: "Which colour?", options: ["Red", "Green"] };
    await queueApi.reply("s", "Red", question);
    await queueApi.reply("s", "purple");
    expect(fetch.mock.calls.map(([, init]) => JSON.parse(init.body as string))).toEqual([
      { text: "Red", question }, { text: "purple" },
    ]);
  });

  it("posts an answer and reads back whether it went in", async () => {
    const fetch = vi.fn((_url: string, _init: RequestInit) => json({ ok: true, reason: null }));
    vi.stubGlobal("fetch", fetch);
    expect(await queueApi.answer("a b", "1", "Yes")).toBeNull();
    const [url, init] = fetch.mock.calls[0]!;
    expect(url).toMatch(/\/api\/sessions\/a%20b\/answer$/);
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ key: "1", label: "Yes" });
  });

  it("gives the backend's reason when a reply is refused, and its own when CADE cannot be reached", async () => {
    vi.stubGlobal("fetch", vi.fn(() => json({ ok: false, reason: "the session has ended" })));
    expect(await queueApi.reply("s", "hi")).toBe("the session has ended");
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("offline"))));
    expect(await queueApi.reply("s", "hi")).toMatch(/could not reach CADE/);
  });
});
