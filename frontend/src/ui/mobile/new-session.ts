/**
 * Start a session from the phone: pick a project, and the agent it runs.
 *
 * The desktop's project picker is a keyboard overlay built for a wide
 * window; this is the same choice as the phone's menu rows. The projects
 * come most recently worked on first, which is nearly always the one wanted.
 */

import { MenuNav, escapeHtml } from "@core/ui/menu-nav";
import { ago, initialAgent, nextAgent, type AgentInfo } from "../../local/picker-model";
import type { ProjectsListing } from "../../local/project-picker";
import type { MobileScreen } from "./screen-manager";
import { setupSwipeBack } from "./swipe-back";

export interface NewSessionCallbacks {
  /** The projects and agents; null when they could not be fetched. */
  loadProjects: () => Promise<ProjectsListing | null>;
  /** The agent picked last time, if any. */
  rememberedAgent: () => string | null;
  /** Start a session in `path` running `agent` (null for the backend's default). */
  onCreate: (path: string, agent: string | null) => void;
  onBack: () => void;
}

type Loaded = { kind: "loading" } | { kind: "failed" } | { kind: "ready"; listing: ProjectsListing };

export class NewSessionScreen implements MobileScreen {
  readonly element: HTMLElement;
  private body: HTMLElement;
  private state: Loaded = { kind: "loading" };
  private agent: string | null = null;
  private optionEls: HTMLElement[] = [];
  private actions: (() => void)[] = [];
  private nav: MenuNav;
  private boundKeyHandler: ((e: KeyboardEvent) => void) | null = null;
  private cleanupSwipe: (() => void) | null = null;

  constructor(private callbacks: NewSessionCallbacks) {
    this.element = document.createElement("div");
    this.element.className = "mobile-screen mobile-new-session";
    this.body = document.createElement("div");
    this.body.className = "mobile-screen-body";
    this.element.appendChild(this.body);

    this.nav = new MenuNav({
      getOptions: () => this.optionEls,
      onSelect: (i) => this.actions[i]?.(),
      onBack: () => this.callbacks.onBack(),
      onCancel: () => this.callbacks.onBack(),
    });
  }

  /** Fetch the projects and draw them; also what [retry] does. */
  async load(): Promise<void> {
    this.state = { kind: "loading" };
    this.render();
    const listing = await this.callbacks.loadProjects();
    if (listing) {
      this.state = { kind: "ready", listing };
      this.agent = initialAgent(listing.agents, this.callbacks.rememberedAgent());
    } else {
      this.state = { kind: "failed" };
    }
    this.render();
  }

  render(): void {
    this.body.replaceChildren();
    this.optionEls = [];
    this.actions = [];
    const list = document.createElement("div");
    list.className = "options-list";
    this.body.appendChild(list);

    if (this.state.kind === "loading") {
      this.addNote(list, "listing projects…");
    } else if (this.state.kind === "failed") {
      this.addNote(list, "could not list projects");
      this.addOption(list, "[retry]", "", () => void this.load());
    } else {
      const { agents, projects } = this.state.listing;
      if (agents.filter((a) => a.available).length > 1) {
        this.addSection(list, "agent");
        this.addOption(list, "[agent]", agentName(agents, this.agent), () => {
          this.agent = nextAgent(agents, this.agent);
          this.render();
        });
      }
      this.addSection(list, "new session in");
      if (projects.length === 0) this.addNote(list, "no projects found");
      const now = Date.now() / 1000;
      for (const project of projects) {
        this.addOption(list, project.name, ago(project.modified, now), () =>
          this.callbacks.onCreate(project.path, this.agent),
        );
      }
    }

    this.nav.reset();
    this.nav.renderSelection();
    this.nav.wireClickHandlers();
  }

  private addSection(container: HTMLElement, title: string): void {
    const label = document.createElement("div");
    label.className = "section-label";
    label.textContent = title;
    container.appendChild(label);
  }

  private addNote(container: HTMLElement, text: string): void {
    const note = document.createElement("div");
    note.className = "new-session-note";
    note.textContent = text;
    container.appendChild(note);
  }

  private addOption(container: HTMLElement, label: string, meta: string, action: () => void): void {
    const el = document.createElement("div");
    el.className = "option";
    el.innerHTML =
      `<span class="option-label">${escapeHtml(label)}</span>` +
      (meta ? `<span class="option-meta">${escapeHtml(meta)}</span>` : "");
    container.appendChild(el);
    this.optionEls.push(el);
    this.actions.push(action);
  }

  onShow(): void {
    this.render();
    this.boundKeyHandler = (e: KeyboardEvent) => {
      if (this.nav.handleKeyDown(e)) {
        e.preventDefault();
        e.stopPropagation();
      }
    };
    document.addEventListener("keydown", this.boundKeyHandler, true);
    this.cleanupSwipe = setupSwipeBack(this.element, () => this.callbacks.onBack());
  }

  onHide(): void {
    if (this.boundKeyHandler) {
      document.removeEventListener("keydown", this.boundKeyHandler, true);
      this.boundKeyHandler = null;
    }
    this.cleanupSwipe?.();
    this.cleanupSwipe = null;
  }

  dispose(): void {
    this.onHide();
    this.optionEls = [];
    this.actions = [];
  }
}

function agentName(agents: AgentInfo[], id: string | null): string {
  return agents.find((a) => a.id === id)?.name ?? "default";
}
