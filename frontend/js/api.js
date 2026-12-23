// WebSocket link to the backend: request/response plus pushed events.
export class ApiError extends Error {
  constructor({ message, code, hint }) { super(message); this.code = code; this.hint = hint; }
}

export class Api {
  #ws; #next = 1; #pending = new Map(); #listeners = new Set(); #delay = 500; #timer;
  online = false;

  /** listener(event, data, targetId); also receives 'online' and 'offline'. */
  listen(fn) { this.#listeners.add(fn); }
  #emit(event, data = null, target = null) { for (const fn of this.#listeners) fn(event, data, target); }

  connect() {
    clearTimeout(this.#timer);
    const ws = this.#ws = new WebSocket(`ws://${location.host}/ws`);
    ws.onmessage = ({ data }) => {
      const msg = JSON.parse(data);
      if (msg.event) {
        if (msg.event === 'hello') { this.online = true; this.#delay = 500; }
        return this.#emit(msg.event, msg.data, msg.target);
      }
      const call = this.#pending.get(msg.id);
      this.#pending.delete(msg.id);
      if (msg.error) call?.reject(new ApiError(msg.error)); else call?.resolve(msg.result);
    };
    ws.onclose = () => {
      this.online = false;
      for (const call of this.#pending.values()) {
        call.reject(new ApiError({ message: 'The backend is not reachable', code: 'OFFLINE', hint: 'Run ./start.sh in Termux.' }));
      }
      this.#pending.clear();
      this.#emit('offline');
      this.#timer = setTimeout(() => this.connect(), this.#delay);
      this.#delay = Math.min(this.#delay * 1.7, 8000);
    };
  }

  retryNow() { if (!this.online && this.#ws?.readyState !== WebSocket.CONNECTING) this.connect(); }

  call(method, params = {}) {
    if (!this.online) {
      return Promise.reject(new ApiError({ message: 'The backend is not reachable', code: 'OFFLINE', hint: 'Run ./start.sh in Termux.' }));
    }
    const id = this.#next++;
    return new Promise((resolve, reject) => {
      this.#pending.set(id, { resolve, reject });
      this.#ws.send(JSON.stringify({ id, method, params }));
    });
  }
}
