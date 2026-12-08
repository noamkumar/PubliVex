import { createContext, createElement, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { useToast } from './useToast'
import { getAlertsSummary, getStoredToken } from '../services/api'
import { connectAuthenticatedWs } from '../services/ws'
import { clearAllPersonRefPhotos, evictPersonRefPhoto } from '../utils/personRefPhotoCache'

const SOUND_STORAGE_KEY = 'publivex_notify_sound'
const DESKTOP_STORAGE_KEY = 'publivex_notify_desktop'

const NotificationsContext = createContext(null)

function playSubtleBeep() {
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext
    if (!AudioCtx) return
    const ctx = new AudioCtx()
    const osc = ctx.createOscillator()
    const gain = ctx.createGain()
    osc.type = 'sine'
    osc.frequency.setValueAtTime(740, ctx.currentTime)
    gain.gain.setValueAtTime(0.05, ctx.currentTime)
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.16)
    osc.connect(gain)
    gain.connect(ctx.destination)
    osc.start()
    osc.stop(ctx.currentTime + 0.17)
  } catch {
    // Audio playback may be blocked until user interaction
  }
}

export function buildGenericDesktopNotificationText(alert) {
  const kind = alert?.alert_type === 'camera_offline' ? 'Camera offline alert' : 'Potential match alert'
  const priority = alert?.priority === 'elevated' ? 'elevated priority' : 'normal priority'
  const cam = alert?.camera_code ? `${alert.camera_code}` : 'camera'
  const loc = alert?.location_path ? ` (${alert.location_path})` : ''
  return {
    title: `PubliVex Alert (${priority})`,
    body: `${kind} at ${cam}${loc}. Open Alerts to review.`,
  }
}

export function NotificationsProvider({ children, enabled = true }) {
  const { addToast } = useToast()
  const [summary, setSummary] = useState({
    open_total: 0,
    elevated_open: 0,
    acknowledged_total: 0,
    open_by_type: { potential_match: 0, camera_offline: 0 },
    oldest_open_age_seconds: null,
  })
  const [latestAlerts, setLatestAlerts] = useState([])
  const [liveDetections, setLiveDetections] = useState([])
  const [wsConnected, setWsConnected] = useState(false)
  const [lastCameraStatusEvent, setLastCameraStatusEvent] = useState(null)
  const [lastPersonEvent, setLastPersonEvent] = useState(null)
  const [detectionEventSeq, setDetectionEventSeq] = useState(0)
  const [lastDetectionEvent, setLastDetectionEvent] = useState(null)

  const [soundEnabled, setSoundEnabledState] = useState(() => {
    try {
      return window.localStorage.getItem(SOUND_STORAGE_KEY) === 'true'
    } catch {
      return false
    }
  })

  const [desktopEnabled, setDesktopEnabledState] = useState(() => {
    try {
      return window.localStorage.getItem(DESKTOP_STORAGE_KEY) === 'true'
    } catch {
      return false
    }
  })

  const [desktopPermission, setDesktopPermission] = useState(() => {
    if (typeof window === 'undefined' || typeof window.Notification === 'undefined') return 'unsupported'
    return window.Notification.permission || 'default'
  })

  const soundRef = useRef(soundEnabled)
  const desktopRef = useRef(desktopEnabled)
  useEffect(() => {
    soundRef.current = soundEnabled
  }, [soundEnabled])
  useEffect(() => {
    desktopRef.current = desktopEnabled
  }, [desktopEnabled])

  const setSoundEnabled = useCallback((nextVal) => {
    const clean = Boolean(nextVal)
    setSoundEnabledState(clean)
    try {
      window.localStorage.setItem(SOUND_STORAGE_KEY, clean ? 'true' : 'false')
    } catch {
      // Ignore storage error
    }
  }, [])

  const toggleDesktopNotifications = useCallback(async (nextVal) => {
    const wantEnable = Boolean(nextVal)
    if (!wantEnable) {
      setDesktopEnabledState(false)
      try {
        window.localStorage.setItem(DESKTOP_STORAGE_KEY, 'false')
      } catch {
        // Ignore
      }
      return { enabled: false, permission: desktopPermission }
    }
    if (typeof window === 'undefined' || typeof window.Notification === 'undefined') {
      setDesktopPermission('unsupported')
      setDesktopEnabledState(false)
      addToast('Browser desktop notifications are not supported in this browser.', 'warning')
      return { enabled: false, permission: 'unsupported' }
    }
    let perm = window.Notification.permission
    if (perm === 'default' && typeof window.Notification.requestPermission === 'function') {
      try {
        perm = await window.Notification.requestPermission()
      } catch {
        perm = window.Notification.permission
      }
    }
    setDesktopPermission(perm)
    if (perm !== 'granted') {
      setDesktopEnabledState(false)
      try {
        window.localStorage.setItem(DESKTOP_STORAGE_KEY, 'false')
      } catch {
        // Ignore
      }
      addToast(
        perm === 'denied'
          ? 'Desktop notification permission was denied by the browser.'
          : 'Desktop notification permission was not granted.',
        'warning',
      )
      return { enabled: false, permission: perm }
    }
    setDesktopEnabledState(true)
    try {
      window.localStorage.setItem(DESKTOP_STORAGE_KEY, 'true')
    } catch {
      // Ignore
    }
    return { enabled: true, permission: perm }
  }, [addToast, desktopPermission])

  const refreshSummary = useCallback(async () => {
    if (!getStoredToken()) return
    try {
      const res = await getAlertsSummary()
      if (res) setSummary(res)
    } catch {
      // Keep prior summary on transient poll error
    }
  }, [])

  useEffect(() => {
    if (!enabled || typeof window === 'undefined') return undefined
    const token = getStoredToken()
    if (!token) return undefined

    let cancelled = false
    let ws = null
    let retryTimer = null
    let pingTimer = null
    let attempt = 0

    const cleanupSocket = () => {
      if (pingTimer) {
        clearInterval(pingTimer)
        pingTimer = null
      }
      if (ws) {
        try {
          ws.close()
        } catch {
          // Ignore
        }
        ws = null
      }
    }

    const scheduleReconnect = () => {
      if (cancelled || retryTimer) return
      const jitter = Math.floor(Math.random() * 200)
      const delay = Math.min(15000, 1000 * 2 ** attempt + jitter)
      attempt += 1
      retryTimer = setTimeout(() => {
        retryTimer = null
        connect()
      }, delay)
    }

    const onMsg = (msg) => {
      if (cancelled || !msg) return
      if (msg.type === 'snapshot') {
        if (msg.summary) setSummary(msg.summary)
        if (Array.isArray(msg.latest_alerts)) setLatestAlerts(msg.latest_alerts.slice(0, 10))
      } else if (msg.type === 'alert_created' && msg.alert) {
        const al = msg.alert
        setLatestAlerts((prev) => [al, ...prev.filter((x) => x.id !== al.id)].slice(0, 10))
        refreshSummary()
        const suppressLiveToast = Boolean(
          al.suppress_live_toast || String(al.source_mode || '').toUpperCase() === 'RECORDED',
        )
        if (!suppressLiveToast) {
          const label = al.alert_type === 'camera_offline' ? 'Camera offline alert' : 'Potential match alert'
          addToast(`${label} on ${al.camera_code || 'camera'} (${al.priority || 'normal'})`, al.priority === 'elevated' ? 'warning' : 'info')
          if (soundRef.current) playSubtleBeep()
          if (
            desktopRef.current &&
            typeof window.Notification === 'function' &&
            window.Notification.permission === 'granted'
          ) {
            const { title, body } = buildGenericDesktopNotificationText(al)
            try {
              new window.Notification(title, { body })
            } catch {
              // Ignore desktop API errors
            }
          }
        }
      } else if (msg.type === 'alert_updated' && msg.alert) {
        const al = msg.alert
        setLatestAlerts((prev) => {
          const rest = prev.filter((x) => x.id !== al.id)
          return [al, ...rest].slice(0, 10)
        })
        refreshSummary()
      } else if (msg.type === 'detection_created' || msg.type === 'detection_updated') {
        const enriched = { ...msg, receivedAt: Date.now() }
        setLiveDetections((prev) => [enriched, ...prev.filter((x) => x.detection_id !== msg.detection_id)].slice(0, 20))
        setLastDetectionEvent(enriched)
        setDetectionEventSeq((s) => s + 1)
      } else if (msg.type === 'person_deleted' || msg.type === 'person_updated') {
        const ev = { ...msg, receivedAt: Date.now() }
        setLastPersonEvent(ev)
        if (msg.person_id != null) {
          evictPersonRefPhoto(msg.person_id)
        } else {
          clearAllPersonRefPhotos()
        }
        if (typeof window !== 'undefined') {
          window.dispatchEvent(new CustomEvent('publivex:person-biometric-removed', { detail: msg }))
        }
        if (msg.type === 'person_deleted' && msg.person_id != null) {
          setLiveDetections((prev) => prev.filter((x) => x.person_id !== msg.person_id))
          setLatestAlerts((prev) => prev.filter((al) => al.person_id !== msg.person_id))
          refreshSummary()
        }
      } else if (msg.type === 'camera_status') {
        setLastCameraStatusEvent(msg)
      }
    }

    const connect = async () => {
      if (cancelled || !getStoredToken() || typeof window.WebSocket !== 'function') return
      try {
        const socket = await connectAuthenticatedWs({
          purpose: 'notifications',
          path: '/ws/notifications',
          onOpen: () => {
            if (cancelled) return
            attempt = 0
            setWsConnected(true)
            pingTimer = setInterval(() => {
              if (socket.readyState === 1) {
                socket.send(JSON.stringify({ type: 'ping' }))
              }
            }, 25000)
          },
          onMessage: onMsg,
          onClose: () => {
            if (cancelled) return
            setWsConnected(false)
            cleanupSocket()
            scheduleReconnect()
          },
          onError: () => {
            if (cancelled) return
            setWsConnected(false)
          },
        })
        if (cancelled) {
          socket.close()
          return
        }
        ws = socket
      } catch {
        setWsConnected(false)
        scheduleReconnect()
      }
    }

    if (getStoredToken()) {
      getAlertsSummary()
        .then((res) => {
          if (!cancelled && res) setSummary(res)
        })
        .catch(() => {
          // Keep default summary on transient poll error
        })
    }
    const handleLogout = () => {
      cancelled = true
      if (retryTimer) clearTimeout(retryTimer)
      cleanupSocket()
      setWsConnected(false)
    }
    window.addEventListener('publivex:logout', handleLogout)
    connect()

    return () => {
      cancelled = true
      window.removeEventListener('publivex:logout', handleLogout)
      if (retryTimer) clearTimeout(retryTimer)
      cleanupSocket()
    }
  }, [enabled, addToast, refreshSummary])

  const value = useMemo(
    () => ({
      summary,
      latestAlerts,
      liveDetections,
      wsConnected,
      lastCameraStatusEvent,
      lastPersonEvent,
      detectionEventSeq,
      lastDetectionEvent,
      soundEnabled,
      setSoundEnabled,
      desktopEnabled,
      desktopPermission,
      toggleDesktopNotifications,
      refreshSummary,
    }),
    [
      summary,
      latestAlerts,
      liveDetections,
      wsConnected,
      lastCameraStatusEvent,
      lastPersonEvent,
      detectionEventSeq,
      lastDetectionEvent,
      soundEnabled,
      setSoundEnabled,
      desktopEnabled,
      desktopPermission,
      toggleDesktopNotifications,
      refreshSummary,
    ],
  )

  return createElement(NotificationsContext.Provider, { value }, children)
}

export function useNotifications() {
  const ctx = useContext(NotificationsContext)
  if (ctx) return ctx
  return {
    summary: {
      open_total: 0,
      elevated_open: 0,
      acknowledged_total: 0,
      open_by_type: { potential_match: 0, camera_offline: 0 },
      oldest_open_age_seconds: null,
    },
    latestAlerts: [],
    liveDetections: [],
    wsConnected: false,
    lastCameraStatusEvent: null,
    lastPersonEvent: null,
    detectionEventSeq: 0,
    lastDetectionEvent: null,
    soundEnabled: false,
    setSoundEnabled: () => {},
    desktopEnabled: false,
    desktopPermission: 'default',
    toggleDesktopNotifications: async () => ({ enabled: false, permission: 'default' }),
    refreshSummary: async () => {},
  }
}
