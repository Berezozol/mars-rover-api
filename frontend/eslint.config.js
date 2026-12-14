import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import tseslint from "typescript-eslint";

// preact 11 core does not append "px" to numeric style values (only preact/compat did).
// Inside a JSX style object, a dimension must be a string ("12px", `${n}px`); 0 and unitless properties are fine.
const UNITLESS = [
  // React's isUnitlessNumber list (plus a few standard unitless properties)
  "animationIterationCount|aspectRatio|borderImageOutset|borderImageSlice|borderImageWidth|boxFlex|boxFlexGroup|boxOrdinalGroup",
  "columnCount|columns|flex|flexGrow|flexPositive|flexShrink|flexNegative|flexOrder|gridArea|gridRow|gridRowEnd|gridRowSpan|gridRowStart",
  "gridColumn|gridColumnEnd|gridColumnSpan|gridColumnStart|fontWeight|fontSizeAdjust|lineClamp|WebkitLineClamp|lineHeight|opacity|order",
  "orphans|widows|scale|tabSize|zIndex|zoom|fillOpacity|floodOpacity|stopOpacity|strokeDasharray|strokeDashoffset|strokeMiterlimit|strokeOpacity|strokeWidth",
].join("|");
const STYLE_PROP = `JSXAttribute[name.name='style'] ObjectExpression > Property`;
const NOT_UNITLESS = `:not([key.value=/^--/]):not([key.name=/^(${UNITLESS})$/]):not([key.value=/^(${UNITLESS})$/])`;
const NUM_LITERAL = `Literal[raw=/^[0-9.]/]:not([raw="0"])`;
const BARE_EXPR = `:matches(CallExpression, BinaryExpression, MemberExpression, Identifier:not([name="undefined"]), LogicalExpression, UnaryExpression, TSAsExpression, TSNonNullExpression)`;
const styleUnitRules = [
  {
    selector: `${STYLE_PROP}${NOT_UNITLESS} > ${NUM_LITERAL}.value`,
    message: 'Numeric style value needs a unit in preact 11: use "12px" or `${n}px`.',
  },
  {
    selector: `${STYLE_PROP}${NOT_UNITLESS} > ${BARE_EXPR}.value`,
    message: "Style value expression may be a bare number: wrap it as `${expr}px` (or a string).",
  },
  {
    // a conditional is judged by its branches, so ternaries of strings/templates pass
    selector: `${STYLE_PROP}${NOT_UNITLESS} > ConditionalExpression.value > :not(.test):matches(${NUM_LITERAL}, ${BARE_EXPR})`,
    message: "Style value branch may be a bare number: wrap it as `${expr}px` (or a string).",
  },
];

export default tseslint.config(
  { ignores: ["dist", "node_modules", "playwright-report", "test-results"] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ["scripts/**/*.mjs"],
    languageOptions: { globals: { console: "readonly", process: "readonly" } },
  },
  {
    files: ["src/**/*.{ts,tsx}", "tests/**/*.{ts,tsx}"],
    plugins: { "react-hooks": reactHooks },
    rules: {
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/exhaustive-deps": "warn",
      "no-restricted-syntax": ["error", ...styleUnitRules],
    },
  },
);
