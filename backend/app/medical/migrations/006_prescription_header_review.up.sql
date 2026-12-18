CREATE TEMP TABLE medical_header_migration_preflight (
    safe INTEGER NOT NULL CHECK (safe=1)
);
INSERT INTO medical_header_migration_preflight(safe)
SELECT CASE WHEN EXISTS (
    SELECT 1
    FROM medical_prescriptions AS p
    WHERE (p.prescriber_state='present' AND NOT EXISTS (
        SELECT 1 FROM medical_prescription_evidence AS e
        WHERE e.owner_id=p.owner_id AND e.prescription_id=p.prescription_id
          AND e.field_key='prescriber' AND e.validation_state='validated'
    )) OR (p.written_date_state='present' AND NOT EXISTS (
        SELECT 1 FROM medical_prescription_evidence AS e
        WHERE e.owner_id=p.owner_id AND e.prescription_id=p.prescription_id
          AND e.field_key='written_date' AND e.validation_state='validated'
    ))
) THEN 0 ELSE 1 END;
DROP TABLE medical_header_migration_preflight;

CREATE UNIQUE INDEX medical_prescription_evidence_owner_prescription_evidence
    ON medical_prescription_evidence(owner_id,prescription_id,prescription_evidence_id);

CREATE TABLE medical_prescription_header_fields (
    owner_id TEXT NOT NULL,
    prescription_id TEXT NOT NULL,
    field_key TEXT NOT NULL CHECK (field_key IN ('prescriber','written_date')),
    original_state TEXT NOT NULL CHECK (original_state IN
        ('present','missing','unknown','ambiguous','illegible','not_applicable','unsupported')),
    original_value TEXT,
    original_source_text TEXT,
    original_evidence_id TEXT,
    current_state TEXT NOT NULL CHECK (current_state IN
        ('present','missing','unknown','ambiguous','illegible','not_applicable','unsupported')),
    current_value TEXT,
    current_source_text TEXT,
    current_evidence_id TEXT,
    value_origin TEXT NOT NULL CHECK (value_origin IN ('source_document','user_entered')),
    confirmation_state TEXT NOT NULL DEFAULT 'unconfirmed'
        CHECK (confirmation_state IN ('unconfirmed','confirmed','corrected')),
    confirmed_by_owner_id TEXT,
    confirmed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_id,prescription_id,field_key),
    FOREIGN KEY (owner_id,prescription_id)
        REFERENCES medical_prescriptions(owner_id,prescription_id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id,prescription_id,original_evidence_id)
        REFERENCES medical_prescription_evidence(owner_id,prescription_id,prescription_evidence_id)
        ON DELETE CASCADE,
    FOREIGN KEY (owner_id,prescription_id,current_evidence_id)
        REFERENCES medical_prescription_evidence(owner_id,prescription_id,prescription_evidence_id)
        ON DELETE CASCADE,
    CHECK ((original_state='present') = (original_value IS NOT NULL)),
    CHECK ((current_state='present') = (current_value IS NOT NULL)),
    CHECK (original_state!='present' OR original_evidence_id IS NOT NULL),
    CHECK ((value_origin='source_document' AND
            ((current_state='present' AND current_evidence_id IS NOT NULL) OR
             (current_state!='present' AND current_evidence_id IS NULL))) OR
           (value_origin='user_entered' AND current_evidence_id IS NULL)),
    CHECK ((confirmation_state='unconfirmed' AND confirmed_by_owner_id IS NULL AND confirmed_at IS NULL)
        OR (confirmation_state IN ('confirmed','corrected')
            AND confirmed_by_owner_id=owner_id AND confirmed_at IS NOT NULL)),
    CHECK (field_key!='written_date' OR current_value IS NULL OR
        (length(current_value)=10 AND current_value GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'))
);

CREATE TABLE medical_prescription_header_revisions (
    owner_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    prescription_id TEXT NOT NULL,
    field_key TEXT NOT NULL CHECK (field_key IN ('prescriber','written_date')),
    revision_number INTEGER NOT NULL CHECK (revision_number>=1),
    actor TEXT NOT NULL CHECK (actor IN ('extraction','user_confirmation')),
    reason TEXT,
    previous_snapshot_json TEXT,
    new_snapshot_json TEXT NOT NULL,
    source_evidence_id TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_id,revision_id),
    UNIQUE (owner_id,prescription_id,field_key,revision_number),
    FOREIGN KEY (owner_id,prescription_id,field_key)
        REFERENCES medical_prescription_header_fields(owner_id,prescription_id,field_key) ON DELETE CASCADE,
    FOREIGN KEY (owner_id,prescription_id,source_evidence_id)
        REFERENCES medical_prescription_evidence(owner_id,prescription_id,prescription_evidence_id)
        ON DELETE CASCADE,
    CHECK (actor!='user_confirmation' OR (reason IS NOT NULL AND length(trim(reason))>0))
);

CREATE INDEX medical_prescription_header_revisions_owner
    ON medical_prescription_header_revisions(owner_id,prescription_id,field_key,revision_number);

INSERT INTO medical_prescription_header_fields
    (owner_id,prescription_id,field_key,original_state,original_value,original_source_text,
     original_evidence_id,current_state,current_value,current_source_text,current_evidence_id,
     value_origin,confirmation_state,confirmed_by_owner_id,confirmed_at,created_at,updated_at)
SELECT p.owner_id,p.prescription_id,'prescriber',p.prescriber_state,p.prescriber_original_text,
       (SELECT e.exact_source_text FROM medical_prescription_evidence e
        WHERE e.owner_id=p.owner_id AND e.prescription_id=p.prescription_id
          AND e.field_key='prescriber' AND e.validation_state='validated'
        ORDER BY e.page_number IS NULL,e.page_number,e.created_at,e.prescription_evidence_id LIMIT 1),
       (SELECT e.prescription_evidence_id FROM medical_prescription_evidence e
        WHERE e.owner_id=p.owner_id AND e.prescription_id=p.prescription_id
          AND e.field_key='prescriber' AND e.validation_state='validated'
        ORDER BY e.page_number IS NULL,e.page_number,e.created_at,e.prescription_evidence_id LIMIT 1),
       p.prescriber_state,p.prescriber_original_text,
       (SELECT e.exact_source_text FROM medical_prescription_evidence e
        WHERE e.owner_id=p.owner_id AND e.prescription_id=p.prescription_id
          AND e.field_key='prescriber' AND e.validation_state='validated'
        ORDER BY e.page_number IS NULL,e.page_number,e.created_at,e.prescription_evidence_id LIMIT 1),
       (SELECT e.prescription_evidence_id FROM medical_prescription_evidence e
        WHERE e.owner_id=p.owner_id AND e.prescription_id=p.prescription_id
          AND e.field_key='prescriber' AND e.validation_state='validated'
        ORDER BY e.page_number IS NULL,e.page_number,e.created_at,e.prescription_evidence_id LIMIT 1),
       'source_document','unconfirmed',NULL,NULL,p.created_at,p.updated_at
FROM medical_prescriptions p;

INSERT INTO medical_prescription_header_fields
    (owner_id,prescription_id,field_key,original_state,original_value,original_source_text,
     original_evidence_id,current_state,current_value,current_source_text,current_evidence_id,
     value_origin,confirmation_state,confirmed_by_owner_id,confirmed_at,created_at,updated_at)
SELECT p.owner_id,p.prescription_id,'written_date',p.written_date_state,p.written_date,
       (SELECT e.exact_source_text FROM medical_prescription_evidence e
        WHERE e.owner_id=p.owner_id AND e.prescription_id=p.prescription_id
          AND e.field_key='written_date' AND e.validation_state='validated'
        ORDER BY e.page_number IS NULL,e.page_number,e.created_at,e.prescription_evidence_id LIMIT 1),
       (SELECT e.prescription_evidence_id FROM medical_prescription_evidence e
        WHERE e.owner_id=p.owner_id AND e.prescription_id=p.prescription_id
          AND e.field_key='written_date' AND e.validation_state='validated'
        ORDER BY e.page_number IS NULL,e.page_number,e.created_at,e.prescription_evidence_id LIMIT 1),
       p.written_date_state,p.written_date,
       (SELECT e.exact_source_text FROM medical_prescription_evidence e
        WHERE e.owner_id=p.owner_id AND e.prescription_id=p.prescription_id
          AND e.field_key='written_date' AND e.validation_state='validated'
        ORDER BY e.page_number IS NULL,e.page_number,e.created_at,e.prescription_evidence_id LIMIT 1),
       (SELECT e.prescription_evidence_id FROM medical_prescription_evidence e
        WHERE e.owner_id=p.owner_id AND e.prescription_id=p.prescription_id
          AND e.field_key='written_date' AND e.validation_state='validated'
        ORDER BY e.page_number IS NULL,e.page_number,e.created_at,e.prescription_evidence_id LIMIT 1),
       'source_document','unconfirmed',NULL,NULL,p.created_at,p.updated_at
FROM medical_prescriptions p;

INSERT INTO medical_prescription_header_revisions
    (owner_id,revision_id,prescription_id,field_key,revision_number,actor,reason,
     previous_snapshot_json,new_snapshot_json,source_evidence_id,created_at)
SELECT owner_id,lower(hex(randomblob(16))),prescription_id,field_key,1,'extraction',NULL,NULL,
       json_object('state',original_state,'value',original_value,'source_text',original_source_text,
                   'evidence_id',original_evidence_id),original_evidence_id,created_at
FROM medical_prescription_header_fields;

INSERT INTO schema_migrations(version,applied_at) VALUES(6,datetime('now'));
