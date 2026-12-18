import nextVitals from "eslint-config-next/core-web-vitals";
import nextTypescript from "eslint-config-next/typescript";

const config = [
  { ignores: [".next/**", ".next-*/**", ".next-stabilization/**", "out/**", "build/**"] },
  ...nextVitals,
  ...nextTypescript,
];
export default config;
