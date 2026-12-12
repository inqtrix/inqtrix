/**
 * Texts of signing in: the lock page.
 * `i18n/translations.ts` spreads them into both locales; a component reads them as `t.<group>`.
 */

const PROJECT_REPOSITORY_URL = 'https://github.com/inqtrix/inqtrix'

const de = {
  authLock: {
    title: 'Willkommen bei Inqtrix',
    eyebrow: 'Self-hosted · Recherche und Dokumente',
    openSourceBadge: 'Open Source',
    description: 'Durchsuche das Web und deine eigenen Dokumente, bewerte Quellen und Aussagen und entwickle zitierte Berichte. Arbeite im Gespräch und im Editor weiter.',
    flowSteps: ['Frage', 'Quellen', 'Belege', 'Bericht', 'Editor', 'Wissen'],
    accessTitle: 'Geschützter Zugriff',
    accessDescription: 'Dieser Inqtrix-Server ist gesichert. Gib den Bearer-Token des Webservers ein, um fortzufahren.',
    tokenLabel: 'Bearer-Token',
    ssoTitle: 'Anmeldung über den Identity-Provider',
    ssoDescription: 'Dieser Server nutzt Single Sign-On. Die Anmeldung öffnet die Login-Seite deines Identity-Providers; danach geht es hier weiter.',
    ssoButton: 'Mit SSO anmelden',
    tokenPlaceholder: 'Token eingeben',
    submit: 'Zugriff freischalten',
    submitting: 'Token wird geprüft',
    tokenRequired: 'Bitte gib einen Bearer-Token ein.',
    tokenRejected: 'Token wurde nicht akzeptiert.',
    tokenCheckFailed: 'Token konnte gerade nicht geprüft werden.',
    memoryOnly: 'Zugangsdaten werden nur im Speicher dieser Browser-Sitzung gehalten und nicht exportiert.',
    credentialTitle: 'Anmeldung',
    credentialDescriptionLocal: 'Melde dich mit deiner E-Mail-Adresse und deinem Passwort an.',
    emailLabel: 'E-Mail-Adresse',
    emailPlaceholder: 'name@beispiel.de',
    passwordLabel: 'Passwort',
    passwordPlaceholder: 'Passwort eingeben',
    signIn: 'Anmelden',
    signingIn: 'Anmeldung läuft',
    credentialRequired: 'Bitte gib Anmeldedaten ein.',
    credentialRejected: 'Anmeldedaten wurden nicht akzeptiert.',
    credentialCheckFailed: 'Anmeldung konnte gerade nicht durchgeführt werden.',
    credentialRateLimited: 'Zu viele Versuche. Bitte kurz warten und erneut versuchen.',
    gateway: {
      outcomeLabel: 'Kennung für die Administration',
      actions: {
        reload: 'Neu laden',
        retry: 'Erneut versuchen',
        signInAgain: 'Erneut anmelden',
      },
      states: {
        noGatewaySignIn: {
          title: 'Keine Gateway-Anmeldung erkannt',
          description: 'Inqtrix ist nur über das Anmelde-Gateway deiner Organisation erreichbar, und diese Anfrage kam ohne dessen Anmeldung an. Lade die Seite neu; bleibt es dabei, öffne Inqtrix über die Adresse des Gateways.',
        },
        renewGatewaySignIn: {
          title: 'Anmeldung beim Gateway erneuern',
          description: 'Statt Inqtrix hat das Anmelde-Gateway geantwortet, etwa weil seine Anmeldung abgelaufen ist. Neu laden zeigt die Anmeldung des Gateways.',
        },
        signedOut: {
          title: 'Abgemeldet',
          description: 'Du hast dich von Inqtrix abgemeldet. Eine neue Sitzung beginnt erst, wenn du dich erneut anmeldest. Deine Anmeldung am Gateway endet damit nicht; solange sie besteht, meldet „Erneut anmelden“ dich ohne Passwort an.',
        },
        signedOutAtGateway: {
          title: 'Abgemeldet',
          description: 'Du hast dich von Inqtrix abgemeldet, und die Abmeldung wurde am Gateway fortgesetzt. Eine neue Sitzung beginnt erst, wenn du dich erneut anmeldest.',
        },
        accountDisabled: {
          title: 'Konto gesperrt',
          description: 'Dein Konto ist in Inqtrix gesperrt. Wende dich an die Administration.',
        },
        notProvisioned: {
          title: 'Noch nicht bereitgestellt',
          description: 'Dein Konto ist in Inqtrix noch nicht bereitgestellt. Das geschieht beim nächsten Abgleich mit dem Identitätssystem deiner Organisation (bei Microsoft Entra etwa alle 40 Minuten). Bleibt es danach dabei, wende dich an die Administration.',
        },
        accessNotGranted: {
          title: 'Kein Zugang freigegeben',
          description: 'Für dein Konto ist der Zugang zu Inqtrix nicht freigegeben. Wende dich an die Administration.',
        },
        emailUnverified: {
          title: 'Keine bestätigte E-Mail',
          description: 'Deine Anmeldung trägt keine vom Identitätsanbieter bestätigte E-Mail-Adresse, die diese Installation verlangt. Wende dich an die Administration.',
        },
        signInFailed: {
          title: 'Anmeldung über das Gateway fehlgeschlagen',
          description: 'Inqtrix konnte die Anmeldung des Gateways nicht annehmen. Lade die Seite neu; bleibt es dabei, nenne der Administration die angezeigte Kennung.',
        },
        serviceUnavailable: {
          title: 'Anmeldedienst vorübergehend nicht erreichbar',
          description: 'Inqtrix kann die Anmeldung gerade nicht prüfen. Versuch es gleich noch einmal.',
        },
      },
    },
    noticeTitle: 'Nutzungshinweise',
    benefitResearch: 'Eine Recherche starten, ihren Fortschritt live verfolgen und den Bericht im Gespräch vertiefen.',
    benefitKnowledge: 'Eigene Dokumentensammlungen durchsuchen und Fragen mit Quellenbelegen beantworten.',
    benefitEditor: 'KI-Revisionen als nachverfolgte Änderungen prüfen und nach Word exportieren.',
    benefitPrompts: 'Vorlagen im Gespräch und im Editor wiederverwenden.',
    experimentalNote: 'Experimentelle Software. Ergebnisse können unvollständig oder fehlerhaft sein.',
    signInAcknowledgement: 'Mit der Anmeldung bestätigst du, dass du diese Hinweise gelesen hast.',
    documentationLabel: 'Dokumentation',
    documentationUrl: `${PROJECT_REPOSITORY_URL}/blob/main/docs/README.md`,
    repositoryLabel: 'Quellcode',
    repositoryUrl: PROJECT_REPOSITORY_URL,
    licenseLabel: 'Apache-2.0',
    licenseUrl: `${PROJECT_REPOSITORY_URL}/blob/main/LICENSE`,
    notices: [
      'Inqtrix ist ein KI-System. Antworten, Berichte und Vorschläge werden von Sprachmodellen erzeugt.',
      'KI-Ergebnisse können falsch, unvollständig oder veraltet sein. Prüfe wichtige Aussagen und Quellen selbst.',
      'Keine Rechts-, Medizin-, Finanz- oder sonstige professionelle Beratung.',
      'Prompts, Suchanfragen und Kontext können an konfigurierte Drittanbieter übertragen werden.',
      'Betrieb, Zugriffsschutz, Compliance und sichere Konfiguration liegen in Verantwortung des Operators.',
      'Diese Software wird ohne Gewährleistung bereitgestellt; Details stehen in der LICENSE-Datei.',
      'Open Source unter Apache-2.0.',
    ],
  },
} as const

const en = {
  authLock: {
    title: 'Welcome to Inqtrix',
    eyebrow: 'Self-hosted · Research and documents',
    openSourceBadge: 'Open Source',
    description: 'Search the web and your own documents, assess sources and claims, and develop cited reports. Continue in a conversation and in the editor.',
    flowSteps: ['Question', 'Sources', 'Evidence', 'Report', 'Editor', 'Knowledge'],
    accessTitle: 'Secured access',
    accessDescription: 'This Inqtrix server is protected. Enter the web server Bearer token to continue.',
    tokenLabel: 'Bearer token',
    ssoTitle: 'Sign in with your identity provider',
    ssoDescription: 'This server uses single sign-on. Signing in opens your identity provider, then returns you here.',
    ssoButton: 'Sign in with SSO',
    tokenPlaceholder: 'Enter token',
    submit: 'Unlock access',
    submitting: 'Checking token',
    tokenRequired: 'Enter a Bearer token.',
    tokenRejected: 'Token was not accepted.',
    tokenCheckFailed: 'Token could not be checked right now.',
    memoryOnly: 'Access details are kept only in memory for this browser session and are not exported.',
    credentialTitle: 'Sign in',
    credentialDescriptionLocal: 'Sign in with your email address and password.',
    emailLabel: 'Email address',
    emailPlaceholder: 'name@example.com',
    passwordLabel: 'Password',
    passwordPlaceholder: 'Enter password',
    signIn: 'Sign in',
    signingIn: 'Signing in',
    credentialRequired: 'Please enter your credentials.',
    credentialRejected: 'Those credentials were not accepted.',
    credentialCheckFailed: 'Sign-in could not be completed right now.',
    credentialRateLimited: 'Too many attempts. Please wait a moment and try again.',
    gateway: {
      outcomeLabel: 'Identifier for your administrator',
      actions: {
        reload: 'Reload',
        retry: 'Try again',
        signInAgain: 'Sign in again',
      },
      states: {
        noGatewaySignIn: {
          title: 'No gateway sign-in detected',
          description: "Inqtrix can only be reached through your organization's sign-in gateway, and this request arrived without its sign-in. Reload the page; if it stays this way, open Inqtrix through the gateway's address.",
        },
        renewGatewaySignIn: {
          title: 'Renew your gateway sign-in',
          description: "The sign-in gateway answered instead of Inqtrix, for example because its sign-in expired. Reloading shows the gateway's sign-in.",
        },
        signedOut: {
          title: 'Signed out',
          description: 'You signed out of Inqtrix. A new session starts only when you sign in again. Your sign-in at the gateway does not end with this; while it lasts, "Sign in again" signs you in without a password.',
        },
        signedOutAtGateway: {
          title: 'Signed out',
          description: 'You signed out of Inqtrix, and the sign-out continued at the gateway. A new session starts only when you sign in again.',
        },
        accountDisabled: {
          title: 'Account disabled',
          description: 'Your Inqtrix account is disabled. Please contact your administrator.',
        },
        notProvisioned: {
          title: 'Not provisioned yet',
          description: "Your account is not provisioned in Inqtrix yet. That happens with the next sync from your organization's identity system (about every 40 minutes for Microsoft Entra). If it stays this way after that, please contact your administrator.",
        },
        accessNotGranted: {
          title: 'Access not granted',
          description: 'Access to Inqtrix is not granted for your account. Please contact your administrator.',
        },
        emailUnverified: {
          title: 'No verified email',
          description: 'Your sign-in carries no email address verified by the identity provider, which this installation requires. Please contact your administrator.',
        },
        signInFailed: {
          title: 'Gateway sign-in failed',
          description: "Inqtrix could not accept the gateway's sign-in. Reload the page; if it stays this way, give your administrator the identifier shown.",
        },
        serviceUnavailable: {
          title: 'Sign-in service temporarily unavailable',
          description: 'Inqtrix cannot check the sign-in right now. Please try again in a moment.',
        },
      },
    },
    noticeTitle: 'Usage notices',
    benefitResearch: 'Start a research, follow its progress live, and take the report further in a conversation.',
    benefitKnowledge: 'Search your document collections and ask questions with citations.',
    benefitEditor: 'Review AI revisions as tracked changes and export to Word.',
    benefitPrompts: 'Reuse templates in conversations and in the editor.',
    experimentalNote: 'Experimental software. Results may be incomplete or wrong.',
    signInAcknowledgement: 'By signing in you confirm that you have read these notices.',
    documentationLabel: 'Documentation',
    documentationUrl: `${PROJECT_REPOSITORY_URL}/blob/main/docs/README.md`,
    repositoryLabel: 'Source code',
    repositoryUrl: PROJECT_REPOSITORY_URL,
    licenseLabel: 'Apache-2.0',
    licenseUrl: `${PROJECT_REPOSITORY_URL}/blob/main/LICENSE`,
    notices: [
      'Inqtrix is an AI system. Answers, reports, and suggestions are generated by language models.',
      'AI outputs can be wrong, incomplete, or outdated. Verify important claims and sources yourself.',
      'No legal, medical, financial, or other professional advice.',
      'Prompts, search queries, and context may be sent to configured third-party providers.',
      'Operation, access control, compliance, and secure configuration remain the operator responsibility.',
      'This software is provided without warranty; see LICENSE for details.',
      'Open source under Apache-2.0.',
    ],
  },
} as const

export const authTexts = { de, en }
