from datetime import date

from app.medical.references import ReferenceCatalog, ReferenceEntry


def entry(**overrides):
    values = {
        "reference_id": "fictional-na-test-1", "kind": "laboratory_explanation",
        "exact_identity": "Synthetic analyte Z", "source_url": "https://example.invalid/fictional",
        "publisher": "Fictional test publisher", "source_version": "fixture-v1",
        "verified_on": date(2026, 1, 1), "applicable_market": "fictional-test-market",
        "licensing_status": "approved", "review_status": "approved",
        "english_text": "Fictional explanation for tests only.", "telugu_text": "పరీక్షల కోసం కల్పిత వివరణ.",
    }
    values.update(overrides)
    return ReferenceEntry(**values)


def test_reference_lookup_is_exact_and_casefolded_but_never_fuzzy():
    catalog = ReferenceCatalog((entry(),))
    assert catalog.lookup("laboratory_explanation", " synthetic analyte Z ") == entry()
    assert catalog.lookup("laboratory_explanation", "synthetic analyte") is None
    assert catalog.lookup("medicine", "Synthetic analyte Z") is None


def test_reference_lookup_requires_approved_license_and_review():
    pending_license = ReferenceCatalog((entry(licensing_status="pending"),))
    pending_review = ReferenceCatalog((entry(review_status="pending"),))
    assert pending_license.lookup("laboratory_explanation", "Synthetic analyte Z") is None
    assert pending_review.lookup("laboratory_explanation", "Synthetic analyte Z") is None


def test_shipped_catalog_has_no_unapproved_or_fictional_patient_entries():
    from app.medical.references import APPROVED_REFERENCE_CATALOG

    assert APPROVED_REFERENCE_CATALOG.lookup("laboratory_explanation", "Synthetic analyte Z") is None
    assert APPROVED_REFERENCE_CATALOG.lookup("medicine", "Unknown fictional medicine") is None
