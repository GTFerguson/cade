/**
 * Where the phone's composer sends what is typed in it.
 *
 * One box serves every session: the card in hand on the queue, a session's
 * conversation, the terminal behind them. What it is aimed at changes under
 * it (a reply is confirmed and the next card is dealt, the user goes back a
 * screen, another tab comes to the front), and once it holds text nothing in
 * the box says where that text will go. Two replies went to the wrong
 * session that way (Gary, 18 December 2026: a message for one session's
 * card went to the next card's session).
 */

export interface ComposerTarget {
  id: string;
  name: string;
}

export type SendDecision =
  /** Send to this session (null: nothing on screen takes typed text). */
  | { kind: "send"; target: ComposerTarget | null }
  /** The text was started for another session than the one now showing. */
  | { kind: "held"; writtenFor: ComposerTarget; showing: ComposerTarget };

export class ComposerRoute {
  private writtenFor: ComposerTarget | null = null;

  /** The composer started or stopped holding text, with `showing` as its target. */
  textChanged(hasText: boolean, showing: ComposerTarget | null): void {
    this.writtenFor = hasText ? showing : null;
  }

  /**
   * What to do with text sent now. Text started for one session is not sent
   * to another just because the screen moved on: it is held, the user is
   * told, and the text then counts as written for what is showing, so
   * sending it again is their decision to send it there.
   */
  decide(showing: ComposerTarget | null): SendDecision {
    const writtenFor = this.writtenFor;
    if (writtenFor && showing && writtenFor.id !== showing.id) {
      return { kind: "held", writtenFor, showing };
    }
    return { kind: "send", target: showing };
  }
}

/**
 * Whether the composer is in use, which keeps the queue's card in hand. Text
 * in the box is one sign; the keyboard up on the box is the other, because a
 * follow-up to the reply just sent is typed with nothing in the box yet, and
 * the next card dealt in that moment took it.
 */
export function composerInUse(hasText: boolean, focused: boolean, keyboardOpen: boolean): boolean {
  return hasText || (focused && keyboardOpen);
}
