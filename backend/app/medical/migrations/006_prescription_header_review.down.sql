CREATE TEMP TABLE medical_header_rollback_guard (
    safe INTEGER NOT NULL CHECK (safe=1)
);
INSERT INTO medical_header_rollback_guard(safe)
SELECT CASE WHEN
    EXISTS (SELECT 1 FROM medical_prescription_header_fields
            WHERE confirmation_state!='unconfirmed'
               OR current_state!=original_state
               OR current_value IS NOT original_value
               OR current_source_text IS NOT original_source_text
               OR current_evidence_id IS NOT original_evidence_id
               OR value_origin!='source_document')
    OR EXISTS (SELECT 1 FROM medical_prescription_header_revisions
               WHERE revision_number>1 OR actor!='extraction')
    THEN 0 ELSE 1 END;
DROP TABLE medical_header_rollback_guard;
DROP INDEX medical_prescription_header_revisions_owner;
DROP TABLE medical_prescription_header_revisions;
DROP TABLE medical_prescription_header_fields;
DROP INDEX medical_prescription_evidence_owner_prescription_evidence;
DELETE FROM schema_migrations WHERE version=6;
