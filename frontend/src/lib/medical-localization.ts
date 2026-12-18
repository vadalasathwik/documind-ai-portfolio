export type MedicalLocale = "en" | "te";

const strings = {
  en: {
    overview: "Overview", documents: "Documents", labs: "Lab Results",
    medicines: "My Medicines", timeline: "Health Timeline", language: "Interface language",
    english: "English", telugu: "తెలుగు", upload: "Upload documents",
    createRecord: "Create synthetic record", noRecords: "No medical records yet",
    patientSummary: "Patient summary", availableDocuments: "Available documents", documentsToReview: "Documents to review",
    reviewedFindings: "Reviewed laboratory findings", compatibleHistory: "Compatible historical differences",
    reviewedMedicines: "Medicines recorded in reviewed prescriptions", missingInformation: "Missing or unresolved information",
    clinicianQuestions: "Questions for a healthcare professional", referenceUnavailable: "Verified reference information is unavailable.",
    noDiagnosis: "This summary organizes saved information. It does not provide a diagnosis or treatment recommendation.",
    source: "Source", askAboutResult: "What does this result mean in the context of my report?",
    noCurrentUse: "A prescription record does not show that a medicine is current or being taken.",
    noStructuredExtraction: "Source text is available, but structured findings are not supported for this document type.",
    whatTestMeasures: "What this test measures", generalExplanationUnavailable: "Unavailable — no reviewed, licensed, market-approved exact-match reference content is configured.",
    historicalComparison: "Historical comparison", noCompatibleDifference: "No compatible, confirmed historical difference is available.",
    clinicianQuestionPrompt: "Question to discuss with a healthcare professional: What does this result mean in the context of this report?",
    referenceGenericUnavailable: "Verified generic identity is unavailable; it is not inferred from the recorded name.",
    referenceUsesUnavailable: "Verified general uses are unavailable.", referencePrecautionsUnavailable: "Verified general precautions are unavailable.",
    untranslatedContent: "English source text · Telugu review unavailable",
    instructionDose: "Confirmed prescribed dose", instructionRoute: "Route as recorded", instructionFrequency: "Timing and frequency as recorded",
    instructionDuration: "Duration as recorded", instructionFood: "Food or other instructions",
  },
  te: {
    overview: "అవలోకనం", documents: "పత్రాలు", labs: "ప్రయోగశాల ఫలితాలు",
    medicines: "నా మందులు", timeline: "ఆరోగ్య కాలక్రమం", language: "ఇంటర్‌ఫేస్ భాష",
    english: "English", telugu: "తెలుగు", upload: "పత్రాలను అప్‌లోడ్ చేయండి",
    createRecord: "సింథటిక్ రికార్డ్ సృష్టించండి", noRecords: "ఇంకా వైద్య రికార్డులు లేవు",
    patientSummary: "రోగి సారాంశం", availableDocuments: "అందుబాటులో ఉన్న పత్రాలు", documentsToReview: "సమీక్షించాల్సిన పత్రాలు",
    reviewedFindings: "సమీక్షించిన ప్రయోగశాల ఫలితాలు", compatibleHistory: "అనుకూలమైన గత కొలతల తేడాలు",
    reviewedMedicines: "సమీక్షించిన ప్రిస్క్రిప్షన్లలో నమోదైన మందులు", missingInformation: "లేని లేదా పరిష్కరించని సమాచారం",
    clinicianQuestions: "ఆరోగ్య నిపుణుడిని అడగాల్సిన ప్రశ్నలు", referenceUnavailable: "ధృవీకరించిన సూచన సమాచారం అందుబాటులో లేదు.",
    noDiagnosis: "ఈ సారాంశం సేవ్ చేసిన సమాచారాన్ని క్రమబద్ధం చేస్తుంది. ఇది నిర్ధారణ లేదా చికిత్స సిఫార్సు కాదు.",
    source: "మూలం", askAboutResult: "నా నివేదిక సందర్భంలో ఈ ఫలితం ఏమి సూచిస్తుంది?",
    noCurrentUse: "ప్రిస్క్రిప్షన్ నమోదు మాత్రమే మందు ప్రస్తుతం వాడుతున్నారని నిరూపించదు.",
    noStructuredExtraction: "మూల పాఠ్యం అందుబాటులో ఉంది; ఈ పత్ర రకానికి నిర్మిత ఫలితాలు మద్దతు లేవు.",
    whatTestMeasures: "ఈ పరీక్ష ఏమి కొలుస్తుంది", generalExplanationUnavailable: "ధృవీకరించిన, అనుమతించబడిన ఖచ్చితమైన సూచన సమాచారం అందుబాటులో లేదు.",
    historicalComparison: "గత కొలతల పోలిక", noCompatibleDifference: "అనుకూలమైన, నిర్ధారించిన గత కొలతల తేడా అందుబాటులో లేదు.",
    clinicianQuestionPrompt: "ఆరోగ్య నిపుణుడిని అడగాల్సిన ప్రశ్న: ఈ నివేదిక సందర్భంలో ఈ ఫలితం ఏమి సూచిస్తుంది?",
    referenceGenericUnavailable: "నమోదైన పేరునుంచి ఊహించని ధృవీకరించిన సాధారణ పేరు అందుబాటులో లేదు.",
    referenceUsesUnavailable: "ధృవీకరించిన సాధారణ ఉపయోగాలు అందుబాటులో లేవు.", referencePrecautionsUnavailable: "ధృవీకరించిన సాధారణ జాగ్రత్తలు అందుబాటులో లేవు.",
    untranslatedContent: "ఆంగ్ల మూల పాఠ్యం · తెలుగు సమీక్ష అందుబాటులో లేదు",
    instructionDose: "ధృవీకరించిన సూచించిన మోతాదు", instructionRoute: "నమోదైన విధానం", instructionFrequency: "నమోదైన సమయం మరియు తరచుదనం",
    instructionDuration: "నమోదైన వ్యవధి", instructionFood: "ఆహారం లేదా ఇతర సూచనలు",
  },
} as const;

export function medicalText(locale: MedicalLocale) {
  return strings[locale];
}
