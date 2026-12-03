"""Canonical schema expectations (named indexes & unique constraints) at Alembic head."""
from __future__ import annotations

EXPECTED_INDEXES_BY_TABLE: dict[str, set[str]] = {
    "facilities": {"ix_facilities_name"},
    "media_objects": {
        "ix_media_objects_delete_state",
        "ix_media_objects_storage_key",
        "ix_media_objects_type_state_created",
    },
    "protected_configs": set(),
    "users": {"ix_users_username"},
    "audit_logs": {
        "ix_audit_logs_action",
        "ix_audit_logs_event_time",
        "ix_audit_logs_user_id",
    },
    "erasure_records": {
        "ix_erasure_records_created_at",
        "ix_erasure_records_erased_by",
        "ix_erasure_records_erasure_ref",
    },
    "locations": {
        "ix_locations_facility_id",
        "ix_locations_parent_id",
    },
    "persons": {
        "ix_persons_created_by",
        "ix_persons_status",
        "uq_persons_case_ref_lower",
    },
    "report_exports": {
        "ix_report_exports_created_at",
        "ix_report_exports_user_id",
    },
    "retention_runs": {"ix_retention_runs_started_at"},
    "system_settings": set(),
    "cameras": {
        "ix_cameras_camera_code",
        "ix_cameras_location_id",
    },
    "face_embeddings": {
        "ix_face_embeddings_person_active",
        "ix_face_embeddings_person_id",
        "ix_face_embeddings_source_media_id",
        "uq_face_embeddings_one_active_per_person",
    },
    "floor_plans": {
        "ix_floor_plans_facility_id",
        "ix_floor_plans_facility_sort",
        "ix_floor_plans_location_id",
        "uq_floor_plans_one_active_per_location",
    },
    "camera_assignments": {
        "ix_camera_assignments_camera_id",
        "ix_camera_assignments_user_id",
    },
    "camera_placements": {"ix_camera_placements_floor_plan_id"},
    "processing_sessions": {
        "ix_processing_sessions_camera_id",
        "ix_processing_sessions_camera_status",
        "ix_processing_sessions_started_at",
        "ix_processing_sessions_started_by",
        "ix_processing_sessions_status",
        "uq_processing_sessions_one_active_per_camera",
    },
    "stream_sessions": {
        "ix_stream_sessions_camera_id",
        "ix_stream_sessions_camera_status",
        "ix_stream_sessions_started_at",
        "ix_stream_sessions_status",
        "ix_stream_sessions_user_id",
    },
    "video_sources": set(),
    "detections": {
        "ix_detections_cam_status_score",
        "ix_detections_camera_id",
        "ix_detections_dedup",
        "ix_detections_event_time",
        "ix_detections_person_event_time",
        "ix_detections_person_id",
        "ix_detections_person_time_id",
        "ix_detections_processing_session_id",
        "ix_detections_review_created",
        "ix_detections_review_status",
        "ix_detections_score_status",
        "ix_detections_sort_time_id",
    },
    "tracks": {
        "ix_tracks_camera_id",
        "ix_tracks_processing_session_id",
        "ix_tracks_session_camera",
    },
    "alerts": {
        "ix_alerts_cam_type_status",
        "ix_alerts_camera_id",
        "ix_alerts_dedup_status",
        "ix_alerts_detection_id",
        "ix_alerts_person_id",
        "ix_alerts_status_created",
        "uq_alerts_one_potential_match_per_detection",
    },
    "detection_reviews": {
        "ix_detection_reviews_detection_id",
        "ix_detection_reviews_reviewer_id",
    },
    "track_events": {
        "ix_track_events_detection_id",
        "ix_track_events_track_id",
    },
    "user_permissions": {"ix_user_permissions_user_id"},
    "user_camera_access": {
        "ix_user_camera_access_user_id",
        "ix_user_camera_access_camera_id",
    },
    "auth_sessions": {
        "ix_auth_sessions_user_id",
        "ix_auth_sessions_expires_at",
        "ix_auth_sessions_user_revoked",
    },
    "auth_failures": {
        "ix_auth_failures_user_time",
        "ix_auth_failures_ip_time",
        "ix_auth_failures_failed_at",
    },
    "authorization_records": {
        "ix_authorization_records_facility_id",
        "ix_authorization_records_fac_status_until",
    },
}

# Every unique enforcement expected per table (as sorted column names, or expression/partial index name)
EXPECTED_UNIQUE_SIGNATURES_BY_TABLE: dict[str, set[str]] = {
    "alerts": {"idx:uq_alerts_one_potential_match_per_detection"},
    "auth_sessions": {"cols:id"},
    "camera_assignments": {"cols:camera_id,user_id"},
    "camera_placements": {"cols:camera_id"},
    "cameras": {"cols:camera_code"},
    "erasure_records": {"cols:erasure_ref"},
    "face_embeddings": {"idx:uq_face_embeddings_one_active_per_person"},
    "facilities": {"cols:name"},
    "floor_plans": {"idx:uq_floor_plans_one_active_per_location"},
    "media_objects": {"cols:storage_key"},
    "persons": {"idx:uq_persons_case_ref_lower"},
    "processing_sessions": {"cols:id", "idx:uq_processing_sessions_one_active_per_camera"},
    "stream_sessions": {"cols:id"},
    "system_settings": {"cols:key"},
    "track_events": {"cols:track_id,detection_id"},
    "tracks": {"cols:processing_session_id,camera_id,local_track_id"},
    "user_camera_access": {"cols:user_id,camera_id"},
    "user_permissions": {"cols:user_id,permission"},
    "users": {"cols:username"},
    "video_sources": {"cols:camera_id"},
}
