import js from '@eslint/js'
import globals from 'globals'
import tseslint from 'typescript-eslint'
import { defineConfig, globalIgnores } from 'eslint/config'

/** What the app no longer has and does not take back: the surfaces the
 * Agent Desk, the Editor and the pages of the frame replaced, with their
 * data, and the animation package that only they used. */
const REMOVED = {
  paths: [{ name: 'tw-animate-css', message: 'The app moves with its own motion values (motion/transitions.ts).' }],
  patterns: [
    {
      group: [
        '**/chat/ChatWorkspace', '**/chat/useChatHistoryApi', '**/chat/history/*',
        '**/knowledge/KnowledgeWorkspace', '**/knowledge/KnowledgeComposer', '**/knowledge/useKnowledgeSessionsApi',
        '**/researchDesk/components/ResearchWorkspace', '**/researchDesk/components/Composer', '**/report/ReportPanel',
      ],
      message: 'This surface was removed; the Agent Desk, the Editor and the pages of the frame stand in its place.',
    },
  ],
}

/** A building block takes what it shows as props: it imports no surface. */
const NO_SURFACE = {
  group: ['@/features/*', '**/features/**'],
  message: 'A building block imports no surface; hand it what it needs as props.',
}

export default defineConfig([
  globalIgnores(['dist']),
  {
    files: ['**/*.{ts,tsx}'],
    extends: [
      js.configs.recommended,
      tseslint.configs.recommended,
    ],
    languageOptions: {
      globals: globals.browser,
    },
    rules: {
      'no-restricted-imports': ['error', REMOVED],
    },
  },
  {
    files: ['src/components/**/*.{ts,tsx}'],
    ignores: ['src/components/**/browser-tests/**', 'src/components/**/*.test.{ts,tsx}'],
    rules: {
      'no-restricted-imports': ['error', { paths: REMOVED.paths, patterns: [...REMOVED.patterns, NO_SURFACE] }],
    },
  },
  {
    // Design-language guard: feature UI must use the semantic .t-* text roles
    // defined in src/styles/roles.css, never ad-hoc font sizes or line
    // heights, so a text size can only enter the app as a named role.
    // Warn-only so it never blocks the build; it flags new drift in
    // review. Control primitives + the Markdown renderers live outside
    // src/features and keep their own deliberate scales.
    files: ['src/features/**/*.tsx'],
    rules: {
      'no-restricted-syntax': [
        'warn',
        {
          selector: 'Literal[value=/text-\\[\\d+px\\]/]',
          message: 'Use a .t-* typography role class, not an arbitrary text-[..px] size.',
        },
        {
          selector: 'TemplateElement[value.raw=/text-\\[\\d+px\\]/]',
          message: 'Use a .t-* typography role class, not an arbitrary text-[..px] size.',
        },
        {
          selector: 'Literal[value=/leading-\\[/]',
          message: 'Use the line-height bundled in a .t-* typography role class, not an arbitrary leading-[..] value.',
        },
        {
          selector: 'TemplateElement[value.raw=/leading-\\[/]',
          message: 'Use the line-height bundled in a .t-* typography role class, not an arbitrary leading-[..] value.',
        },
      ],
    },
  },
])
