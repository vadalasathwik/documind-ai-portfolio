CREATE TABLE medical_records (
    owner_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    subject_attribution TEXT NOT NULL DEFAULT 'unknown'
        CHECK (subject_attribution IN ('unknown','owner_confirmed','other_person_confirmed')),
    subject_profile_ref TEXT,
    subject_confirmed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, record_id),
    CHECK ((subject_attribution = 'unknown' AND subject_profile_ref IS NULL AND subject_confirmed_at IS NULL)
        OR (subject_attribution = 'owner_confirmed' AND subject_profile_ref IS NULL AND subject_confirmed_at IS NOT NULL)
        OR (subject_attribution = 'other_person_confirmed' AND subject_profile_ref IS NOT NULL AND subject_confirmed_at IS NOT NULL))
);

CREATE TABLE medical_documents (
    owner_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    original_filename TEXT NOT NULL CHECK (length(original_filename) BETWEEN 1 AND 255),
    file_type TEXT NOT NULL CHECK (file_type IN ('pdf','docx','txt')),
    file_size INTEGER NOT NULL CHECK (file_size > 0),
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
    storage_key TEXT NOT NULL UNIQUE,
    uploaded_at TEXT NOT NULL,
    processing_status TEXT NOT NULL CHECK (processing_status IN ('queued','processing','ready','failed','cancelled')),
    extraction_error_code TEXT,
    page_count INTEGER CHECK (page_count IS NULL OR page_count >= 0),
    extracted_char_count INTEGER NOT NULL DEFAULT 0 CHECK (extracted_char_count >= 0),
    UNIQUE (owner_id, document_id),
    UNIQUE (owner_id, sha256),
    FOREIGN KEY (owner_id, record_id) REFERENCES medical_records(owner_id, record_id) ON DELETE CASCADE
);

CREATE TABLE medical_reports (
    owner_id TEXT NOT NULL,
    report_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    source_document_id TEXT NOT NULL,
    category_state TEXT NOT NULL CHECK (category_state IN ('present','unknown','missing','ambiguous','unsupported')),
    category TEXT CHECK (category IS NULL OR category IN ('laboratory','imaging','pathology','visit_note','discharge_summary','other')),
    report_date_state TEXT NOT NULL CHECK (report_date_state IN ('present','unknown','missing','ambiguous','unsupported')),
    report_date TEXT,
    original_report_date_text TEXT,
    title TEXT,
    extraction_confidence_state TEXT NOT NULL CHECK (extraction_confidence_state IN ('scored','unknown')),
    extraction_confidence TEXT,
    confirmation_state TEXT NOT NULL DEFAULT 'unconfirmed' CHECK (confirmation_state IN ('unconfirmed','confirmed','corrected')),
    confirmed_by_owner_id TEXT,
    confirmed_at TEXT,
    current_revision INTEGER NOT NULL DEFAULT 1 CHECK (current_revision >= 1),
    model_name TEXT,
    model_calls INTEGER NOT NULL DEFAULT 0 CHECK (model_calls >= 0),
    actual_provider_input_tokens INTEGER CHECK (actual_provider_input_tokens IS NULL OR actual_provider_input_tokens >= 0),
    output_tokens INTEGER CHECK (output_tokens IS NULL OR output_tokens >= 0),
    inference_duration_ms INTEGER NOT NULL DEFAULT 0 CHECK (inference_duration_ms >= 0),
    model_load_duration_ms INTEGER CHECK (model_load_duration_ms IS NULL OR model_load_duration_ms >= 0),
    generation_tokens_per_second REAL CHECK (generation_tokens_per_second IS NULL OR generation_tokens_per_second >= 0),
    text_extraction_duration_ms INTEGER NOT NULL DEFAULT 0 CHECK (text_extraction_duration_ms >= 0),
    total_processing_duration_ms INTEGER NOT NULL DEFAULT 0 CHECK (total_processing_duration_ms >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, report_id),
    UNIQUE (owner_id, source_document_id),
    FOREIGN KEY (owner_id, record_id) REFERENCES medical_records(owner_id, record_id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id, source_document_id) REFERENCES medical_documents(owner_id, document_id) ON DELETE CASCADE,
    CHECK ((category_state = 'present') = (category IS NOT NULL)),
    CHECK ((report_date_state = 'present') = (report_date IS NOT NULL)),
    CHECK ((extraction_confidence_state = 'scored') = (extraction_confidence IS NOT NULL)),
    CHECK (extraction_confidence IS NULL OR (CAST(extraction_confidence AS REAL) >= 0 AND CAST(extraction_confidence AS REAL) <= 1)),
    CHECK ((confirmation_state = 'unconfirmed' AND confirmed_by_owner_id IS NULL AND confirmed_at IS NULL)
        OR (confirmation_state IN ('confirmed','corrected') AND confirmed_by_owner_id = owner_id AND confirmed_at IS NOT NULL))
);

CREATE TABLE medical_observations (
    owner_id TEXT NOT NULL,
    observation_id TEXT NOT NULL,
    report_id TEXT NOT NULL,
    analyte_name TEXT NOT NULL CHECK (length(analyte_name) BETWEEN 1 AND 240),
    current_analyte_name TEXT NOT NULL CHECK (length(current_analyte_name) BETWEEN 1 AND 240),
    result_kind TEXT NOT NULL CHECK (result_kind IN ('numeric','qualitative')),
    result_state TEXT NOT NULL CHECK (result_state IN ('present','unknown','missing','ambiguous','invalid','unsupported')),
    current_result_state TEXT NOT NULL CHECK (current_result_state IN ('present','unknown','missing','ambiguous','invalid','unsupported')),
    original_measurement_text TEXT NOT NULL,
    original_numeric_value TEXT,
    original_qualitative_term TEXT,
    original_unit_state TEXT NOT NULL CHECK (original_unit_state IN ('present','unknown','missing','ambiguous','unsupported')),
    original_unit_text TEXT,
    current_measurement_text TEXT NOT NULL,
    current_numeric_value TEXT,
    current_qualitative_term TEXT,
    current_unit_state TEXT NOT NULL CHECK (current_unit_state IN ('present','unknown','missing','ambiguous','unsupported')),
    current_unit_text TEXT,
    reference_state TEXT NOT NULL CHECK (reference_state IN ('present','unknown','missing','ambiguous','unsupported')),
    reference_lower TEXT,
    reference_upper TEXT,
    lower_inclusive INTEGER NOT NULL DEFAULT 1 CHECK (lower_inclusive IN (0,1)),
    upper_inclusive INTEGER NOT NULL DEFAULT 1 CHECK (upper_inclusive IN (0,1)),
    original_reference_range_text TEXT,
    reference_unit_state TEXT NOT NULL CHECK (reference_unit_state IN ('present','unknown','missing','ambiguous','unsupported')),
    reference_unit_text TEXT,
    reported_flag_label TEXT,
    reported_flag_meaning TEXT CHECK (reported_flag_meaning IS NULL OR reported_flag_meaning IN ('normal','abnormal','low','high','critical','positive','negative','other')),
    comparison_outcome TEXT NOT NULL CHECK (comparison_outcome IN ('within_supplied_range','below_supplied_range','above_supplied_range','not_assessable','requires_confirmation','incompatible_measurement')),
    comparison_reason_codes TEXT NOT NULL DEFAULT '[]',
    evidence_validation_state TEXT NOT NULL CHECK (evidence_validation_state IN ('validated','needs_review','invalid','unsupported')),
    extraction_confidence_state TEXT NOT NULL CHECK (extraction_confidence_state IN ('scored','unknown')),
    extraction_confidence TEXT,
    confirmation_state TEXT NOT NULL DEFAULT 'unconfirmed' CHECK (confirmation_state IN ('unconfirmed','confirmed','corrected')),
    confirmed_by_owner_id TEXT,
    confirmed_at TEXT,
    correction_reason TEXT,
    correction_display_text TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, observation_id),
    UNIQUE (owner_id, report_id, observation_id),
    FOREIGN KEY (owner_id, report_id) REFERENCES medical_reports(owner_id, report_id) ON DELETE CASCADE,
    CHECK ((result_kind = 'numeric' AND original_qualitative_term IS NULL AND current_qualitative_term IS NULL)
        OR (result_kind = 'qualitative' AND original_numeric_value IS NULL AND current_numeric_value IS NULL)),
    CHECK ((current_result_state = 'present' AND
        ((result_kind = 'numeric' AND current_numeric_value IS NOT NULL) OR (result_kind = 'qualitative' AND current_qualitative_term IS NOT NULL)))
        OR (current_result_state != 'present' AND current_numeric_value IS NULL AND current_qualitative_term IS NULL)),
    CHECK ((original_unit_state = 'present') = (original_unit_text IS NOT NULL)),
    CHECK ((current_unit_state = 'present') = (current_unit_text IS NOT NULL)),
    CHECK ((reference_unit_state = 'present') = (reference_unit_text IS NOT NULL)),
    CHECK ((reference_state = 'present' AND (reference_lower IS NOT NULL OR reference_upper IS NOT NULL)
        AND original_reference_range_text IS NOT NULL)
        OR (reference_state != 'present' AND reference_lower IS NULL AND reference_upper IS NULL)),
    CHECK (reference_lower IS NULL OR reference_upper IS NULL OR CAST(reference_lower AS REAL) <= CAST(reference_upper AS REAL)),
    CHECK ((reported_flag_label IS NULL) = (reported_flag_meaning IS NULL)),
    CHECK ((extraction_confidence_state = 'scored') = (extraction_confidence IS NOT NULL)),
    CHECK (extraction_confidence IS NULL OR (CAST(extraction_confidence AS REAL) >= 0 AND CAST(extraction_confidence AS REAL) <= 1)),
    CHECK ((confirmation_state = 'unconfirmed' AND confirmed_by_owner_id IS NULL AND confirmed_at IS NULL AND correction_reason IS NULL)
        OR (confirmation_state = 'confirmed' AND confirmed_by_owner_id = owner_id AND confirmed_at IS NOT NULL AND correction_reason IS NULL)
        OR (confirmation_state = 'corrected' AND confirmed_by_owner_id = owner_id AND confirmed_at IS NOT NULL AND correction_reason IS NOT NULL AND correction_display_text IS NOT NULL))
);

CREATE TABLE medical_evidence (
    owner_id TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    source_document_id TEXT NOT NULL,
    report_id TEXT NOT NULL,
    observation_id TEXT,
    page_number INTEGER CHECK (page_number IS NULL OR page_number >= 1),
    section_heading TEXT,
    table_heading TEXT,
    original_extracted_text TEXT NOT NULL CHECK (length(original_extracted_text) BETWEEN 1 AND 12000),
    original_measurement_text TEXT,
    original_unit_text TEXT,
    original_reference_range_text TEXT,
    original_report_date_text TEXT,
    extraction_method TEXT NOT NULL CHECK (extraction_method IN ('text_layer','table_parser','ocr','user_entered','unknown')),
    validation_state TEXT NOT NULL CHECK (validation_state IN ('validated','needs_review','invalid','unsupported')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, evidence_id),
    FOREIGN KEY (owner_id, source_document_id) REFERENCES medical_documents(owner_id, document_id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id, report_id) REFERENCES medical_reports(owner_id, report_id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id, report_id, observation_id) REFERENCES medical_observations(owner_id, report_id, observation_id) ON DELETE CASCADE
);

CREATE TABLE medical_revisions (
    owner_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    report_id TEXT NOT NULL,
    observation_id TEXT,
    revision_number INTEGER NOT NULL CHECK (revision_number >= 1),
    actor TEXT NOT NULL CHECK (actor IN ('extraction','user_confirmation')),
    created_at TEXT NOT NULL,
    reason TEXT,
    previous_snapshot TEXT,
    new_snapshot TEXT NOT NULL,
    PRIMARY KEY (owner_id, revision_id),
    FOREIGN KEY (owner_id, report_id) REFERENCES medical_reports(owner_id, report_id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id, report_id, observation_id) REFERENCES medical_observations(owner_id, report_id, observation_id) ON DELETE CASCADE,
    CHECK (observation_id IS NOT NULL OR actor = 'extraction')
);

CREATE UNIQUE INDEX medical_report_revision_sequence
    ON medical_revisions(owner_id, report_id, revision_number) WHERE observation_id IS NULL;
CREATE UNIQUE INDEX medical_observation_revision_sequence
    ON medical_revisions(owner_id, report_id, observation_id, revision_number) WHERE observation_id IS NOT NULL;
CREATE INDEX medical_documents_owner_time ON medical_documents(owner_id, uploaded_at DESC);
CREATE INDEX medical_reports_owner_date ON medical_reports(owner_id, report_date DESC);
CREATE INDEX medical_observations_owner_report ON medical_observations(owner_id, report_id);
CREATE INDEX medical_observations_owner_analyte ON medical_observations(owner_id, analyte_name);
CREATE INDEX medical_evidence_owner_source ON medical_evidence(owner_id, source_document_id);
CREATE INDEX medical_revisions_owner_entity ON medical_revisions(owner_id, report_id, observation_id, revision_number);
INSERT INTO schema_migrations(version, applied_at) VALUES (4, datetime('now'));
