import { sendMobileOffer, stopMobileStream } from './api'
import { connectAuthenticatedWs } from './ws'

export const DEFAULT_VIDEO_CONSTRAINTS = {
  width: { ideal: 640, max: 640 },
  height: { ideal: 480, max: 480 },
  frameRate: { ideal: 15, max: 15 },
}

export function stopMediaStreamTracks(stream) {
  if (!stream || typeof stream.getTracks !== 'function') return
  for (const track of stream.getTracks()) {
    try {
      track.stop()
    } catch {
      // Ignore already-stopped track errors
    }
  }
}

export async function acquireMobileVideoStream({
  facingMode = 'environment',
  mediaDevices = typeof navigator !== 'undefined' ? navigator.mediaDevices : null,
} = {}) {
  if (!mediaDevices || typeof mediaDevices.getUserMedia !== 'function') {
    throw new Error(
      'Camera capture requires a secure HTTPS origin (navigator.mediaDevices.getUserMedia is unavailable).',
    )
  }

  // Hard Rule 2: Always request video-only (audio: false).
  return mediaDevices.getUserMedia({
    audio: false,
    video: {
      ...DEFAULT_VIDEO_CONSTRAINTS,
      facingMode: { ideal: facingMode },
    },
  })
}

async function waitForIceGatheringComplete(pc, timeoutMs = 4000) {
  if (!pc || pc.iceGatheringState === 'complete') return
  await new Promise((resolve) => {
    let finished = false
    const finish = () => {
      if (finished) return
      finished = true
      clearTimeout(timer)
      if (typeof pc.removeEventListener === 'function') {
        pc.removeEventListener('icegatheringstatechange', onChange)
      }
      resolve()
    }
    const onChange = () => {
      if (pc.iceGatheringState === 'complete') {
        finish()
      }
    }
    const timer = setTimeout(finish, timeoutMs)
    if (typeof pc.addEventListener === 'function') {
      pc.addEventListener('icegatheringstatechange', onChange)
    } else {
      pc.onicegatheringstatechange = onChange
    }
  })
}

async function applySenderConstraints(pc) {
  if (!pc || typeof pc.getSenders !== 'function') return
  for (const sender of pc.getSenders()) {
    if (sender?.track?.kind !== 'video' || typeof sender.getParameters !== 'function') continue
    try {
      const params = sender.getParameters() || {}
      const encodings = Array.isArray(params.encodings) && params.encodings.length ? [...params.encodings] : [{}]
      encodings[0] = {
        ...encodings[0],
        maxFramerate: 15,
        maxBitrate: 500_000,
      }
      await sender.setParameters({ ...params, encodings })
    } catch {
      // Best-effort browser compatibility
    }
  }
}

/**
 * Manages the phone-side WebRTC publisher lifecycle, control WebSocket,
 * Screen Wake Lock, and automatic reconnect backoff.
 */
export class MobilePublisherController {
  constructor({
    cameraId,
    facingMode = 'environment',
    iceServers = [],
    mediaDevices = typeof navigator !== 'undefined' ? navigator.mediaDevices : null,
    PeerConnection = typeof window !== 'undefined' ? window.RTCPeerConnection : globalThis.RTCPeerConnection,
    SessionDescription = typeof window !== 'undefined' ? window.RTCSessionDescription : globalThis.RTCSessionDescription,
    wakeLockApi = typeof navigator !== 'undefined' ? navigator.wakeLock : null,
    apiClient = { sendMobileOffer, stopMobileStream },
    wsConnector = connectAuthenticatedWs,
    onStateChange,
  }) {
    this.cameraId = cameraId
    this.facingMode = facingMode
    this.iceServers = Array.isArray(iceServers) ? iceServers : []
    this.mediaDevices = mediaDevices
    this.PeerConnection = PeerConnection
    this.SessionDescription = SessionDescription
    this.wakeLockApi = wakeLockApi
    this.apiClient = apiClient
    this.wsConnector = wsConnector
    this.onStateChange = onStateChange

    this.mediaStream = null
    this.pc = null
    this.ws = null
    this.wakeLockSentinel = null
    this.sessionId = null
    this.state = 'idle'
    this.stopping = false
    this.reconnectTimer = null
    this.heartbeatTimer = null
    this.reconnectAttempt = 0
  }

  emit(patch) {
    if (patch.state) {
      this.state = patch.state
    }
    if (this.onStateChange) {
      this.onStateChange({
        state: this.state,
        sessionId: this.sessionId,
        ...patch,
      })
    }
  }

  async _acquireWakeLock() {
    if (!this.wakeLockApi || typeof this.wakeLockApi.request !== 'function' || this.wakeLockSentinel) return
    try {
      this.wakeLockSentinel = await this.wakeLockApi.request('screen')
    } catch {
      // Non-fatal if browser denies wake lock
    }
  }

  async _releaseWakeLock() {
    const sentinel = this.wakeLockSentinel
    this.wakeLockSentinel = null
    if (sentinel && typeof sentinel.release === 'function') {
      try {
        await sentinel.release()
      } catch {
        // Ignore wake lock release errors
      }
    }
  }

  _clearTimers() {
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
    if (this.heartbeatTimer) {
      clearInterval(this.heartbeatTimer)
      this.heartbeatTimer = null
    }
  }

  async _closePeerAndSocket() {
    if (this.heartbeatTimer) {
      clearInterval(this.heartbeatTimer)
      this.heartbeatTimer = null
    }
    if (this.ws) {
      try {
        this.ws.close()
      } catch {
        // Ignore WS close failure
      }
      this.ws = null
    }
    if (this.pc) {
      try {
        this.pc.close()
      } catch {
        // Ignore PC close failure
      }
      this.pc = null
    }
  }

  async start(existingStream = null) {
    if (!this.PeerConnection) {
      throw new Error('WebRTC is not supported by this browser.')
    }
    this.stopping = false
    this.reconnectAttempt = 0
    this.emit({ state: 'connecting', error: null, endReason: null })

    if (existingStream) {
      this.mediaStream = existingStream
    } else if (!this.mediaStream) {
      this.mediaStream = await acquireMobileVideoStream({
        facingMode: this.facingMode,
        mediaDevices: this.mediaDevices,
      })
    }

    await this._acquireWakeLock()
    await this._negotiate({ isResume: false })
    return { stream: this.mediaStream, sessionId: this.sessionId }
  }

  async _negotiate({ isResume }) {
    if (this.stopping) return
    await this._closePeerAndSocket()

    const pc = new this.PeerConnection({ iceServers: this.iceServers })
    this.pc = pc

    const videoTracks = this.mediaStream?.getVideoTracks ? this.mediaStream.getVideoTracks() : []
    if (videoTracks.length === 0) {
      throw new Error('No camera video track available.')
    }
    pc.addTrack(videoTracks[0], this.mediaStream)
    await applySenderConstraints(pc)

    const handleConnectionChange = () => {
      if (this.pc !== pc || this.stopping) return
      const conn = pc.connectionState || pc.iceConnectionState
      if (conn === 'failed' || conn === 'disconnected') {
        this._scheduleReconnect(conn)
      }
    }
    if (typeof pc.addEventListener === 'function') {
      pc.addEventListener('connectionstatechange', handleConnectionChange)
      pc.addEventListener('iceconnectionstatechange', handleConnectionChange)
    } else {
      pc.onconnectionstatechange = handleConnectionChange
      pc.oniceconnectionstatechange = handleConnectionChange
    }

    const offer = await pc.createOffer()
    await pc.setLocalDescription(offer)
    await waitForIceGatheringComplete(pc)

    const answer = await this.apiClient.sendMobileOffer(this.cameraId, {
      sdp: pc.localDescription.sdp,
      type: pc.localDescription.type,
      facing_mode: this.facingMode,
      session_id: isResume ? this.sessionId : null,
    })

    if (this.stopping) {
      try {
        pc.close()
      } catch {
        // Ignore
      }
      return
    }

    this.sessionId = answer.session_id
    const desc = this.SessionDescription
      ? new this.SessionDescription({ sdp: answer.sdp, type: answer.type })
      : { sdp: answer.sdp, type: answer.type }
    await pc.setRemoteDescription(desc)

    this.reconnectAttempt = 0
    this.emit({
      state: 'connecting',
      sessionId: this.sessionId,
      reconnectCount: answer.reconnect_count || 0,
    })

    await this._openControlSocket(answer.session_id)
  }

  async _openControlSocket(sessionId) {
    try {
      const ws = await this.wsConnector({
        purpose: 'mobile',
        sessionId,
        path: `/ws/mobile/${encodeURIComponent(sessionId)}`,
        onMessage: (msg) => {
          if (msg.type === 'state_changed') {
            this.emit({
              state: msg.state === 'connected' ? 'live' : msg.state,
              summary: msg.stream,
              reason: msg.reason,
            })
          } else if (msg.type === 'session_ended') {
            this.stop({ notifyServer: false, endReason: msg.reason || 'ended_by_server' })
          }
        },
        onClose: () => {
          if (!this.stopping && this.ws === ws && this.state !== 'idle') {
            this.ws = null
          }
        },
      })
      if (this.stopping) {
        ws.close()
        return
      }
      this.ws = ws
      this.heartbeatTimer = setInterval(() => {
        if (this.ws && this.ws.readyState === 1) {
          this.ws.send(JSON.stringify({ type: 'heartbeat' }))
        }
      }, 10000)
    } catch {
      // Control WS is supplementary; WebRTC media + HTTP offer/stop continue cleanly
    }
  }

  _scheduleReconnect(reason) {
    if (this.stopping || this.reconnectTimer) return
    const delays = [2000, 4000, 8000, 15000]
    if (this.reconnectAttempt >= delays.length) {
      this.stop({ notifyServer: true, endReason: `reconnect_exhausted_${reason}` })
      return
    }
    const waitMs = delays[this.reconnectAttempt]
    this.reconnectAttempt += 1
    this.emit({ state: 'reconnecting', reason: `transport_${reason}` })

    this.reconnectTimer = setTimeout(async () => {
      this.reconnectTimer = null
      if (this.stopping) return
      try {
        await this._negotiate({ isResume: Boolean(this.sessionId) })
      } catch (err) {
        if (err?.code === 'CAMERA_IN_USE' || err?.status === 403 || err?.status === 409) {
          await this.stop({ notifyServer: false, endReason: err.message })
        } else {
          this._scheduleReconnect('retry_failed')
        }
      }
    }, waitMs)
  }

  async stop({ notifyServer = true, endReason = null, keepalive = false } = {}) {
    if (this.stopping && this.state === 'idle') return
    this.stopping = true
    this._clearTimers()

    const sid = this.sessionId
    this.sessionId = null

    await this._closePeerAndSocket()
    stopMediaStreamTracks(this.mediaStream)
    this.mediaStream = null
    await this._releaseWakeLock()

    if (notifyServer) {
      try {
        await this.apiClient.stopMobileStream(this.cameraId, sid, { keepalive })
      } catch {
        // Ignore network failure during teardown
      }
    }

    this.emit({ state: 'idle', sessionId: null, endReason })
  }
}
