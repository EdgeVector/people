// When the mailbox is read. Off unless the app asks: then a reply that is expected is looked
// for often, and an idle link is looked at rarely. The waits can be shortened for a proof.

export const TIMES = {
  fast: 1000,
  fastFor: 60 * 1000,
  slow: 5000,
  slowFor: 2 * 60 * 1000,
  slower: 30 * 1000,
  slowerFor: 4 * 60 * 1000,
  slowest: 2 * 60 * 1000,
  waitFor: 10 * 60 * 1000,
  idle: 20 * 60 * 1000,
  hiddenIdle: 30 * 60 * 1000,
  older: 30 * 1000,
  sweep: 2 * 60 * 60 * 1000,
};

/** Up to 10% shorter, so many clients do not read at the same moment. Fast stays at or under 1 s. */
export const jitter = (ms) => Math.max(1, Math.round(ms * (1 - Math.random() * 0.1)));

export class Checks {
  constructor(times) {
    this.times = { ...TIMES, ...times };
    this.expectedAt = 0;
    this.checkedAt = 0;
    this.olderAt = 0;
    this.previousAt = 0;
    this.sweptAt = 0;
    this.wake = true;
    this.hidden = globalThis.document?.visibilityState === 'hidden';
  }

  /** A send that expects an answer: look often again, starting now. */
  expect(now = Date.now()) {
    this.expectedAt = now;
    this.wake = true;
  }

  /** A join restored after a reload: keep the wait from when that request was sent. */
  restore(at) {
    if (!(at > 0)) return;
    this.expectedAt = this.expectedAt ? Math.min(this.expectedAt, at) : at;
    this.wake = true;
  }

  /** Page open, tab visible, or the app asked: the next turn reads the mailbox. */
  seen() { this.wake = true; }

  /** Nothing left to wait for: go idle. */
  rest() { this.expectedAt = 0; }

  pending(now = Date.now()) {
    return this.expectedAt > 0 && now - this.expectedAt < this.times.waitFor;
  }

  wait(now = Date.now()) {
    if (this.wake) return 0;
    const gap = this.pending(now) ? this.#pace(now) : (this.hidden ? this.times.hiddenIdle : this.times.idle);
    return jitter(Math.max(0, gap - (now - this.checkedAt)));
  }

  due(now = Date.now()) {
    return this.wake || now - this.checkedAt >= (this.pending(now) ? this.#pace(now) : (this.hidden ? this.times.hiddenIdle : this.times.idle));
  }

  /** What this turn reads. `sweep` is the two-day look; otherwise only recent periods. */
  plan(now = Date.now()) {
    const pending = this.pending(now);
    const fast = pending && now - this.expectedAt < this.times.fastFor;
    const sweep = this.wake || now - this.sweptAt >= this.times.sweep;
    return {
      sweep,
      previous: sweep || fast || (pending && now - this.previousAt >= this.times.older),
      older: sweep || this.wake || (pending && now - this.olderAt >= this.times.older),
      pending,
    };
  }

  did(plan, now = Date.now()) {
    this.checkedAt = now;
    this.wake = false;
    if (plan.previous) this.previousAt = now;
    if (plan.older) this.olderAt = now;
    if (plan.sweep) this.sweptAt = now;
  }

  #pace(now) {
    const age = now - this.expectedAt;
    if (age < this.times.fastFor) return this.times.fast;
    if (age < this.times.slowFor) return this.times.slow;
    if (age < this.times.slowerFor) return this.times.slower;
    return this.times.slowest;
  }
}
