import { sendViewerOffer, stopViewerStream } from './api'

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

/**
 * Desktop Monitoring WebRTC recvonly viewer controller.
 * Verifies real decoded frame advancement via requestVideoFrameCallback + PC getStats()
 * so a panel only reports LIVE when frames are actively advancing in the video element.
 */
export class MonitorViewerSession {
  constructor({
    cameraId,
    videoEl = null,
    PeerConnection = typeof window !== 'undefined' ? window.RTCPeerConnection : globalThis.RTCPeerConnection,
    SessionDescription = typeof window !== 'undefined' ? window.RTCSessionDescription : globalThis.RTCSessionDescription,
    apiClient = { sendViewerOffer, stopViewerStream },
    onStatusChange,
  }) {
    this.cameraId = cameraId
    this.videoEl = videoEl
    this.PeerConnection = PeerConnection
    this.SessionDescription = SessionDescription
    this.apiClient = apiClient
    this.onStatusChange = onStatusChange

    this.pc = null
    this.viewerId = null
    this.remoteStream = null
    this.stopped = false
    this.lastAdvanceAt = 0
    this.lastStatsDecoded = 0
    this.lastStatsAt = 0
    this.rvfcHandle = null
    this.statsTimer = null
  }

  setVideoElement(el) {
    this.videoEl = el
    if (el && this.remoteStream && el.srcObject !== this.remoteStream) {
      el.srcObject = this.remoteStream
      this._tryPlayAndObserveFrames(el)
    }
  }

  _notify(patch) {
    if (this.onStatusChange) {
      this.onStatusChange(patch)
    }
  }

  _tryPlayAndObserveFrames(el) {
    if (!el) return
    try {
      const p = el.play?.()
      if (p && typeof p.catch === 'function') p.catch(() => {})
    } catch {
      // Ignore autoplay errors in muted mode/jsdom
    }

    if (typeof el.requestVideoFrameCallback === 'function' && this.rvfcHandle === null) {
      const tick = () => {
        if (this.stopped || this.videoEl !== el) return
        this.lastAdvanceAt = Date.now()
        this._notify({ live: true, framesAdvancing: true })
        this.rvfcHandle = el.requestVideoFrameCallback(tick)
      }
      this.rvfcHandle = el.requestVideoFrameCallback(tick)
    }
  }

  async start() {
    if (!this.PeerConnection) {
      this._notify({ live: false, error: 'WebRTC is not available in this browser.' })
      return
    }
    this.stopped = false
    this._notify({ connecting: true, live: false, error: null })

    const pc = new this.PeerConnection({ iceServers: [] })
    this.pc = pc
    pc.addTransceiver('video', { direction: 'recvonly' })

    const handleTrack = (event) => {
      if (this.stopped) return
      const stream = event.streams?.[0] || (typeof MediaStream !== 'undefined' ? new MediaStream([event.track]) : null)
      this.remoteStream = stream
      if (this.videoEl && stream) {
        this.videoEl.srcObject = stream
        this._tryPlayAndObserveFrames(this.videoEl)
      }
    }
    if (typeof pc.addEventListener === 'function') {
      pc.addEventListener('track', handleTrack)
    } else {
      pc.ontrack = handleTrack
    }

    const offer = await pc.createOffer()
    await pc.setLocalDescription(offer)
    await waitForIceGatheringComplete(pc)

    if (this.stopped) {
      pc.close()
      return
    }

    const answer = await this.apiClient.sendViewerOffer(this.cameraId, {
      sdp: pc.localDescription.sdp,
      type: pc.localDescription.type,
    })

    if (this.stopped) {
      pc.close()
      await this.apiClient.stopViewerStream(this.cameraId, answer.viewer_id).catch(() => {})
      return
    }

    this.viewerId = answer.viewer_id
    const desc = this.SessionDescription
      ? new this.SessionDescription({ sdp: answer.sdp, type: answer.type })
      : { sdp: answer.sdp, type: answer.type }
    await pc.setRemoteDescription(desc)

    this._notify({ connecting: false, live: false, viewerId: this.viewerId })

    this.statsTimer = setInterval(async () => {
      if (this.stopped || !this.pc) return
      let advancedByStats = false
      let viewerFps = null
      const nowMs = Date.now()
      if (typeof this.pc.getStats === 'function') {
        try {
          const stats = await this.pc.getStats()
          stats.forEach((report) => {
            if (report.type === 'inbound-rtp' && report.kind === 'video') {
              const decoded = Number(report.framesDecoded || 0)
              if (this.lastStatsAt > 0 && nowMs > this.lastStatsAt && decoded >= this.lastStatsDecoded) {
                viewerFps = Math.round(((decoded - this.lastStatsDecoded) / ((nowMs - this.lastStatsAt) / 1000)) * 10) / 10
              }
              this.lastStatsAt = nowMs
              if (decoded > this.lastStatsDecoded) {
                this.lastStatsDecoded = decoded
                this.lastAdvanceAt = nowMs
                advancedByStats = true
              }
            }
          })
        } catch {
          // Ignore getStats errors during teardown
        }
      }
      const isFresh = this.lastAdvanceAt > 0 && nowMs - this.lastAdvanceAt < 3500
      this._notify({
        live: advancedByStats || isFresh,
        framesAdvancing: advancedByStats || isFresh,
        framesDecoded: this.lastStatsDecoded,
        viewerFps,
      })
    }, 1000)
  }

  async stop({ keepalive = false } = {}) {
    if (this.stopped) return
    this.stopped = true

    if (this.statsTimer) {
      clearInterval(this.statsTimer)
      this.statsTimer = null
    }
    if (this.rvfcHandle !== null && this.videoEl && typeof this.videoEl.cancelVideoFrameCallback === 'function') {
      try {
        this.videoEl.cancelVideoFrameCallback(this.rvfcHandle)
      } catch {
        // Ignore
      }
      this.rvfcHandle = null
    }

    if (this.videoEl) {
      try {
        this.videoEl.srcObject = null
      } catch {
        // Ignore
      }
    }
    if (this.remoteStream && typeof this.remoteStream.getTracks === 'function') {
      for (const track of this.remoteStream.getTracks()) {
        try {
          track.stop()
        } catch {
          // Ignore
        }
      }
    }
    this.remoteStream = null

    if (this.pc) {
      try {
        this.pc.close()
      } catch {
        // Ignore
      }
      this.pc = null
    }

    const vid = this.viewerId
    this.viewerId = null
    if (vid) {
      await this.apiClient.stopViewerStream(this.cameraId, vid, { keepalive }).catch(() => {})
    }

    this._notify({ live: false, connecting: false, framesAdvancing: false })
  }
}
