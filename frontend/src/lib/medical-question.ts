export const MEDICAL_QUESTION_MAX_CODEPOINTS = 512;

// Match Python str.strip() whitespace semantics, including U+001C–U+001F and
// excluding U+FEFF, so the browser and API normalize the same edge characters.
const PYTHON_WHITESPACE = /^[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+|[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+$/gu;

export function normalizeMedicalQuestion(value: string): string {
  return value.replace(PYTHON_WHITESPACE, "");
}

export function medicalQuestionCodePointLength(value: string): number {
  return Array.from(normalizeMedicalQuestion(value)).length;
}
