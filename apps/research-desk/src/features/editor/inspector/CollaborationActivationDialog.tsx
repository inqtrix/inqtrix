import { LoaderCircle, Share2 } from '@/components/icons'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { useLocale } from '@/i18n/LocaleProvider'
import { translations } from '@/i18n/translations'

export function EditorDocumentShareButton({
  dirty,
  onClick,
  owner,
  serverReady,
  sharingAvailable,
}: {
  dirty: boolean
  onClick: () => void
  owner: boolean
  serverReady: boolean
  sharingAvailable: boolean
}) {
  const { locale } = useLocale()
  const labels = translations[locale].collaborationActivation
  if (!owner) return null
  const disabled = dirty || !serverReady || !sharingAvailable
  const tooltip = dirty
    ? labels.dirty
    : !serverReady
      ? labels.unavailableDocument
      : !sharingAvailable
        ? labels.unavailable
        : labels.share
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span className="inline-flex" tabIndex={disabled ? 0 : undefined}>
          <Button
            aria-label={labels.share}
            className="shrink-0 text-muted-foreground hover:text-foreground"
            disabled={disabled}
            onClick={onClick}
            size="icon"
            type="button"
            variant="ghost"
          >
            <Share2 className="icon-sm" />
          </Button>
        </span>
      </TooltipTrigger>
      <TooltipContent>{tooltip}</TooltipContent>
    </Tooltip>
  )
}

export function CollaborationActivationDialog({
  error,
  onCancel,
  onConfirm,
  open,
  pending,
}: {
  error: string | null
  onCancel: () => void
  onConfirm: () => void
  open: boolean
  pending: boolean
}) {
  const { locale } = useLocale()
  const labels = translations[locale].collaborationActivation
  return (
    <Dialog
      closeLabel={translations[locale].common.cancel}
      description={labels.body}
      dismissable={!pending}
      footer={(
        <>
          <Button disabled={pending} onClick={onCancel} size="sm" type="button" variant="outline">
            {translations[locale].common.cancel}
          </Button>
          <Button disabled={pending} onClick={onConfirm} size="sm" type="button">
            {pending ? <LoaderCircle className="animate-spin" /> : <Share2 />}
            {labels.activate}
          </Button>
        </>
      )}
      onClose={onCancel}
      open={open}
      title={labels.title}
    >
      {error ? <p className="t-meta text-destructive" role="alert">{error || labels.error}</p> : null}
    </Dialog>
  )
}

export function collaborationActivationFallbackError(locale: 'de' | 'en'): string {
  return translations[locale].collaborationActivation.error
}

/** Message for a flush that lost against a concurrent writer (retryable). */
export function collaborationActivationConflictError(locale: 'de' | 'en'): string {
  return translations[locale].collaborationActivation.conflict
}
