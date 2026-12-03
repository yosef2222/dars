export class Whiteboard {
  constructor(config) {
    this.config = config;
    this.root = document.querySelector('[data-whiteboard]');
    this.canvas = document.getElementById('board-canvas');
    this.ctx = this.canvas.getContext('2d');
    for (const [key, id] of Object.entries({state: 'board-state', error: 'board-error', color: 'board-color', width: 'board-width', undo: 'board-undo', clear: 'board-clear', note: 'board-note', addNote: 'board-add-note', confirm: 'board-confirm'})) this[key] = document.getElementById(id);
    this.items = []; this.revision = 0; this.queue = []; this.socket = null;
    this.ready = false; this.wanted = false; this.attempts = 0; this.inFlight = null;
    this.draft = null; this.pointer = null; this.actor = null; this.canClear = false;
    this.timer = null; this.ackTimer = null;
    this.canvas.addEventListener('pointerdown', event => this.begin(event));
    this.canvas.addEventListener('pointermove', event => this.move(event));
    this.canvas.addEventListener('pointerup', event => this.finish(event));
    this.canvas.addEventListener('pointercancel', () => this.cancelDrawing());
    this.canvas.addEventListener('lostpointercapture', () => this.cancelDrawing());
    this.undo.addEventListener('click', () => this.enqueue({kind: 'undo'}));
    this.clear?.addEventListener('click', () => { this.confirm.hidden = false; document.getElementById('board-cancel-clear').focus(); });
    document.getElementById('board-cancel-clear').addEventListener('click', () => { this.confirm.hidden = true; this.clear?.focus(); });
    document.getElementById('board-confirm-clear').addEventListener('click', () => { this.confirm.hidden = true; this.enqueue({kind: 'clear'}); });
    document.getElementById('board-note-form').addEventListener('submit', event => {
      event.preventDefault();
      const text = this.note.value.trim();
      if (!text || !this.ready) return;
      this.enqueue({kind: 'text', color: this.color.value, x: /[\u0600-\u06ff]/.test(text) ? 930 : 70, y: 70 + (this.items.filter(item => item.kind === 'text').length % 14) * 34, text});
      this.note.value = '';
    });
    this.render();
  }
  status(label) {
    this.state.textContent = label;
    this.root.dataset.revision = String(this.revision); this.root.dataset.connected = String(this.ready);
    for (const element of [this.color, this.width, this.note, this.addNote]) element.disabled = !this.ready || this.queue.length >= 10;
    this.undo.disabled = !this.ready || Boolean(this.queue.length) || !this.items.some(item => item.author === this.actor);
    if (this.clear) this.clear.disabled = !this.ready || Boolean(this.queue.length) || !this.canClear || !this.items.length;
    document.getElementById('board-confirm-clear').disabled = !this.ready || Boolean(this.queue.length);
    this.canvas.setAttribute('aria-disabled', String(!this.ready));
  }
  updateStatus() { this.status(this.ready ? (this.queue.length ? this.config.labels.saving : this.config.labels.saved) : this.config.labels.connecting); }
  showError(code) { this.error.textContent = this.config.labels[code] || this.config.labels.invalid; this.error.hidden = !code; }
  start() { if (!this.wanted) { this.wanted = true; this.attempts = 0; this.connect(); } }
  connect() {
    if (!this.wanted) return;
    this.ready = false; this.inFlight = null; this.updateStatus();
    const url = new URL(this.config.path, window.location.href);
    url.protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const socket = new WebSocket(url); this.socket = socket;
    socket.onmessage = event => {
      if (this.socket !== socket) return;
      try { this.receive(JSON.parse(event.data)); } catch (_) { this.ready = false; socket.close(); }
    };
    socket.onclose = event => {
      if (this.socket !== socket) return;
      this.ready = false; this.inFlight = null; clearTimeout(this.ackTimer); this.cancelDrawing();
      if (!this.wanted) return;
      if (event.code === 4403 || this.attempts >= 6) {
        this.status(this.config.labels.offline); this.showError(event.code === 4403 ? 'denied' : 'offline'); this.wanted = false; return;
      }
      this.status(this.config.labels.connecting);
      const delay = event.code === 4429 ? 10000 : Math.min(8000, 1000 * 2 ** this.attempts++);
      this.timer = setTimeout(() => this.connect(), delay);
    };
    socket.onerror = () => {};
  }
  stop() {
    this.wanted = false; this.ready = false; clearTimeout(this.timer); clearTimeout(this.ackTimer);
    const socket = this.socket; this.socket = null; socket?.close(1000);
    this.queue = []; this.inFlight = null; this.cancelDrawing(); this.confirm.hidden = true; this.status(this.config.labels.join);
  }
  receive(message) {
    if (message.type === 'error') {
      clearTimeout(this.ackTimer); this.queue.shift(); this.inFlight = null;
      this.showError(message.code); this.render(); this.updateStatus(); this.pump(); return;
    }
    const ack = message.opId || message.ack;
    if (ack && this.queue[0]?.opId === ack) { this.queue.shift(); this.inFlight = null; clearTimeout(this.ackTimer); }
    if (message.type === 'snapshot') {
      if (message.revision < this.revision) { this.sync(); return; }
      this.items = message.items; this.revision = message.revision; this.actor = message.actor; this.canClear = message.canClear;
      this.ready = true; this.attempts = 0; this.showError(message.error || '');
    } else if (message.type === 'change') {
      if (message.revision > this.revision + 1) { this.sync(); return; }
      if (message.revision === this.revision + 1) {
        if (message.change.kind === 'add') this.items.push(message.change.item);
        else if (message.change.kind === 'remove') this.items = this.items.filter(item => item.id !== message.change.id);
        else if (message.change.kind === 'clear') this.items = [];
        this.revision = message.revision;
      }
    } else if (message.type === 'heartbeat') { if (message.revision !== this.revision) this.sync(); return; }
    this.render(); this.updateStatus(); this.pump();
  }
  sync() {
    if (this.socket?.readyState !== WebSocket.OPEN) return;
    this.ready = false; this.cancelDrawing(); this.updateStatus(); this.socket.send(JSON.stringify({type: 'sync'}));
  }
  enqueue(payload) {
    if (!this.ready || this.queue.length >= 10) { this.showError(this.ready ? 'busy' : 'offline'); return false; }
    this.showError(''); this.queue.push({type: 'apply', opId: crypto.randomUUID(), payload});
    this.render(); this.updateStatus(); this.pump();
    return true;
  }
  pump() {
    if (!this.ready || this.inFlight || !this.queue.length || this.socket?.readyState !== WebSocket.OPEN) return;
    const message = this.queue[0];
    // Retries preserve the exact UUID and request, including its first revision.
    if (message.baseRevision === undefined) message.baseRevision = this.revision;
    this.inFlight = message.opId; this.socket.send(JSON.stringify(message));
    this.ackTimer = setTimeout(() => this.socket?.close(), 8000);
  }
  point(event) {
    const rect = this.canvas.getBoundingClientRect();
    return [Math.max(0, Math.min(1000, Math.round((event.clientX - rect.left) * 1000 / rect.width))), Math.max(0, Math.min(600, Math.round((event.clientY - rect.top) * 600 / rect.height)))];
  }
  begin(event) {
    if (!this.ready || this.queue.length >= 10 || (event.pointerType === 'mouse' && event.button !== 0)) return;
    event.preventDefault(); this.pointer = event.pointerId;
    this.draft = {kind: 'stroke', color: this.color.value, width: Number(this.width.value), points: [this.point(event)]};
    this.canvas.setPointerCapture(event.pointerId); this.render();
  }
  move(event) {
    if (!this.draft || event.pointerId !== this.pointer) return;
    const point = this.point(event), previous = this.draft.points.at(-1);
    if (point[0] === previous[0] && point[1] === previous[1]) return;
    this.draft.points.push(point);
    if (this.draft.points.length >= 300) {
      if (!this.enqueue({...this.draft})) { this.cancelDrawing(); return; }
      this.draft = {kind: 'stroke', color: this.color.value, width: Number(this.width.value), points: [point]};
    }
    this.render();
  }
  finish(event) {
    if (!this.draft || event.pointerId !== this.pointer) return;
    this.move(event);
    if (!this.draft) return;
    const payload = this.draft; this.draft = null; this.pointer = null;
    if (this.canvas.hasPointerCapture(event.pointerId)) this.canvas.releasePointerCapture(event.pointerId);
    this.enqueue(payload); this.render();
  }
  cancelDrawing() { this.draft = null; this.pointer = null; this.render(); }
  draw(item, pending = false) {
    const ctx = this.ctx; ctx.save(); ctx.globalAlpha = pending ? 0.45 : 1; ctx.strokeStyle = ctx.fillStyle = item.color;
    if (item.kind === 'text') {
      ctx.font = '24px sans-serif'; ctx.direction = /[\u0600-\u06ff]/.test(item.text) ? 'rtl' : 'ltr'; ctx.textAlign = 'start'; ctx.fillText(item.text, item.x, item.y, 860);
    } else if (item.kind === 'stroke' && item.points.length) {
      ctx.lineWidth = item.width; ctx.lineCap = ctx.lineJoin = 'round'; ctx.beginPath(); ctx.moveTo(...item.points[0]);
      for (const point of item.points.slice(1)) ctx.lineTo(...point);
      if (item.points.length === 1) ctx.lineTo(item.points[0][0] + 0.1, item.points[0][1]);
      ctx.stroke();
    }
    ctx.restore();
  }
  render() {
    this.ctx.clearRect(0, 0, 1000, 600);
    for (const item of this.items) this.draw(item);
    for (const operation of this.queue) if (!this.items.some(item => item.id === operation.opId)) this.draw(operation.payload, true);
    if (this.draft) this.draw(this.draft, true);
    // Text alternatives remain readable on a narrow screen and by screen readers.
    const notes = document.getElementById('board-notes');
    notes.replaceChildren();
    for (const item of this.items.filter(item => item.kind === 'text')) {
      const entry = document.createElement('li'), text = document.createElement('bdi');
      text.textContent = item.text; entry.append(text); notes.append(entry);
    }
    document.getElementById('board-readable').hidden = !notes.childElementCount;
  }
}
