import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTypeScript from "eslint-config-next/typescript";

export default defineConfig([
  ...nextVitals,
  ...nextTypeScript,
  // Existing components use these patterns. Keep findings visible during migration.
  { rules: {
    "react-hooks/set-state-in-effect": "warn",
    "react-hooks/refs": "warn",
    "react-hooks/purity": "warn",
  } },
  globalIgnores([".next/**", "out/**", "build/**", "next-env.d.ts"]),
]);
