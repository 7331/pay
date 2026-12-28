import parser from "@typescript-eslint/parser"

export default [
  { ignores: ["src/lib/generated/**"] },
  {
    files: ["**/*.ts", "**/*.tsx"],
    languageOptions: { parser },
    rules: {
      "no-empty": "error",
      "no-restricted-syntax": [
        "error",
        { selector: "TSNonNullExpression", message: "Check for the missing value before using it." },
        { selector: "TSAnyKeyword", message: "Use a concrete type or check an unknown value." },
        { selector: "TSAsExpression > TSAsExpression[typeAnnotation.type='TSUnknownKeyword']", message: "Narrow the value instead of casting twice." },
      ],
    },
  },
]
