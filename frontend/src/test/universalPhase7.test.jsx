import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { AuthContext } from '../context/authContextObject'
import { FaceOverlay } from '../components/FaceOverlay'
import { FaceOverlayFrame } from '../components/FaceOverlayFrame'
import { PerformanceDiagnosticsPanel } from '../components/PerformanceDiagnosticsPanel'
import {
  LIVE_OVERLAY_HOLD_FADE_START_SECONDS,
  LIVE_OVERLAY_HOLD_MAX_AGE_SECONDS,
  computeLiveOverlayOpacity,
} from '../utils/syncPlayback'

const ADMIN_AUTH = {
  user: { id: 1, username: 'admin', role: 'admin', permissions: ['biometric_view', 'biometric_enroll'] },
  deploymentMode: 'demo',
  reviewPolicy: 'off',
  liveOverlay: { show_names: true, uncertain_shows_name: true, show_unregistered_boxes: true, overlay_style: 'reference' },
  hasPermission: () => true,
}

describe('Phase 7 Frontend Continuity & Performance Diagnostics', () => {
  it('holds live overlays smoothly through temporary inference latency without premature vanish', () => {
    const opts = {
      fadeStartSeconds: LIVE_OVERLAY_HOLD_FADE_START_SECONDS,
      maxAgeSeconds: LIVE_OVERLAY_HOLD_MAX_AGE_SECONDS,
    }
    expect(computeLiveOverlayOpacity(1000, 2200, opts)).toBe(1)
    expect(computeLiveOverlayOpacity(1000, 2900, opts)).toBeGreaterThan(0.5)
    expect(computeLiveOverlayOpacity(1000, 4200, opts)).toBe(0)
  })

  it('distinguishes recognized, temporarily_uncertain hysteresis hold, and unknown tracks in both overlay renderers', () => {
    const faces = [
      { kind: 'candidate', identity_state: 'recognized', person_id: 1, label: 'Aarav', bbox_norm: [0.1, 0.1, 0.3, 0.4] },
      { kind: 'uncertain', identity_state: 'temporarily_uncertain', uncertain: true, person_id: 2, label: 'Priya', bbox_norm: [0.4, 0.1, 0.6, 0.4] },
      { kind: 'no_match', identity_state: 'unknown', bbox_norm: [0.7, 0.1, 0.9, 0.4] },
    ]

    render(
      <MemoryRouter>
        <AuthContext.Provider value={ADMIN_AUTH}>
          <FaceOverlay
            faces={faces}
            mediaWidth={640}
            mediaHeight={360}
            containerSizeOverride={{ width: 640, height: 360 }}
            showNames={true}
            showUnregisteredBoxes={true}
            showDisclaimer={false}
          />
          <FaceOverlayFrame
            frame={{ seq: 1, dataUrl: 'data:image/jpeg;base64,/9j/', camera_code: 'CAM-1', width: 640, height: 360, captured_at: '2026-12-13T00:00:00Z', timestamp_known: true }}
            smoothFaces={faces}
            smoothOpacity={1}
            liveOverlay={{ show_names: true, uncertain_shows_name: true, show_unregistered_boxes: true, overlay_style: 'reference' }}
            showDisclaimer={false}
          />
        </AuthContext.Provider>
      </MemoryRouter>,
    )

    const recBoxes = screen.getAllByTestId('face-box-candidate')
    expect(recBoxes[0]).toHaveAttribute('data-identity-state', 'recognized')

    const uncBoxes = screen.getAllByTestId('face-box-uncertain')
    expect(uncBoxes[0]).toHaveAttribute('data-identity-state', 'temporarily_uncertain')
    expect(uncBoxes[0].className).toContain('border-dashed')

    const unkBoxes = screen.getAllByTestId('face-box-no_match')
    expect(unkBoxes[0]).toHaveAttribute('data-identity-state', 'unknown')
    expect(unkBoxes[0].className).not.toContain('border-[#22c55e]')

    const svgUnc = document.querySelector('g[data-identity-state="temporarily_uncertain"] rect')
    expect(svgUnc).not.toBeNull()
    expect(svgUnc.getAttribute('stroke-dasharray')).toBeTruthy()
  })

  it('PerformanceDiagnosticsPanel renders real provider, CPU/RAM/GPU, queues and per-camera telemetry', async () => {
    const onRefresh = vi.fn()
    const health = {
      workers: 1,
      hardware: {
        cpu_percent: 34.5,
        ram_percent: 58.2,
        ram_used_gb: 9.3,
        ram_total_gb: 16.0,
        gpu_name: 'NVIDIA GeForce RTX 3050 Laptop GPU',
        gpu_util_percent: 42.0,
      },
      face_engine: {
        providers_in_use: ['DmlExecutionProvider', 'CPUExecutionProvider'],
        init_ms: 4200.5,
        load_ms: 3500.2,
        warmup_ms: 700.3,
      },
      runtime_profile: {
        profile: 'performance',
        detect_p50_ms: 11.4,
        embed_p50_ms: 14.8,
        engine_p50_ms: 26.2,
      },
      analysis: {
        scheduler_queue_depths: { writer_queue_depth: 2 },
        tracking_totals: {
          active_tracks: 3,
          recognized_tracks: 2,
          uncertain_tracks: 1,
          unknown_faces: 4,
          dropped_frames: 0,
        },
        per_camera: [
          {
            session_id: 's-1',
            camera_code: 'CCTV-01',
            camera_fps: 25.0,
            ai_fps: 5.2,
            detect_p50_ms: 10.5,
            embed_p50_ms: 14.1,
            end_to_end_p50_ms: 82.4,
            queue_depth: 1,
            frames_dropped: 0,
            active_tracks: 2,
            recognized_tracks: 2,
            uncertain_tracks: 0,
            unknown_faces: 1,
          },
        ],
      },
    }

    render(<PerformanceDiagnosticsPanel health={health} onRefresh={onRefresh} />)
    expect(screen.getByText(/DmlExecutionProvider/i)).toBeInTheDocument()
    expect(screen.getByText(/CPU 34.5% • RAM 58.2%/i)).toBeInTheDocument()
    expect(screen.getByText(/NVIDIA GeForce RTX 3050/i)).toBeInTheDocument()
    expect(screen.getByText(/CCTV-01/)).toBeInTheDocument()
    expect(screen.getByText('5.20')).toBeInTheDocument()
    expect(screen.getByText('82.4 ms')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('diagnostics-refresh-btn'))
    expect(onRefresh).toHaveBeenCalledTimes(1)
  })
})
