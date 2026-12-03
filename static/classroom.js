import {Room, RoomEvent, Track} from './vendor/livekit.js';
import {Whiteboard} from './whiteboard.js';
import {RecordingPanel} from './recordings.js';

const root = document.querySelector('[data-classroom]');
const config = JSON.parse(document.getElementById('classroom-config').textContent);
const labels = config.labels;
const board = new Whiteboard(config.board);
const recording = new RecordingPanel(config.recording);
const join = document.getElementById('join-classroom');
const mic = document.getElementById('toggle-mic');
const camera = document.getElementById('toggle-camera');
const leave = document.getElementById('leave-classroom');
const sound = document.getElementById('enable-sound');
const state = document.getElementById('connection-state');
const alertBox = document.getElementById('classroom-alert');
const grid = document.getElementById('video-grid');
const waiting = document.getElementById('waiting-tile');
const localTile = root.querySelector('[data-local-tile]');
const audioContainer = document.getElementById('remote-audio');
const audioSelect = document.getElementById('audio-device');
const videoSelect = document.getElementById('video-device');
let room = null, checkTimer = null, deadlineTimer = null, failures = 0, connecting = false;

function showError(message) {
  alertBox.textContent = message;
  alertBox.hidden = !message;
}

function controls(connected) {
  for (const button of [mic, camera, leave]) button.disabled = !connected;
  mic.textContent = room?.localParticipant.isMicrophoneEnabled ? labels.micOff : labels.micOn;
  camera.textContent = room?.localParticipant.isCameraEnabled ? labels.cameraOff : labels.cameraOn;
  audioSelect.disabled = !connected || !room?.localParticipant.isMicrophoneEnabled;
  videoSelect.disabled = !connected || !room?.localParticipant.isCameraEnabled;
}

function remoteTile(participant) {
  let tile = document.getElementById(`participant-${participant.identity}`);
  if (tile) return tile;
  tile = document.createElement('article');
  tile.className = 'video-tile';
  tile.id = `participant-${participant.identity}`;
  const placeholder = document.createElement('div');
  placeholder.className = 'video-placeholder';
  const icon = document.createElement('span');
  icon.textContent = '◎';
  const note = document.createElement('p');
  note.textContent = labels.cameraDisabled;
  placeholder.append(icon, note);
  const name = document.createElement('div');
  name.className = 'video-name';
  const isolated = document.createElement('bdi');
  isolated.textContent = config.participants[participant.identity] || labels.unknown;
  name.append(isolated);
  tile.append(placeholder, name);
  grid.append(tile);
  waiting.hidden = true;
  return tile;
}

function attachTrack(track, participant, isLocal = false) {
  if (track.kind === Track.Kind.Audio && isLocal) return;
  const element = track.attach();
  element.dataset.trackSid = track.sid || '';
  if (track.kind === Track.Kind.Video) {
    const tile = isLocal ? localTile : remoteTile(participant);
    tile.querySelectorAll('video').forEach(previous => previous.remove());
    element.autoplay = true;
    element.playsInline = true;
    element.muted = true;
    tile.append(element);
    tile.classList.add('has-video');
  } else {
    audioContainer.append(element);
    element.autoplay = true;
    element.play().catch(() => { sound.hidden = false; });
  }
}

function removeTrack(track) {
  for (const element of track.detach()) {
    const tile = element.closest('.video-tile');
    element.remove();
    if (tile && !tile.querySelector('video')) tile.classList.remove('has-video');
  }
}

async function devices() {
  // Device enumeration follows an explicit camera/microphone action; it does not
  // request permission during the initial page load or join.
  for (const [kind, select] of [['audioinput', audioSelect], ['videoinput', videoSelect]]) {
    const entries = await Room.getLocalDevices(kind, false);
    const previous = select.value;
    select.replaceChildren();
    for (const entry of entries) {
      const option = document.createElement('option');
      option.value = entry.deviceId;
      option.textContent = entry.label || (kind === 'audioinput' ? labels.micOn : labels.cameraOn);
      select.append(option);
    }
    if ([...select.options].some(option => option.value === previous)) select.value = previous;
  }
  controls(Boolean(room && room.state === 'connected'));
}

function cleanUp() {
  recording.mediaConnected(false);
  board.stop();
  clearInterval(checkTimer);
  clearTimeout(deadlineTimer);
  checkTimer = deadlineTimer = null;
  audioContainer.replaceChildren();
  grid.querySelectorAll('.video-tile:not([data-local-tile])').forEach(tile => tile.remove());
  localTile.querySelectorAll('video').forEach(video => video.remove());
  localTile.classList.remove('has-video');
  waiting.hidden = false;
  join.disabled = false;
  sound.hidden = true;
  controls(false);
}

async function disconnect(message = labels.left) {
  await recording.leave();
  const previous = room;
  room = null;
  if (previous) await previous.disconnect(true);
  cleanUp();
  state.textContent = labels.disconnected;
  if (message) showError(message);
}

async function checkAccess() {
  try {
    const response = await fetch(config.statusUrl, {credentials: 'same-origin', cache: 'no-store'});
    if (!response.ok || response.redirected) throw new Error('status');
    const status = await response.json();
    failures = 0;
    if (!status.allowed) await disconnect(status.message || labels.closed);
  } catch (_) {
    failures += 1;
    if (failures >= 3) await disconnect(labels.offline);
  }
}

document.getElementById('join-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (room || connecting) return;
  connecting = true;
  let publicError = labels.joinError;
  join.disabled = true;
  showError('');
  state.textContent = labels.connecting;
  try {
    const response = await fetch(config.accessUrl, {method: 'POST', credentials: 'same-origin', cache: 'no-store', headers: {'X-CSRFToken': event.currentTarget.querySelector('[name=csrfmiddlewaretoken]').value, 'Accept': 'application/json'}});
    if (response.redirected) throw new Error(labels.joinError);
    const access = await response.json();
    if (!response.ok) { publicError = access.error || labels.joinError; throw new Error('access'); }
    // Dual PeerConnection mode avoids reconfiguring an already created peer on
    // browser engines that reject the SDK's newer offer-with-join path.
    const active = new Room({adaptiveStream: true, dynacast: true, disconnectOnPageLeave: true, singlePeerConnection: false});
    room = active;
    active.on(RoomEvent.ParticipantConnected, participant => remoteTile(participant));
    active.on(RoomEvent.ParticipantDisconnected, participant => {
      document.getElementById(`participant-${participant.identity}`)?.remove();
      waiting.hidden = active.remoteParticipants.size > 0;
    });
    active.on(RoomEvent.TrackSubscribed, (track, publication, participant) => attachTrack(track, participant));
    active.on(RoomEvent.TrackUnsubscribed, track => removeTrack(track));
    active.on(RoomEvent.LocalTrackPublished, publication => { if (publication.track) attachTrack(publication.track, active.localParticipant, true); controls(true); });
    active.on(RoomEvent.LocalTrackUnpublished, publication => { if (publication.track) removeTrack(publication.track); controls(true); });
    active.on(RoomEvent.TrackMuted, (publication, participant) => {
      if (publication.kind === Track.Kind.Video) (participant.isLocal ? localTile : document.getElementById(`participant-${participant.identity}`))?.classList.remove('has-video');
      controls(active.state === 'connected');
    });
    active.on(RoomEvent.TrackUnmuted, (publication, participant) => {
      if (publication.kind === Track.Kind.Video && publication.track) attachTrack(publication.track, participant, participant.isLocal);
      controls(active.state === 'connected');
    });
    active.on(RoomEvent.ConnectionStateChanged, value => {
      state.textContent = value === 'connected' ? labels.connected : value === 'connecting' ? labels.connecting : value === 'reconnecting' ? labels.reconnecting : labels.disconnected;
      controls(value === 'connected');
    });
    active.on(RoomEvent.Disconnected, () => { if (room === active) { room = null; cleanUp(); } state.textContent = labels.disconnected; });
    active.on(RoomEvent.AudioPlaybackStatusChanged, () => { sound.hidden = active.canPlaybackAudio; });
    active.on(RoomEvent.RecordingStatusChanged, value => recording.mediaRecording(value));
    await active.connect(access.url, access.token, {autoSubscribe: true});
    if (room !== active) { await active.disconnect(true); return; }
    for (const participant of active.remoteParticipants.values()) remoteTile(participant);
    controls(true);
    board.start();
    recording.mediaConnected(true);
    recording.mediaRecording(active.isRecording);
    checkTimer = setInterval(checkAccess, 5000);
    deadlineTimer = setTimeout(() => disconnect(labels.closed), Math.max(0, new Date(access.closes_at).getTime() - Date.now()));
  } catch (error) {
    // Developer diagnostic: remove any JWT from provider errors before logging.
    console.warn('Classroom connection failed', error.name, String(error.message || '').replace(/[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+/g, '[redacted]'));
    await disconnect(publicError);
  } finally {
    connecting = false;
  }
});

async function toggleDevice(kind) {
  if (!room) return;
  const button = kind === 'audio' ? mic : camera;
  button.disabled = true;
  try {
    showError('');
    if (kind === 'audio') await room.localParticipant.setMicrophoneEnabled(!room.localParticipant.isMicrophoneEnabled);
    else await room.localParticipant.setCameraEnabled(!room.localParticipant.isCameraEnabled);
    await devices();
  } catch (error) {
    showError(error.name === 'NotAllowedError' ? labels.permissionDenied : labels.deviceError);
  } finally { controls(Boolean(room && room.state === 'connected')); }
}

mic.addEventListener('click', () => toggleDevice('audio'));
camera.addEventListener('click', () => toggleDevice('video'));
leave.addEventListener('click', () => disconnect());
sound.addEventListener('click', () => room?.startAudio().catch(() => showError(labels.deviceError)));
for (const [kind, select] of [['audioinput', audioSelect], ['videoinput', videoSelect]]) {
  select.addEventListener('change', async () => {
    if (!room || !select.value) return;
    try { await room.switchActiveDevice(kind, select.value); showError(''); }
    catch (_) { showError(labels.deviceError); }
  });
}
window.addEventListener('pagehide', () => { recording.pagehide(); board.stop(); room?.disconnect(true); });
