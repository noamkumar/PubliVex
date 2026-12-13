import { sendMobileOffer, stopMobileStream } from './api'
import { connectAuthenticatedWs } from './ws'

export const DEFAULT_VIDEO_CONSTRAINTS = {
  width: { ideal: 1280, max: 1280 },
  height: { ideal: 720, max: 720 },
  frameRate: { ideal: 30, max: 30 },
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
  maxWidth = DEFAULT_VIDEO_CONSTRAINTS.width.ideal,
  maxHeight = DEFAULT_VIDEO_CONSTRAINTS.height.ideal,
  maxFps = DEFAULT_VIDEO_CONSTRAINTS.frameRate.ideal,
  mediaDevices = typeof navigator !== 'undefined' ? navigator.mediaDevices : null,
} = {}) {
  if (!mediaDevices || typeof mediaDevices.getUserMedia !== 'function') {
    throw new Error(
      'Camera capture requires a secure HTTPS origin (navigator.mediaDevices.getUserMedia is unavailable).',
    )
  }

  const w = Math.max(160, Number(maxWidth) || DEFAULT_VIDEO_CONSTRAINTS.width.ideal)
  const h = Math.max(120, Number(maxHeight) || DEFAULT_VIDEO_CONSTRAINTS.height.ideal)
  const fps = Math.max(1, Number(maxFps) || DEFAULT_VIDEO_CONSTRAINTS.frameRate.ideal)

  // Hard Rule 2: Always request video-only (audio: false).
  try {
    return await mediaDevices.getUserMedia({
      audio: false,
      video: {
        width: { ideal: w, max: w },
        height: { ideal: h, max: h },
        frameRate: { ideal: fps, max: fps },
        facingMode: { ideal: facingMode },
      },
    })
  } catch (err) {
    // Portrait phone sensors (e.g. 720x1280) can reject strict max height; retry with ideal hints cleanly.
    if (err?.name === 'OverconstrainedError' || err?.name === 'ConstraintNotSatisfiedError') {
      try {
        return await mediaDevices.getUserMedia({
          audio: false,
          video: {
            width: { ideal: w },
            height: { ideal: h },
            frameRate: { ideal: fps },
            facingMode: { ideal: facingMode },
          },
        })
      } catch {
        return mediaDevices.getUserMedia({
          audio: false,
          video: { facingMode: { ideal: facingMode } },
        })
      }
    }
    throw err
  }
}

async function waitForIceGatheringComplete(pc, timeoutMs = 1500) {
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

async function applySenderConstraints(
  pc,
  { maxFramerate = 30, maxBitrate = 2_000_000, scaleResolutionDownBy = 1.0, resetScale = false } = {},
) {
  if (!pc || typeof pc.getSenders !== 'function') return
  const targetFps = Math.max(1, Number(maxFramerate) || 30)
  const targetBps = Math.max(300_000, Number(maxBitrate) || 2_000_000)
  const scaleDown = Math.max(1.0, Number(scaleResolutionDownBy) || 1.0)
  for (const sender of pc.getSenders()) {
    if (sender?.track?.kind !== 'video') continue
    if ('contentHint' in sender.track) {
      try {
        sender.track.contentHint = 'motion'
      } catch {
        // Ignore read-only contentHint in mocks
      }
    }
    if (typeof sender.getParameters !== 'function') continue
    try {
      const params = sender.getParameters() || {}
      const encodings = Array.isArray(params.encodings) && params.encodings.length ? [...params.encodings] : [{}]
      const nextEnc = {
        ...encodings[0],
        maxFramerate: targetFps,
        maxBitrate: targetBps,
      }
      if (scaleDown > 1.0) {
        nextEnc.scaleResolutionDownBy = scaleDown
      } else if (resetScale || 'scaleResolutionDownBy' in nextEnc) {
        nextEnc.scaleResolutionDownBy = 1.0
      }
      encodings[0] = nextEnc
      await sender.setParameters({
        ...params,
        // Preserve resolution on good links; keep frame continuity under congestion.
        degradationPreference: params.degradationPreference || 'maintain-resolution',
        encodings,
      })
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
    maxWidth = DEFAULT_VIDEO_CONSTRAINTS.width.ideal,
    maxHeight = DEFAULT_VIDEO_CONSTRAINTS.height.ideal,
    maxFramerate = DEFAULT_VIDEO_CONSTRAINTS.frameRate.ideal,
    maxBitrate = 2_000_000,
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
    this.maxWidth = maxWidth
    this.maxHeight = maxHeight
    this.maxFramerate = maxFramerate
    this.maxBitrate = maxBitrate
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
    this.disconnectGraceTimer = null
    this.heartbeatTimer = null
    this.statsTimer = null
    this._lastFramesEncoded = 0
    this._lastBytesSent = 0
    this._lastStatsAt = 0
    this._currentTargetBitrate = Math.max(300_000, Number(maxBitrate) || 2_000_000)
    this._currentTargetFps = Math.max(5, Number(maxFramerate) || 30)
    this._congestedTicks = 0
    this._clearTicks = 0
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
    if (this.disconnectGraceTimer) {
      clearTimeout(this.disconnectGraceTimer)
      this.disconnectGraceTimer = null
    }
    if (this.heartbeatTimer) {
      clearInterval(this.heartbeatTimer)
      this.heartbeatTimer = null
    }
    if (this.statsTimer) {
      clearInterval(this.statsTimer)
      this.statsTimer = null
    }
  }

  async _closePeerAndSocket() {
    if (this.disconnectGraceTimer) {
      clearTimeout(this.disconnectGraceTimer)
      this.disconnectGraceTimer = null
    }
    if (this.heartbeatTimer) {
      clearInterval(this.heartbeatTimer)
      this.heartbeatTimer = null
    }
    if (this.statsTimer) {
      clearInterval(this.statsTimer)
      this.statsTimer = null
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
    await applySenderConstraints(pc, { maxFramerate: this.maxFramerate, maxBitrate: this.maxBitrate })

    const handleConnectionChange = () => {
      if (this.pc !== pc || this.stopping) return
      const conn = pc.connectionState || pc.iceConnectionState
      if (conn === 'connected' || conn === 'completed') {
        if (this.disconnectGraceTimer) {
          clearTimeout(this.disconnectGraceTimer)
          this.disconnectGraceTimer = null
        }
      } else if (conn === 'failed') {
        this._scheduleReconnect(conn)
      } else if (conn === 'disconnected' && !this.disconnectGraceTimer) {
        this.disconnectGraceTimer = setTimeout(() => {
          this.disconnectGraceTimer = null
          if (this.pc === pc && !this.stopping) {
            const cur = pc.connectionState || pc.iceConnectionState
            if (cur === 'disconnected' || cur === 'failed') {
              this._scheduleReconnect(cur)
            }
          }
        }, 2000)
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
    await applySenderConstraints(pc, { maxFramerate: this.maxFramerate, maxBitrate: this.maxBitrate })

    this.reconnectAttempt = 0
    this.emit({
      state: 'connecting',
      sessionId: this.sessionId,
      reconnectCount: answer.reconnect_count || 0,
    })

    if (typeof pc.getStats === 'function') {
      this._lastFramesEncoded = 0
      this._lastBytesSent = 0
      this._lastStatsAt = 0
      this._currentTargetBitrate = Math.max(300_000, Number(this.maxBitrate) || 2_000_000)
      this._currentTargetFps = Math.max(5, Number(this.maxFramerate) || 30)
      this._currentScaleDown = 1.0
      this._congestedTicks = 0
      this._clearTicks = 0
      this.statsTimer = setInterval(async () => {
        if (this.stopping || this.pc !== pc) return
        try {
          const stats = await pc.getStats()
          const nowMs = Date.now()
          let outRtp = null
          let remoteIn = null
          stats.forEach((rep) => {
            if (rep.type === 'outbound-rtp' && rep.kind === 'video') {
              outRtp = rep
            } else if (rep.type === 'remote-inbound-rtp' && rep.kind === 'video') {
              remoteIn = rep
            }
          })
          if (outRtp) {
            const encoded = Number(outRtp.framesEncoded || 0)
            const bytes = Number(outRtp.bytesSent || 0)
            let encodedFps = null
            let bitrateKbps = null
            if (this._lastStatsAt > 0 && nowMs > this._lastStatsAt) {
              const dtSec = (nowMs - this._lastStatsAt) / 1000
              if (encoded >= this._lastFramesEncoded) {
                encodedFps = Math.round(((encoded - this._lastFramesEncoded) / dtSec) * 10) / 10
              }
              if (bytes >= this._lastBytesSent) {
                bitrateKbps = Math.round(((bytes - this._lastBytesSent) * 8) / (dtSec * 1000))
              }
            }
            this._lastFramesEncoded = encoded
            this._lastBytesSent = bytes
            this._lastStatsAt = nowMs

            const fractionLost = remoteIn && remoteIn.fractionLost != null ? Number(remoteIn.fractionLost) : 0
            const rttMs = remoteIn && remoteIn.roundTripTime != null ? Math.round(Number(remoteIn.roundTripTime) * 1000) : null
            const jitterMs = remoteIn && remoteIn.jitter != null ? Math.round(Number(remoteIn.jitter) * 1000) : null
            const packetsLost = remoteIn && remoteIn.packetsLost != null ? Number(remoteIn.packetsLost) : null
            const qlim = outRtp.qualityLimitationReason || 'none'

            // Adaptive bitrate, FPS & scale regulation under sustained loss, jitter, or bandwidth limit
            const baseBps = Math.max(300_000, Number(this.maxBitrate) || 2_000_000)
            const baseFps = Math.max(5, Number(this.maxFramerate) || 30)
            const isCongested =
              fractionLost >= 0.04 ||
              qlim === 'bandwidth' ||
              (rttMs !== null && rttMs > 280) ||
              (jitterMs !== null && jitterMs >= 65)
            if (isCongested) {
              this._congestedTicks += 1
              this._clearTicks = 0
              if (this._congestedTicks >= 2 && (this._currentTargetBitrate > 600_000 || this._currentScaleDown < 1.5)) {
                this._currentTargetBitrate = Math.max(600_000, Math.round(this._currentTargetBitrate * 0.7))
                if (this._currentTargetBitrate < 1_000_000 && this._currentTargetFps > 15) {
                  this._currentTargetFps = Math.max(15, this._currentTargetFps - 5)
                }
                if (this._currentTargetBitrate <= 700_000 && this._currentScaleDown < 1.5) {
                  this._currentScaleDown = 1.5
                }
                applySenderConstraints(pc, {
                  maxFramerate: this._currentTargetFps,
                  maxBitrate: this._currentTargetBitrate,
                  scaleResolutionDownBy: this._currentScaleDown,
                })
                this._congestedTicks = 0
              }
            } else if (
              fractionLost < 0.01 &&
              qlim === 'none' &&
              (rttMs === null || rttMs < 120) &&
              (jitterMs === null || jitterMs < 30)
            ) {
              this._clearTicks += 1
              this._congestedTicks = 0
              if (
                this._clearTicks >= 6 &&
                (this._currentTargetBitrate < baseBps || this._currentTargetFps < baseFps || this._currentScaleDown > 1.0)
              ) {
                const wasScaled = this._currentScaleDown > 1.0
                this._currentTargetBitrate = Math.min(baseBps, Math.round(this._currentTargetBitrate * 1.25))
                this._currentTargetFps = Math.min(baseFps, this._currentTargetFps + 5)
                this._currentScaleDown = 1.0
                applySenderConstraints(pc, {
                  maxFramerate: this._currentTargetFps,
                  maxBitrate: this._currentTargetBitrate,
                  scaleResolutionDownBy: this._currentScaleDown,
                  resetScale: wasScaled,
                })
                this._clearTicks = 0
              }
            }

            this.emit({
              senderStats: {
                encodedFps,
                width: outRtp.frameWidth || null,
                height: outRtp.frameHeight || null,
                bitrateKbps,
                packetsLost,
                rttMs,
                jitterMs,
                qualityLimitation: qlim,
                targetBitrateKbps: Math.round(this._currentTargetBitrate / 1000),
                targetFps: this._currentTargetFps,
                scaleResolutionDownBy: this._currentScaleDown,
              },
            })
          }
        } catch {
          // Ignore getStats errors
        }
      }, 1000)
    }

    await this._openControlSocket(answer.session_id)
  }

  async replaceVideoTrack(newStream) {
    const tracks = newStream?.getVideoTracks ? newStream.getVideoTracks() : []
    if (!tracks.length) return false
    const newTrack = tracks[0]
    if (this.pc && typeof this.pc.getSenders === 'function') {
      const videoSender = this.pc.getSenders().find((s) => s?.track?.kind === 'video')
      if (videoSender && typeof videoSender.replaceTrack === 'function') {
        await videoSender.replaceTrack(newTrack)
        await applySenderConstraints(this.pc, { maxFramerate: this.maxFramerate, maxBitrate: this.maxBitrate })
        stopMediaStreamTracks(this.mediaStream)
        this.mediaStream = newStream
        return true
      }
    }
    return false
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
          } else if (msg.type === 'stream_stats') {
            if (msg.stream) {
              this.emit({ summary: msg.stream })
            }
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
