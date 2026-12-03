export class RecordingPanel {
  constructor(config) {
    this.config = config; this.current = null; this.joined = false; this.busy = false;
    this.root = document.querySelector('[data-recording]');
    this.state = document.getElementById('recording-state');
    this.error = document.getElementById('recording-error');
    this.checkbox = document.getElementById('recording-agree');
    this.allow = document.getElementById('recording-allow');
    this.stopButton = document.getElementById('recording-stop');
    this.form = document.getElementById('recording-consent-form');
    this.form.addEventListener('submit', event => { event.preventDefault(); if (this.checkbox.checked) this.act('agree'); });
    this.stopButton.addEventListener('click', () => this.act('withdraw'));
    this.refresh(); this.timer = setInterval(() => this.refresh(), 2000);
  }
  open(item = this.current) { return item && ['awaiting','queued','connecting','recording','stopping','processing'].includes(item.status); }
  mediaConnected(value) { this.joined = value; if (!value) this.mediaRecording(false); this.refresh(); }
  mediaRecording(value) { this.sdkRecording = value; this.updateIndicator(); }
  updateIndicator() { for (const id of ['recorder-live','recorder-indicator']) document.getElementById(id).hidden = !(this.sdkRecording || this.current?.status === 'recording'); }
  render(data) {
    const wasOpen = this.open();
    if (data.current?.id !== this.current?.id) this.checkbox.checked = false;
    this.current = data.current;
    this.updateIndicator();
    this.state.textContent = this.current?.label || this.config.labels.none;
    const mine = Boolean(this.open() && this.current.mine), other = Boolean(this.open() && this.current.other);
    if (mine) this.checkbox.checked = true;
    else if (wasOpen && !this.open()) this.checkbox.checked = false;
    document.getElementById('recording-consents').textContent = `${this.config.labels.you}: ${mine ? this.config.labels.agreed : this.config.labels.waiting} · ${this.config.labels.other}: ${other ? this.config.labels.agreed : this.config.labels.waiting}`;
    this.allow.disabled = this.busy || !this.joined || !data.canAgree;
    this.checkbox.disabled = this.allow.disabled;
    this.stopButton.disabled = this.busy || !data.canStop;
    this.root.dataset.recordingState = this.current?.status || 'none';
  }
  async refresh() {
    try {
      const response = await fetch(this.config.statusUrl, {credentials:'same-origin', cache:'no-store'});
      if (!response.ok || response.redirected) throw new Error('status');
      this.render(await response.json());
    } catch (_) {
      this.state.textContent = this.config.labels.unavailable;
      this.allow.disabled = this.checkbox.disabled = true;
    }
  }
  body(action) {
    const body = new URLSearchParams({action, csrfmiddlewaretoken:this.form.querySelector('[name=csrfmiddlewaretoken]').value});
    if (this.open()) body.set('recording_id',this.current.id);
    if (action === 'agree') body.set('agree','yes');
    return body;
  }
  async act(action) {
    if (this.busy) return;
    this.busy = true; this.allow.disabled = this.stopButton.disabled = true; this.error.hidden = true;
    let publicMessage = this.config.labels.unavailable;
    try {
      const response = await fetch(this.config.actionUrl,{method:'POST',credentials:'same-origin',cache:'no-store',body:this.body(action)});
      const data = await response.json();
      if (!response.ok || response.redirected) { publicMessage = data.error || publicMessage; throw new Error('action'); }
      this.checkbox.checked = false; this.render(data);
    } catch (_) { this.error.textContent = publicMessage; this.error.hidden = false; }
    finally { this.busy = false; await this.refresh(); }
  }
  async leave() { if (this.open()) await this.act('withdraw'); this.joined = false; this.mediaRecording(false); }
  pagehide() {
    clearInterval(this.timer);
    if (this.open()) navigator.sendBeacon(this.config.actionUrl,this.body('withdraw'));
  }
}
