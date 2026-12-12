/** The skills of the demo library: a seed that shows every state a
 * library card can be in without a server. */
import type { SkillInfo } from './skillLibrary'

export const DEMO_SKILLS: SkillInfo[] = [
  {
    access: { mode: 'owner' },
    last_editor: 'owner',
    id: 'sk_demo_sprechzettel',
    label: 'sprechzettel',
    title: 'Sprechzettel',
    description: 'Kompakter Sprechzettel für Termine und Gremien.',
    when_to_use:
      'Wenn Stichpunkte für einen Termin oder Auftritt gebraucht werden.',
    instructions_markdown:
      'Erstelle einen Sprechzettel für {{anlass}} mit Blick auf '
      + '{{publikum}}.\n\n- Kernbotschaften zuerst\n- Maximal eine Seite',
    clarification_points: [
      {
        id: 'p1',
        name: 'anlass',
        question: 'Für welchen Anlass ist der Sprechzettel?',
        options: [
          { id: 'p1_o1', label: 'Vorstandssitzung' },
          { id: 'p1_o2', label: 'Kundentermin' },
        ],
        required: true,
        default_assumption: 'Interner Termin',
      },
      {
        id: 'p2',
        name: 'publikum',
        question: 'Wer ist das Publikum?',
        options: [],
        required: false,
        default_assumption: 'Fachpublikum',
      },
    ],
    deliverable: 'talking_points',
    allowed_tools: [],
    requires_plan: 'auto',
    invocation: 'model_allowed',
    argument_hint: 'Anlass und Kernbotschaft',
    model_tier: '',
    effort: '',
    include_in_autocomplete: true,
    revision: 1,
    created_at: 1751328000,
    updated_at: 1751328000,
  },
  {
    // Shared with a colleague, who saved this version: its notice and
    // "adopt" are visible without a server.
    access: { mode: 'owner' },
    last_editor: 'other_user',
    id: 'sk_demo_email_stil',
    label: 'email-stil',
    title: 'E-Mail-Stil',
    description: 'Formuliert E-Mail-Entwürfe im Hausstil.',
    when_to_use: 'Wenn eine E-Mail entworfen oder umformuliert werden soll.',
    instructions_markdown:
      'Schreibe E-Mails knapp, freundlich und ohne Floskeln. '
      + 'Adressiere {{empfaenger}} passend zur Beziehung.',
    clarification_points: [
      {
        id: 'p1',
        name: 'empfaenger',
        question: 'An wen geht die E-Mail?',
        options: [],
        required: true,
        default_assumption: '',
      },
    ],
    deliverable: 'email',
    allowed_tools: ['search_project_knowledge', 'write_canvas'],
    requires_plan: 'auto',
    invocation: 'model_allowed',
    argument_hint: 'Empfänger und Anliegen',
    model_tier: '',
    effort: '',
    include_in_autocomplete: true,
    revision: 1,
    created_at: 1751328000,
    updated_at: 1751328000,
  },
]
