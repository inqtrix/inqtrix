/**
 * Texts of the first start: setting up the owner account.
 * `i18n/translations.ts` spreads them into both locales; a component reads them as `t.<group>`.
 */

const de = {
  onboarding: {
    eyebrow: 'Ersteinrichtung',
    title: 'Owner-Konto anlegen',
    description: 'Dies ist der erste Start. Lege das Administrator-Konto an — es erhält volle Verwaltungsrechte und wird direkt angemeldet.',
    emailLabel: 'E-Mail-Adresse',
    emailPlaceholder: 'name@beispiel.de',
    displayNameLabel: 'Anzeigename',
    displayNamePlaceholder: 'Optional',
    displayNameHint: 'Optional. Standard ist die E-Mail-Adresse.',
    passwordLabel: 'Passwort',
    passwordPlaceholder: 'Sicheres Passwort wählen',
    confirmLabel: 'Passwort bestätigen',
    confirmPlaceholder: 'Passwort erneut eingeben',
    submit: 'Owner-Konto anlegen',
    submitting: 'Konto wird angelegt',
    mismatch: 'Die Passwörter stimmen nicht überein.',
    weakPassword: `Das Passwort muss mindestens 12 Zeichen lang sein.`,
    failed: 'Konto konnte nicht angelegt werden.',
    lockedAlready: 'Es existiert bereits ein Owner-Konto. Bitte melde dich an.',
    checklistLength: 'Mindestens 12 Zeichen',
    checklistLower: 'Kleinbuchstabe',
    checklistUpper: 'Großbuchstabe',
    checklistDigit: 'Ziffer',
    strengthWeak: 'Schwach',
    strengthFair: 'Ausreichend',
    strengthStrong: 'Stark',
  },
} as const

const en = {
  onboarding: {
    eyebrow: 'First-run setup',
    title: 'Create the owner account',
    description: 'This is the first start. Create the administrator account — it gets full management rights and is signed in immediately.',
    emailLabel: 'Email address',
    emailPlaceholder: 'name@example.com',
    displayNameLabel: 'Display name',
    displayNamePlaceholder: 'Optional',
    displayNameHint: 'Optional. Defaults to the email address.',
    passwordLabel: 'Password',
    passwordPlaceholder: 'Choose a strong password',
    confirmLabel: 'Confirm password',
    confirmPlaceholder: 'Re-enter password',
    submit: 'Create owner account',
    submitting: 'Creating account',
    mismatch: 'The passwords do not match.',
    weakPassword: 'The password must be at least 12 characters long.',
    failed: 'The account could not be created.',
    lockedAlready: 'An owner account already exists. Please sign in.',
    checklistLength: 'At least 12 characters',
    checklistLower: 'Lowercase letter',
    checklistUpper: 'Uppercase letter',
    checklistDigit: 'Digit',
    strengthWeak: 'Weak',
    strengthFair: 'Fair',
    strengthStrong: 'Strong',
  },
} as const

export const onboardingTexts = { de, en }
