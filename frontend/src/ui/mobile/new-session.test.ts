// @vitest-environment happy-dom
import { describe, expect, it, vi } from "vitest";
import type { ProjectsListing } from "../../local/project-picker";
import { NewSessionScreen } from "./new-session";

const listing: ProjectsListing = {
  root: "/home/u/projects",
  projects: [
    { name: "cade", path: "/home/u/projects/cade", modified: 0, handoffs: 0 },
    { name: "airplai", path: "/home/u/projects/airplai", modified: 0, handoffs: 2 },
  ],
  agents: [
    { id: "claude-code", name: "Claude Code", available: true, default: true },
    { id: "codex", name: "Codex", available: true, default: false },
  ],
};

function setup(load: () => Promise<ProjectsListing | null>, remembered: string | null = null) {
  const onCreate = vi.fn();
  const screen = new NewSessionScreen({
    loadProjects: load,
    rememberedAgent: () => remembered,
    onCreate,
    onBack: vi.fn(),
  });
  const labels = () => [...screen.element.querySelectorAll(".option-label")].map((e) => e.textContent);
  const tap = (label: string) =>
    [...screen.element.querySelectorAll<HTMLElement>(".option")]
      .find((e) => e.querySelector(".option-label")!.textContent === label)!
      .click();
  const meta = (label: string) =>
    [...screen.element.querySelectorAll<HTMLElement>(".option")]
      .find((e) => e.querySelector(".option-label")!.textContent === label)!
      .querySelector(".option-meta")?.textContent;
  return { screen, onCreate, labels, tap, meta };
}

describe("starting a session from the phone", () => {
  it("lists the projects and starts one with the remembered agent", async () => {
    const { screen, onCreate, labels, tap, meta } = setup(async () => listing, "codex");
    await screen.load();
    expect(labels()).toEqual(["[agent]", "cade", "airplai"]);
    expect(meta("[agent]")).toBe("Codex");
    tap("airplai");
    expect(onCreate).toHaveBeenCalledWith("/home/u/projects/airplai", "codex");
  });

  it("switches the agent with a tap", async () => {
    const { screen, onCreate, tap, meta } = setup(async () => listing);
    await screen.load();
    expect(meta("[agent]")).toBe("Claude Code");
    tap("[agent]");
    expect(meta("[agent]")).toBe("Codex");
    tap("cade");
    expect(onCreate).toHaveBeenCalledWith("/home/u/projects/cade", "codex");
  });

  it("offers no agent switch when only one agent is installed", async () => {
    const one = { ...listing, agents: [listing.agents[0]!, { ...listing.agents[1]!, available: false }] };
    const { screen, labels } = setup(async () => one);
    await screen.load();
    expect(labels()).toEqual(["cade", "airplai"]);
  });

  it("says when the projects could not be listed, and tries again", async () => {
    const load = vi.fn<() => Promise<ProjectsListing | null>>().mockResolvedValueOnce(null).mockResolvedValue(listing);
    const { screen, labels, tap } = setup(load);
    await screen.load();
    expect(screen.element.querySelector(".new-session-note")!.textContent).toBe("could not list projects");
    tap("[retry]");
    await vi.waitFor(() => expect(labels()).toContain("cade"));
  });
});
