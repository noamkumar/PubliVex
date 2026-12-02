export const ALLOWED_IMAGE_TYPES = ['image/jpeg', 'image/png']
export const MAX_IMAGE_BYTES = 5 * 1024 * 1024 // 5 MB
export const MAX_MONITORED_CAMERAS = 4
export const ALLOWED_VIDEO_EXTENSIONS = ['.mp4', '.avi', '.mkv', '.mov']
export const DEFAULT_MAX_UPLOAD_BYTES = 500 * 1024 * 1024
export const CAMERA_CODE_REGEX = /^[A-Z0-9][A-Z0-9_-]{2,31}$/
export const CASE_REF_REGEX = /^[A-Za-z0-9][A-Za-z0-9._/-]{1,63}$/
export const REAL_CASE_TYPES = ['missing_child', 'criminal', 'other']

function hasControlOrSpace(value) {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i)
    if (code <= 32 || code === 127) return true
  }
  return false
}

function isDisallowedHostLiteral(host) {
  const clean = (host || '').toLowerCase().replace(/^\[|\]$/g, '')
  if (!clean) return true
  if (clean === '0.0.0.0') return true
  if (clean.startsWith('169.254.')) return true
  return false
}

export function validateRtspStreamUrl(value) {
  if (!value) return 'Stream URL is required for RTSP cameras.'
  if (value.length > 2048) return 'Stream URL must be at most 2048 characters.'
  if (hasControlOrSpace(value)) return 'Stream URL must not contain whitespace or control characters.'
  let parsed
  try {
    parsed = new URL(value)
  } catch {
    return 'Enter a valid rtsp:// or rtsps:// URL.'
  }
  const scheme = (parsed.protocol || '').toLowerCase()
  if (scheme !== 'rtsp:' && scheme !== 'rtsps:') {
    return 'URL scheme must be rtsp:// or rtsps://.'
  }
  if (!parsed.hostname) {
    return 'Stream URL must include a hostname.'
  }
  if (isDisallowedHostLiteral(parsed.hostname)) {
    return 'Link-local metadata (169.254.0.0/16) and 0.0.0.0 hosts are rejected.'
  }
  if (parsed.port) {
    const portNum = Number(parsed.port)
    if (!Number.isInteger(portNum) || portNum < 1 || portNum > 65535) {
      return 'Port must be between 1 and 65535.'
    }
  }
  return ''
}

export function suggestNextCameraCode(cameras = []) {
  let maxNum = 0
  for (const cam of cameras) {
    const code = String(cam.camera_id || cam.camera_code || '').toUpperCase()
    const match = /^CAM-(\d+)$/.exec(code)
    if (match) {
      maxNum = Math.max(maxNum, Number(match[1]))
    }
  }
  const next = String(maxNum + 1).padStart(3, '0')
  return `CAM-${next}`
}

export function validateLoginForm({ username, password }) {
  const errors = {}
  if (!username || !username.trim()) {
    errors.username = 'Username is required.'
  }
  if (!password || !password.trim()) {
    errors.password = 'Password is required.'
  } else if (password.length < 4) {
    errors.password = 'Password must be at least 4 characters.'
  }
  return errors
}

export function validateCameraForm(form, isEditing = false) {
  const errors = {}
  const name = (form.name || '').trim()
  const code = (form.camera_code || '').trim().toUpperCase()

  if (!name) {
    errors.name = 'Camera name is required.'
  } else if (name.length < 2 || name.length > 100) {
    errors.name = 'Camera name must be between 2 and 100 characters.'
  }

  if (!isEditing) {
    if (!code) {
      errors.camera_code = 'Camera ID is required.'
    } else if (!CAMERA_CODE_REGEX.test(code)) {
      errors.camera_code =
        'Use 3-32 uppercase alphanumeric characters, hyphens, or underscores starting with a letter or digit.'
    }
  }

  if (!['CCTV', 'MOBILE'].includes(form.source_type)) {
    errors.source_type = 'Select CCTV or Mobile phone camera.'
  }
  if (!['LIVE', 'RECORDED'].includes(form.source_mode)) {
    errors.source_mode = 'Select Live stream or Recorded video upload.'
  }
  if (!form.facility_id) {
    errors.facility_id = 'Facility is required.'
  }
  if (!form.location_id) {
    errors.location_id = 'Specific location is required.'
  }

  if (form.source_type === 'CCTV' && form.source_mode === 'LIVE') {
    const protocol = form.protocol || 'RTSP'
    if (protocol === 'RTSP') {
      const urlErr = validateRtspStreamUrl(form.stream_url || '')
      if (urlErr) {
        errors.stream_url = urlErr
      }
    } else if (protocol === 'ONVIF') {
      const host = (form.host || '').trim()
      if (!host) {
        errors.host = 'ONVIF host is required.'
      } else if (hasControlOrSpace(host) || isDisallowedHostLiteral(host)) {
        errors.host = 'Enter a valid ONVIF host (no spaces, 0.0.0.0, or 169.254.x.x).'
      }
      const port = Number(form.port || 80)
      if (!Number.isInteger(port) || port < 1 || port > 65535) {
        errors.port = 'Port must be between 1 and 65535.'
      }
    }
  }

  if (form.source_mode === 'RECORDED' && form.uploadFile) {
    const uploadErr = validateRecordedUploadFile(form.uploadFile)
    if (uploadErr) {
      errors.file = uploadErr
    }
  }

  if (form.sample_fps !== '' && form.sample_fps !== null && form.sample_fps !== undefined) {
    const fpsNum = Number(form.sample_fps)
    if (Number.isNaN(fpsNum) || fpsNum < 0.2 || fpsNum > 15.0) {
      errors.sample_fps = 'Sample FPS must be between 0.2 and 15.0.'
    }
  }

  if (form.max_frame_side !== '' && form.max_frame_side !== null && form.max_frame_side !== undefined) {
    const sideNum = Number(form.max_frame_side)
    if (!Number.isInteger(sideNum) || sideNum < 240 || sideNum > 1920) {
      errors.max_frame_side = 'Max frame side must be a whole number between 240 and 1920 px.'
    }
  }

  if (
    form.clock_offset_seconds !== '' &&
    form.clock_offset_seconds !== null &&
    form.clock_offset_seconds !== undefined
  ) {
    const offsetNum = Number(form.clock_offset_seconds)
    if (!Number.isInteger(offsetNum) || offsetNum < -86400 || offsetNum > 86400) {
      errors.clock_offset_seconds = 'Clock offset must be a whole number of seconds between -86400 and 86400.'
    }
  }

  return errors
}

export function localDateTimeInputToIsoWithOffset(localValue) {
  if (!localValue || !String(localValue).trim()) return null
  const dt = new Date(localValue)
  if (Number.isNaN(dt.getTime())) return null
  const offsetMinutes = -dt.getTimezoneOffset()
  const sign = offsetMinutes >= 0 ? '+' : '-'
  const absMins = Math.abs(offsetMinutes)
  const hh = String(Math.floor(absMins / 60)).padStart(2, '0')
  const mm = String(absMins % 60).padStart(2, '0')
  const withSeconds = String(localValue).length === 16 ? `${localValue}:00` : localValue
  return `${withSeconds}${sign}${hh}:${mm}`
}

export function validateRecordedUploadFile(file, maxBytes = DEFAULT_MAX_UPLOAD_BYTES) {
  if (!file) return 'Select a video file to upload.'
  const lower = (file.name || '').toLowerCase()
  const hasValidExt = ALLOWED_VIDEO_EXTENSIONS.some((ext) => lower.endsWith(ext))
  if (!hasValidExt) {
    return `Allowed video extensions: ${ALLOWED_VIDEO_EXTENSIONS.join(', ')}`
  }
  if (file.size === 0) {
    return 'Selected file is empty.'
  }
  if (file.size > maxBytes) {
    return `File exceeds maximum upload limit (${Math.round(maxBytes / (1024 * 1024))} MB).`
  }
  return ''
}

export function validateFaceFile(file) {
  if (!file) {
    return 'A reference photo (JPG or PNG, max 5 MB) is required.'
  }
  const hasValidMime = ALLOWED_IMAGE_TYPES.includes(file.type)
  const lowerName = (file.name || '').toLowerCase()
  const hasValidExt = lowerName.endsWith('.jpg') || lowerName.endsWith('.jpeg') || lowerName.endsWith('.png')
  if (!hasValidMime && !hasValidExt) {
    return 'Unsupported file type. Upload a JPG or PNG image only.'
  }
  if (file.size > MAX_IMAGE_BYTES) {
    return 'File size exceeds 5 MB maximum limit.'
  }
  return ''
}

export function validateFaceRegistrationForm(form) {
  const errors = {}
  const caseRef = (form.case_ref || '').trim()
  const displayName = (form.display_name || '').trim()
  const notes = (form.notes || '').trim()

  const fileError = validateFaceFile(form.photoFile)
  if (fileError) {
    errors.photoFile = fileError
  }

  if (!caseRef) {
    errors.case_ref = 'Person reference ID is required.'
  } else if (!CASE_REF_REGEX.test(caseRef)) {
    errors.case_ref =
      'Use 2-64 characters starting with alphanumeric (allowed: letters, digits, ., _, /, -).'
  }

  if (!displayName) {
    errors.display_name = 'Name or authorized case identifier is required.'
  } else if (displayName.length < 2 || displayName.length > 100) {
    errors.display_name = 'Name must be between 2 and 100 characters.'
  }

  if (!REAL_CASE_TYPES.includes(form.case_type)) {
    errors.case_type = 'Select a valid case type.'
  }

  if (notes.length > 1000) {
    errors.notes = 'Case notes must be at most 1000 characters.'
  }

  if (!form.authorization_confirmed) {
    errors.authorization_confirmed = 'You must confirm authorization to enrol this person.'
  }

  return errors
}

export function validatePersonEditForm(form) {
  const errors = {}
  const displayName = (form.display_name || '').trim()
  if (!displayName || displayName.length < 2 || displayName.length > 100) {
    errors.display_name = 'Name or case identifier must be between 2 and 100 characters.'
  }
  if (!REAL_CASE_TYPES.includes(form.case_type)) {
    errors.case_type = 'Select a valid case type.'
  }
  if ((form.notes || '').trim().length > 1000) {
    errors.notes = 'Notes must be at most 1000 characters.'
  }
  return errors
}

export function validateLocalVideoFile(file) {
  if (!file) return 'No video file selected.'
  const lower = (file.name || '').toLowerCase()
  const isMp4 = file.type === 'video/mp4' || lower.endsWith('.mp4')
  if (!isMp4) {
    return 'Only MP4 video files (.mp4) are supported for local sample playback.'
  }
  return ''
}

export function validateSettingsForm(form) {
  const errors = {}
  const threshold = Number(form.detection_threshold)
  const retention = Number(form.data_retention_days)

  if (Number.isNaN(threshold) || threshold < 0.5 || threshold > 0.99) {
    errors.detection_threshold = 'Threshold must be between 0.50 and 0.99.'
  }
  if (!Number.isInteger(retention) || retention < 1 || retention > 3650) {
    errors.data_retention_days = 'Retention days must be a whole number between 1 and 3650.'
  }
  return errors
}

export function validateDemoUserForm(form, existingUsers = [], editingUserId = null) {
  const errors = {}
  const username = (form.username || '').trim()
  const displayName = (form.displayName || '').trim()

  if (!username) {
    errors.username = 'Username is required.'
  } else if (!/^[a-zA-Z0-9_.-]{3,32}$/.test(username)) {
    errors.username = 'Username must be 3-32 characters (letters, numbers, _, ., -).'
  } else if (
    existingUsers.some((u) => u.username.toLowerCase() === username.toLowerCase() && u.id !== editingUserId)
  ) {
    errors.username = `Username "${username}" already exists.`
  }

  if (!displayName) {
    errors.displayName = 'Display name is required.'
  }
  if (!['admin', 'operator'].includes(form.role)) {
    errors.role = 'Role must be admin or operator.'
  }
  if (!editingUserId && (!form.password || form.password.length < 6)) {
    errors.password = 'Initial demo password must be at least 6 characters.'
  } else if (editingUserId && form.password && form.password.length < 6) {
    errors.password = 'New demo password must be at least 6 characters.'
  }

  return errors
}
