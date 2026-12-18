CREATE UNIQUE INDEX medical_documents_owner_record_document
    ON medical_documents(owner_id, record_id, document_id);
CREATE UNIQUE INDEX medical_evidence_owner_evidence_observation
    ON medical_evidence(owner_id, evidence_id, observation_id);

CREATE TABLE medical_observation_context (
    owner_id TEXT NOT NULL,
    observation_id TEXT NOT NULL,
    context_key TEXT NOT NULL CHECK (context_key IN
        ('specimen','measurement_method','fasting_state','collected_at','documented_conditions')),
    original_state TEXT NOT NULL CHECK (original_state IN ('present','unknown','ambiguous','not_applicable')),
    original_value TEXT,
    original_text TEXT,
    original_evidence_id TEXT,
    current_state TEXT NOT NULL CHECK (current_state IN ('present','unknown','ambiguous','not_applicable')),
    current_value TEXT,
    current_text TEXT,
    current_origin TEXT NOT NULL CHECK (current_origin IN ('source_document','user_supplied')),
    current_evidence_id TEXT,
    confirmation_state TEXT NOT NULL DEFAULT 'unconfirmed'
        CHECK (confirmation_state IN ('unconfirmed','confirmed','corrected')),
    confirmed_by_owner_id TEXT,
    confirmed_at TEXT,
    current_revision INTEGER NOT NULL DEFAULT 1 CHECK (current_revision >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, observation_id, context_key),
    FOREIGN KEY (owner_id, observation_id)
        REFERENCES medical_observations(owner_id, observation_id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id, original_evidence_id, observation_id)
        REFERENCES medical_evidence(owner_id, evidence_id, observation_id),
    FOREIGN KEY (owner_id, current_evidence_id, observation_id)
        REFERENCES medical_evidence(owner_id, evidence_id, observation_id),
    CHECK ((original_state = 'present' AND original_value IS NOT NULL
            AND length(trim(original_value)) > 0 AND original_evidence_id IS NOT NULL
            AND original_text IS NOT NULL)
        OR (original_state IN ('unknown','ambiguous') AND original_value IS NULL)
        OR (original_state = 'not_applicable' AND original_value IS NULL
            AND original_evidence_id IS NOT NULL AND original_text IS NOT NULL)),
    CHECK ((current_state = 'present' AND current_value IS NOT NULL
            AND length(trim(current_value)) > 0 AND current_text IS NOT NULL)
        OR (current_state IN ('unknown','ambiguous') AND current_value IS NULL)
        OR (current_state = 'not_applicable' AND current_value IS NULL)),
    CHECK ((current_origin = 'source_document' AND current_evidence_id IS NOT NULL)
        OR (current_origin = 'user_supplied' AND current_evidence_id IS NULL)),
    CHECK ((confirmation_state = 'unconfirmed' AND confirmed_by_owner_id IS NULL AND confirmed_at IS NULL)
        OR (confirmation_state IN ('confirmed','corrected')
            AND confirmed_by_owner_id = owner_id AND confirmed_at IS NOT NULL))
);

CREATE TABLE medical_prescriptions (
    owner_id TEXT NOT NULL,
    prescription_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    source_document_id TEXT NOT NULL,
    prescriber_state TEXT NOT NULL CHECK (prescriber_state IN
        ('present','missing','unknown','ambiguous','illegible','not_applicable','unsupported')),
    prescriber_original_text TEXT,
    written_date_state TEXT NOT NULL CHECK (written_date_state IN
        ('present','missing','unknown','ambiguous','illegible','not_applicable','unsupported')),
    written_date TEXT,
    written_date_original_text TEXT,
    original_instruction_text TEXT NOT NULL CHECK (length(original_instruction_text) BETWEEN 1 AND 12000),
    confirmation_state TEXT NOT NULL DEFAULT 'unconfirmed'
        CHECK (confirmation_state IN ('unconfirmed','confirmed','corrected','rejected')),
    confirmed_by_owner_id TEXT,
    confirmed_at TEXT,
    current_revision INTEGER NOT NULL DEFAULT 1 CHECK (current_revision >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, prescription_id),
    UNIQUE (owner_id, prescription_id, record_id),
    FOREIGN KEY (owner_id, record_id)
        REFERENCES medical_records(owner_id, record_id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id, record_id, source_document_id)
        REFERENCES medical_documents(owner_id, record_id, document_id) ON DELETE CASCADE,
    CHECK ((written_date_state = 'present') = (written_date IS NOT NULL)),
    CHECK ((prescriber_state = 'present' AND prescriber_original_text IS NOT NULL
             AND length(trim(prescriber_original_text)) > 0)
        OR (prescriber_state != 'present' AND prescriber_original_text IS NULL)),
    CHECK ((confirmation_state = 'unconfirmed' AND confirmed_by_owner_id IS NULL AND confirmed_at IS NULL)
        OR (confirmation_state IN ('confirmed','corrected','rejected')
            AND confirmed_by_owner_id = owner_id AND confirmed_at IS NOT NULL))
);

CREATE TABLE medical_prescribed_medications (
    owner_id TEXT NOT NULL,
    medication_candidate_id TEXT NOT NULL,
    prescription_id TEXT NOT NULL,
    candidate_ordinal INTEGER NOT NULL CHECK (candidate_ordinal >= 0),
    candidate_schema_version INTEGER NOT NULL CHECK (candidate_schema_version >= 1),
    original_candidate_json TEXT NOT NULL,
    current_candidate_json TEXT NOT NULL,
    confirmation_state TEXT NOT NULL DEFAULT 'unconfirmed'
        CHECK (confirmation_state IN ('unconfirmed','confirmed','corrected','rejected')),
    confirmed_by_owner_id TEXT,
    confirmed_at TEXT,
    current_revision INTEGER NOT NULL DEFAULT 1 CHECK (current_revision >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, medication_candidate_id),
    UNIQUE (owner_id, prescription_id, medication_candidate_id),
    UNIQUE (owner_id, prescription_id, candidate_ordinal),
    FOREIGN KEY (owner_id, prescription_id)
        REFERENCES medical_prescriptions(owner_id, prescription_id) ON DELETE CASCADE,
    CHECK ((confirmation_state = 'unconfirmed' AND confirmed_by_owner_id IS NULL AND confirmed_at IS NULL)
        OR (confirmation_state IN ('confirmed','corrected','rejected')
            AND confirmed_by_owner_id = owner_id AND confirmed_at IS NOT NULL))
);

CREATE TABLE medical_prescription_evidence (
    owner_id TEXT NOT NULL,
    prescription_evidence_id TEXT NOT NULL,
    prescription_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    source_document_id TEXT NOT NULL,
    medication_candidate_id TEXT,
    field_key TEXT NOT NULL CHECK (length(field_key) BETWEEN 1 AND 120),
    page_number INTEGER CHECK (page_number IS NULL OR page_number >= 1),
    section_heading TEXT,
    exact_source_text TEXT NOT NULL CHECK (length(exact_source_text) BETWEEN 1 AND 12000),
    extraction_method TEXT NOT NULL CHECK (extraction_method IN
        ('text_layer','deterministic','qwen_structured','user_entered','unknown')),
    validation_state TEXT NOT NULL CHECK (validation_state IN
        ('validated','needs_review','invalid','unsupported')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, prescription_evidence_id),
    FOREIGN KEY (owner_id, prescription_id, record_id)
        REFERENCES medical_prescriptions(owner_id, prescription_id, record_id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id, record_id, source_document_id)
        REFERENCES medical_documents(owner_id, record_id, document_id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id, prescription_id, medication_candidate_id)
        REFERENCES medical_prescribed_medications(owner_id, prescription_id, medication_candidate_id)
        ON DELETE CASCADE
);

CREATE TABLE medical_prescription_revisions (
    owner_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    prescription_id TEXT NOT NULL,
    medication_candidate_id TEXT,
    revision_number INTEGER NOT NULL CHECK (revision_number >= 1),
    actor TEXT NOT NULL CHECK (actor IN ('extraction','user_confirmation')),
    reason TEXT,
    previous_snapshot_json TEXT,
    new_snapshot_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, revision_id),
    FOREIGN KEY (owner_id, prescription_id)
        REFERENCES medical_prescriptions(owner_id, prescription_id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id, prescription_id, medication_candidate_id)
        REFERENCES medical_prescribed_medications(owner_id, prescription_id, medication_candidate_id)
        ON DELETE CASCADE,
    CHECK (medication_candidate_id IS NOT NULL OR actor = 'extraction')
);

CREATE UNIQUE INDEX medical_prescription_revision_sequence
    ON medical_prescription_revisions(owner_id, prescription_id, revision_number)
    WHERE medication_candidate_id IS NULL;
CREATE UNIQUE INDEX medical_prescribed_medication_revision_sequence
    ON medical_prescription_revisions(owner_id, prescription_id, medication_candidate_id, revision_number)
    WHERE medication_candidate_id IS NOT NULL;
CREATE INDEX medical_observation_context_owner_key
    ON medical_observation_context(owner_id, context_key, observation_id);
CREATE INDEX medical_prescriptions_owner_record_date
    ON medical_prescriptions(owner_id, record_id, written_date DESC);
CREATE INDEX medical_prescription_medications_owner_prescription
    ON medical_prescribed_medications(owner_id, prescription_id, candidate_ordinal);
CREATE INDEX medical_prescription_evidence_owner_source
    ON medical_prescription_evidence(owner_id, source_document_id);
CREATE INDEX medical_prescription_revisions_owner_entity
    ON medical_prescription_revisions(owner_id, prescription_id, medication_candidate_id, revision_number);

INSERT INTO schema_migrations(version, applied_at) VALUES (5, datetime('now'));
