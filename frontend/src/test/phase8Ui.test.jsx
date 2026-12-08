import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../services/api'
import { ADMIN_USER, OPERATOR_USER, renderWithApp } from './testUtils'

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getUsers: vi.fn(),
    getSystemHealth: vi.fn(),
    getDashboardSummary: vi.fn(),
    getMatchingSettings: vi.fn(),
    getDetectionReviewStats: vi.fn(),
    getRetentionOverview: vi.fn(),
    updateRetentionPolicy: vi.fn(),
    runRetentionDryRun: vi.fn(),
    executeRetention: vi.fn(),
    getAdminStorageSummary: vi.fn(),
    getIntegrityStatus: vi.fn(),
    runIntegrityCheck: vi.fn(),
    runDbMaintenance: vi.fn(),
    getBackupInventory: vi.fn(),
    getPersons: vi.fn(),
    getPerson: vi.fn(),
    getPersonErasurePreview: vi.fn(),
    erasePersonData: vi.fn(),
    fetchPersonImageBlob: vi.fn(),
    fetchDetectionEvidenceBlob: vi.fn(),
    getCameras: vi.fn(),
    getRealDetections: vi.fn(),
    getDetectionDetail: vi.fn(),
    getTimelinePersons: vi.fn(),
    getPersonTimeline: vi.fn(),
  }
})

function setupCommonMocks() {
  api.getUsers.mockResolvedValue([
    { id: 1, username: 'admin', role: 'admin', is_active: true, created_at: '2026-12-01T00:00:00Z' },
  ])
  api.getDashboardSummary.mockResolvedValue({ calibration: { calibrated: false } })
  api.getSystemHealth.mockResolvedValue({
    status: 'ok',
    phase: '8',
    database: { status: 'ok', journal_mode: 'wal' },
    storage: { backend: 'local', readable_writable: true, total_files: 5, total_bytes: 20480 },
    face_engine: {
      state: 'ready',
      model_name: 'buffalo_l/w600k_r50',
      model_version: 'v1',
      dimension: 512,
      detector: 'scrfd',
      providers_in_use: ['CPUExecutionProvider'],
    },
  })
  api.getMatchingSettings.mockResolvedValue({
    settings: {
      match_threshold: 0.55,
      ambiguity_margin: 0.05,
      uncertain_margin: 0.05,
      probe_min_det_score: 0.6,
      probe_min_face_px: 50,
      dedup_window_seconds: 30,
    },
    calibration: {},
  })
  api.getDetectionReviewStats.mockResolvedValue({ total_reviewed: 0, bands: [] })
  api.getRetentionOverview.mockResolvedValue({
    policy: {
      evidence_unverified_days: 30,
      evidence_verified_days: 90,
      evidence_rejected_days: 7,
      uploaded_video_days: 7,
      audit_log_days: 365,
      autorun: false,
      interval_hours: 24,
    },
    backlog: { pending_purge_count: 1, failed_purge_count: 0, overdue_pending_count: 0 },
    recent_runs: [
      {
        id: 4,
        run_type: 'dry_run',
        status: 'completed',
        dry_run: true,
        started_at: '2026-12-01T10:00:00Z',
        purged_counts: { media_files_purged: 0, audit_logs_deleted: 0 },
      },
    ],
  })
  api.getAdminStorageSummary.mockResolvedValue({
    database: {
      status: 'ok',
      journal_mode: 'wal',
      synchronous: 'NORMAL',
      busy_timeout_ms: 5000,
      size_bytes: 524288,
      wal_bytes: 65536,
      page_count: 128,
      freelist_count: 4,
      busy_errors_total: 0,
      write_retries_total: 2,
      pending_purge_count: 1,
      failed_purge_count: 0,
    },
    storage: {
      backend: 'local',
      readable_writable: true,
      total_files: 12,
      total_bytes: 204800,
      temp_files: 0,
    },
    key_fingerprints: { biometric: 'bio-fp-1234', secrets: 'sec-fp-5678' },
    table_counts: { persons: 3, detections: 25 },
    warnings: ['Latest backup is older than BACKUP_MAX_AGE_HOURS=24h.'],
    backup_stale: true,
    recent_erasures: [
      {
        erasure_ref: 'ERASE-000001',
        reason_category: 'request',
        embeddings_deleted: 1,
        media_marked: 2,
        detections_deleted: 3,
        db_verified_clean: true,
        raw_bytes_verified_clean: true,
        created_at: '2026-12-01T09:00:00Z',
      },
    ],
  })
  api.getIntegrityStatus.mockResolvedValue({
    last_run: {
      checked_at: '2026-12-01T08:30:00Z',
      healthy: true,
      missing_files_count: 0,
      orphan_files_count: 0,
      size_mismatches_count: 0,
      checksum_mismatches_count: 0,
      decrypt_failures_count: 0,
    },
  })
  api.getBackupInventory.mockResolvedValue({
    retention_count: 7,
    max_age_hours: 24,
    items: [
      {
        backup_id: 'publivex_20261201T080000Z',
        created_at: '2026-12-01T08:00:00Z',
        schema_version: '0007_phase8_storage_retention',
        file_count: 5,
        ciphertext_bytes: 102400,
        ciphertext_sha256: 'abcdef1234567890fedcba',
      },
    ],
  })
  api.fetchPersonImageBlob.mockResolvedValue(new Blob([new Uint8Array([0xff, 0xd8])], { type: 'image/jpeg' }))
  api.fetchDetectionEvidenceBlob.mockResolvedValue(new Blob([new Uint8Array([0xff, 0xd8])], { type: 'image/jpeg' }))
}

describe('Phase 8 UI: SQLite Storage, Retention, Admin Erasure, Stored Record & Purged Evidence', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    setupCommonMocks()
  })

  afterEach(() => {
    cleanup()
  })

  it('SettingsPage Data & Storage renders WAL metrics, retention dry-run/execute with RUN RETENTION phrase, integrity check, maintenance, tombstones, and backups', async () => {
    api.updateRetentionPolicy.mockResolvedValue({
      policy: {
        evidence_unverified_days: 45,
        evidence_verified_days: 90,
        evidence_rejected_days: 7,
        uploaded_video_days: 7,
        audit_log_days: 365,
        autorun: true,
        interval_hours: 12,
      },
    })
    api.runRetentionDryRun.mockResolvedValue({
      run_id: 9,
      reclaimable_bytes: 81920,
      candidates: {
        evidence_unverified: 2,
        evidence_verified: 1,
        evidence_rejected: 3,
        uploaded_videos: 1,
        audit_logs: 10,
      },
    })
    api.executeRetention.mockResolvedValue({
      run_id: 10,
      purge_result: { purged: 7, failed: 0, bytes_freed: 81920 },
    })
    api.runIntegrityCheck.mockResolvedValue({
      checked_at: '2026-12-01T11:00:00Z',
      healthy: true,
      missing_files_count: 0,
      orphan_files_count: 1,
      size_mismatches_count: 0,
      checksum_mismatches_count: 0,
      decrypt_failures_count: 0,
    })
    api.runDbMaintenance.mockResolvedValue({
      vacuumed: true,
      reclaimed_bytes: 32768,
      page_count: 96,
      freelist_count: 0,
    })

    renderWithApp('/settings', ADMIN_USER)
    await waitFor(() => {
      expect(screen.getByTestId('admin-data-storage-section')).toBeInTheDocument()
    })

    const section = screen.getByTestId('admin-data-storage-section')
    expect(within(section).getByText(/mode: wal/i)).toBeInTheDocument()
    expect(within(section).getByTestId('storage-warnings-banner')).toHaveTextContent('BACKUP_MAX_AGE_HOURS=24h')
    expect(within(section).getByTestId('erasure-tombstones-panel')).toHaveTextContent('ERASE-000001')
    expect(within(section).getByTestId('backup-inventory-panel')).toHaveTextContent('publivex_20261201T080000Z')
    expect(within(section).getByTestId('backup-inventory-panel')).toHaveTextContent('python -m app.cli restore')

    // Retention validation & save
    const unverifiedInput = screen.getByLabelText(/Unverified Crop \(days\)/i)
    fireEvent.change(unverifiedInput, { target: { value: '0' } })
    expect(screen.getByRole('button', { name: /Save Retention Policy/i })).toBeDisabled()
    fireEvent.change(unverifiedInput, { target: { value: '45' } })
    fireEvent.click(screen.getByRole('button', { name: /Save Retention Policy/i }))
    await waitFor(() => {
      expect(api.updateRetentionPolicy).toHaveBeenCalledWith(
        expect.objectContaining({ evidence_unverified_days: 45 }),
      )
    })

    // Dry-run & Execute requiring exact "RUN RETENTION"
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Dry-Run Retention/i })).toBeEnabled()
    })
    fireEvent.click(screen.getByRole('button', { name: /Dry-Run Retention/i }))
    await waitFor(() => {
      expect(screen.getByTestId('retention-dry-run-result')).toHaveTextContent('Dry-Run Candidates (run #9)')
    })

    fireEvent.click(screen.getByRole('button', { name: /Execute Retention Purge/i }))
    const execModal = screen.getByTestId('retention-execute-modal')
    const confirmExecBtn = within(execModal).getByRole('button', { name: /Confirm Execute Retention/i })
    expect(confirmExecBtn).toBeDisabled()
    fireEvent.change(within(execModal).getByLabelText(/Confirmation Phrase/i), {
      target: { value: 'WRONG' },
    })
    expect(confirmExecBtn).toBeDisabled()
    fireEvent.change(within(execModal).getByLabelText(/Confirmation Phrase/i), {
      target: { value: 'RUN RETENTION' },
    })
    expect(confirmExecBtn).toBeEnabled()
    fireEvent.click(confirmExecBtn)
    await waitFor(() => {
      expect(api.executeRetention).toHaveBeenCalledWith('RUN RETENTION')
      expect(screen.getByTestId('retention-execute-result')).toHaveTextContent('Purge run #10 finished: purged 7')
    })

    // Integrity deep check with mark_missing
    fireEvent.click(screen.getByLabelText(/Mark missing evidence crops/i))
    fireEvent.click(screen.getByRole('button', { name: /Run Deep Decrypt & Hash Check/i }))
    await waitFor(() => {
      expect(api.runIntegrityCheck).toHaveBeenCalledWith({ deep: true, mark_missing: true })
    })

    // DB Maintenance VACUUM
    fireEvent.click(screen.getByRole('button', { name: /Vacuum & Analyze/i }))
    await waitFor(() => {
      expect(api.runDbMaintenance).toHaveBeenCalledWith({ checkpoint_only: false })
      expect(screen.getByTestId('db-maintenance-result')).toHaveTextContent('VACUUM + ANALYZE')
    })
  })

  it('RegisteredFacesPage shows Admin-only Erase all data with typed case_ref & >=10 char reason and hides it from Operators', async () => {
    const samplePerson = {
      id: 42,
      case_ref: 'CASE-ERASE-42',
      display_name: 'Erasure Candidate',
      case_type: 'missing_child',
      status: 'active',
      enrollment_status: 'enrolled',
      has_reference_image: true,
      model: { name: 'buffalo_l/w600k_r50', dimension: 512 },
    }
    api.getPersons.mockResolvedValue({ items: [samplePerson], total: 1, page: 1, page_size: 20 })
    api.getPersonErasurePreview.mockResolvedValue({
      person_id: 42,
      case_ref: 'CASE-ERASE-42',
      display_name: 'Erasure Candidate',
      embeddings_count: 1,
      media_count: 3,
      detections_count: 4,
      reviews_count: 2,
      track_links_count: 1,
    })
    api.erasePersonData.mockResolvedValue({
      erasure_ref: 'ERASE-000099',
      db_verified_clean: true,
      raw_bytes_verified_clean: true,
    })

    // Operator cannot see Erase all data in operational mode
    renderWithApp('/faces', { ...OPERATOR_USER, deployment_mode: 'operational', review_policy: 'required' })
    await waitFor(() => {
      expect(screen.getByText('CASE-ERASE-42')).toBeInTheDocument()
    })
    expect(screen.queryByRole('button', { name: /Erase all data/i })).not.toBeInTheDocument()
    cleanup()

    // Admin sees Erase all data in operational mode & must confirm case_ref + reason >= 10 chars
    renderWithApp('/faces', { ...ADMIN_USER, deployment_mode: 'operational', review_policy: 'required' })
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Erase all data/i })).toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('button', { name: /Erase all data/i }))
    await waitFor(() => {
      expect(screen.getByTestId('erase-preview-counts')).toHaveTextContent('Detections: 4')
    })

    const modal = screen.getByTestId('erase-person-modal')
    const eraseSubmit = within(modal).getByRole('button', { name: /Permanently Erase All Data/i })
    expect(eraseSubmit).toBeDisabled()

    fireEvent.change(within(modal).getByLabelText(/Reason Category/i), { target: { value: 'court_order' } })
    fireEvent.change(within(modal).getByLabelText(/Detailed Erasure Reason/i), { target: { value: 'Short' } })
    fireEvent.change(within(modal).getByLabelText(/Type "CASE-ERASE-42" to confirm/i), {
      target: { value: 'CASE-ERASE-42' },
    })
    expect(eraseSubmit).toBeDisabled()

    fireEvent.change(within(modal).getByLabelText(/Detailed Erasure Reason/i), {
      target: { value: 'Signed court order reference #9910' },
    })
    expect(eraseSubmit).toBeEnabled()
    fireEvent.click(eraseSubmit)

    await waitFor(() => {
      expect(api.erasePersonData).toHaveBeenCalledWith(42, {
        confirm_case_ref: 'CASE-ERASE-42',
        reason_category: 'court_order',
        reason: 'Signed court order reference #9910',
      })
    })
  })

  it('DetectionHistoryPage, DetectionDetailModal Stored Record, and Timeline render DET- ref, local+TZ/UTC times, and purged/missing evidence without broken images', async () => {
    const purgedDet = {
      id: 123,
      detection_ref: 'DET-000123',
      evidence_state: 'purged',
      has_evidence: false,
      has_reference_image: true,
      person_id: 10,
      case_ref_snapshot: 'CASE-P8',
      person_display_name: 'Timeline Case',
      camera_id: 1,
      camera_code_snapshot: 'CAM-01',
      camera_name_snapshot: 'Gate Cam',
      location_path_snapshot: 'Terminal / Gate 1',
      processing_session_id: 'sess-p8',
      event_time: '2026-12-01T10:15:30Z',
      adjusted_event_time: '2026-12-01T10:15:30Z',
      timestamp_source: 'server_receive',
      ingested_at: '2026-12-01T10:15:31Z',
      similarity_score: 0.78,
      threshold_used: 0.55,
      model_name: 'buffalo_l/w600k_r50',
      model_version: 'v1',
      det_score: 0.88,
      face_px: 110,
      sighting_count: 2,
      review_status: 'verified',
      created_at: '2026-12-01T10:15:31Z',
      updated_at: '2026-12-01T10:15:31Z',
    }
    const missingDet = {
      ...purgedDet,
      id: 124,
      detection_ref: 'DET-000124',
      evidence_state: 'missing',
    }
    api.getPersons.mockResolvedValue({ items: [{ id: 10, case_ref: 'CASE-P8', display_name: 'Timeline Case' }], total: 1 })
    api.getCameras.mockResolvedValue([{ id: 1, camera_id: 'CAM-01', name: 'Gate Cam' }])
    api.getRealDetections.mockResolvedValue({
      items: [purgedDet, missingDet],
      total: 2,
      page: 1,
      page_size: 20,
    })
    api.getDetectionDetail.mockResolvedValue({
      ...purgedDet,
      reviews: [],
      score_context: { calibrated: false, note: 'not calibrated' },
      stored_record: {
        detection_ref: 'DET-000123',
        person_ref: 'CASE-P8',
        timestamp_utc: '2026-12-01T10:15:30.000000Z',
        timestamp_source: 'server_receive',
        similarity_score: 0.78,
        threshold_used: 0.55,
        review_status: 'verified',
        evidence_state: 'purged',
        storage_backend: 'local',
        track_scope_note: 'Within-camera session track only; never a person identity.',
        review_history_count: 1,
      },
    })

    renderWithApp('/history', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.getByText('DET-000123')).toBeInTheDocument()
    })
    expect(screen.getByText('Evidence purged per retention policy')).toBeInTheDocument()
    expect(screen.getByText('Evidence missing on storage')).toBeInTheDocument()
    expect(screen.getAllByText(/2026-12-01 10:15:30 UTC/).length).toBeGreaterThan(0)
    expect(screen.queryAllByAltText(/Evidence crop for CASE-P8/)).toHaveLength(0)

    // Search passes q parameter for DET-000123
    fireEvent.change(screen.getByLabelText(/^Search$/i), { target: { value: 'DET-000123' } })
    await waitFor(() => {
      expect(api.getRealDetections).toHaveBeenLastCalledWith(
        expect.objectContaining({ q: 'DET-000123' }),
      )
    })

    // Click row to open modal with Stored Record
    fireEvent.click(screen.getByText('DET-000123'))
    await waitFor(() => {
      expect(screen.getByTestId('detail-stored-record')).toBeInTheDocument()
    })
    const storedBox = screen.getByTestId('detail-stored-record')
    expect(storedBox).toHaveTextContent('DET-000123')
    expect(storedBox).toHaveTextContent('2026-12-01T10:15:30.000000Z')
    expect(storedBox).toHaveTextContent('local / purged')
    expect(storedBox).toHaveTextContent('0.780 (not a probability)')
    expect(screen.getByRole('dialog')).not.toHaveTextContent('%')

    // Tracking timeline renders purged evidence label cleanly too
    cleanup()
    api.getTimelinePersons.mockResolvedValue({
      items: [
        {
          person_id: 10,
          case_ref: 'CASE-P8',
          display_name: 'Timeline Case',
          case_type: 'missing_child',
          status: 'active',
          has_reference_image: true,
          is_read_only: false,
          total_events: 1,
          verified_count: 1,
          pending_count: 0,
          rejected_count: 0,
          unplaced_count: 0,
          track_conflict_count: 0,
        },
      ],
      total: 1,
    })
    api.getPersonTimeline.mockResolvedValue({
      person: {
        person_id: 10,
        case_ref: 'CASE-P8',
        display_name: 'Timeline Case',
        case_type: 'missing_child',
        status: 'active',
        has_reference_image: true,
        is_read_only: false,
        total_events: 1,
        verified_count: 1,
        pending_count: 0,
        rejected_count: 0,
        unplaced_count: 0,
        track_conflict_count: 0,
      },
      status_filter: 'confirmed_and_pending',
      total_matching_events: 1,
      confirmed_count: 1,
      pending_count: 0,
      rejected_count: 0,
      unplaced_count: 0,
      track_conflict_count: 0,
      visits: [
        {
          visit_id: 'visit-1',
          camera_id: 1,
          camera_code: 'CAM-01',
          camera_name: 'Gate Cam',
          location_path: 'Terminal / Gate 1',
          first_seen_at: '2026-12-01T10:15:30Z',
          last_seen_at: '2026-12-01T10:15:30Z',
          best_similarity_score: 0.78,
          sighting_count_sum: 2,
          verified_count: 1,
          pending_count: 0,
          rejected_count: 0,
          is_first_sighting: true,
          is_last_confirmed_sighting: true,
          detections: [purgedDet],
        },
      ],
      gaps: [],
      unplaced_events: [],
      camera_records: [],
    })

    renderWithApp('/tracking', OPERATOR_USER)
    await waitFor(() => {
      expect(screen.getByText('Evidence purged per retention policy')).toBeInTheDocument()
    })
    expect(screen.getAllByText(/2026-12-01 10:15:30 UTC/).length).toBeGreaterThan(0)
    expect(screen.queryAllByAltText(/Evidence crop for CASE-P8/)).toHaveLength(0)
  })
})
