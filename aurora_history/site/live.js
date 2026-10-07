/* Bounded fresh-record checks. All state, transport and timers are injected so the
   controller can be exercised without a service or a clock. It never renders records. */
export class RevisionFollower {
  constructor({ state, check, refresh, notice, clearNotice, setTimer = (...args) => setTimeout(...args),
    clearTimer = (timer) => clearTimeout(timer), interval = 15000, maximum = 120000, timeout = 10000 }) {
    this.state = state;
    this.check = check;
    this.refresh = refresh;
    this.notice = notice;
    this.clearNotice = clearNotice;
    this.setTimer = setTimer;
    this.clearTimer = clearTimer;
    this.interval = Number.isFinite(interval) ? Math.max(1000, Math.min(60000, interval)) : 15000;
    this.maximum = Math.max(this.interval, Number.isFinite(maximum) ? Math.min(300000, maximum) : 120000);
    this.timeout = Number.isFinite(timeout) ? Math.max(1000, Math.min(30000, timeout)) : 10000;
    this.delay = this.interval;
    this.following = false;
    this.visible = true;
    this.stopped = true;
    this.running = false;
    this.refreshing = false;
    this.timer = null;
    this.request = null;
    this.deadline = null;
    this.epoch = 0;
    this.latestRequested = false;
    this.anchor = null;
  }

  start(following = this.following) {
    this.stopped = false;
    this.following = following;
    this.anchor = this.state();
    if (!following) this.notice({ type: "paused" });
    this.schedule(this.interval);
  }

  schedule(delay) {
    this.cancelTimer();
    if (this.stopped || !this.visible || this.running) return;
    this.timer = this.setTimer(() => {
      this.timer = null;
      this.poll();
    }, delay);
  }

  cancelTimer() {
    if (this.timer !== null) this.clearTimer(this.timer);
    this.timer = null;
  }

  cancelRequest() {
    this.epoch += 1;
    if (this.request) this.request.abort();
    if (this.deadline !== null) this.clearTimer(this.deadline);
    this.deadline = null;
  }

  stop() {
    this.stopped = true;
    this.cancelTimer();
    this.cancelRequest();
  }

  setVisible(visible) {
    this.visible = visible;
    if (!visible) {
      this.cancelTimer();
      this.cancelRequest();
    } else {
      this.schedule(this.interval);
    }
  }

  pause() {
    if (!this.following) return;
    this.following = false;
    this.latestRequested = false;
    if (this.refreshing) this.cancelRequest();
    if (!this.stopped) this.notice({ type: "paused" });
  }

  resume() {
    if (this.stopped) return;
    this.following = true;
    this.latestRequested = true;
    this.anchor = this.state();
    this.delay = this.interval;
    this.clearNotice();
    this.cancelTimer();
    if (this.running) this.cancelRequest();
    else return this.poll();
  }

  checkNow() {
    this.cancelTimer();
    return this.poll();
  }

  same(before, after = this.state()) {
    return ["host", "revision", "generation", "navigation", "view", "position"].every(
      (name) => before[name] === after[name],
    );
  }

  mayRefresh(before, signal) {
    return !this.stopped && this.visible && this.following && !signal.aborted
      && this.same(before) && !this.state().inspecting && this.state().visible !== false;
  }

  async poll() {
    if (this.stopped || !this.visible || this.running) return;
    this.cancelTimer();
    const before = this.state();
    if (!before.ready || before.host == null) {
      this.schedule(this.delay);
      return;
    }
    if (this.following && (before.inspecting || (this.anchor && !this.same(this.anchor, before)))) {
      this.pause();
    }
    this.running = true;
    const epoch = this.epoch;
    const controller = new AbortController();
    this.request = controller;
    const timeout = this.setTimer(() => {
      this.clearTimer(timeout);
      this.deadline = null;
      controller.abort();
    }, this.timeout);
    this.deadline = timeout;
    try {
      const latest = this.latestRequested;
      this.latestRequested = false;
      let result = latest ? { revision: null, changed: true } : await this.check(before, controller.signal);
      if (this.stopped || !this.visible || epoch !== this.epoch || !this.same(before)) return;
      if (controller.signal.aborted) throw new Error("Revision request timed out");
      if (!result || typeof result.changed !== "boolean"
        || (result.revision !== null && (!Number.isSafeInteger(result.revision) || result.revision < 1))) {
        throw new Error("Invalid revision response");
      }
      const changed = latest || (result.revision !== null && result.revision !== before.revision);
      if (!changed) {
        this.delay = result.revision == null ? Math.min(this.maximum, this.delay * 2) : this.interval;
        if (this.following) this.clearNotice();
        return;
      }
      this.delay = this.interval;
      if (this.mayRefresh(before, controller.signal)) {
        this.refreshing = true;
        const opened = await this.refresh(before, result.revision, controller.signal,
          () => this.mayRefresh(before, controller.signal));
        if (this.stopped || epoch !== this.epoch) return;
        if (opened) {
          this.anchor = this.state();
          this.clearNotice();
        } else if (this.same(before)) {
          this.delay = Math.min(this.maximum, this.delay * 2);
          this.notice({ type: "available", ...result });
        }
      } else {
        this.notice({ type: "available", ...result });
      }
    } catch (error) {
      if (!this.stopped && this.visible && epoch === this.epoch && this.same(before)) {
        this.delay = Math.min(this.maximum, this.delay * 2);
        this.notice({ type: "error" });
      }
    } finally {
      this.clearTimer(timeout);
      if (this.deadline === timeout) this.deadline = null;
      if (this.request === controller) this.request = null;
      this.running = false;
      this.refreshing = false;
      this.schedule(this.latestRequested ? 0 : this.delay);
    }
  }
}
