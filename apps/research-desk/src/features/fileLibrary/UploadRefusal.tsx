import { X } from '@/components/icons'
import { Button } from '@/components/ui/button'
import { useLocale } from '@/i18n/LocaleProvider'
import { fill } from '@/i18n/fill'
import { cn } from '@/lib/utils'
import { formatBytes } from './helpers'
import type { RefusedUpload } from './uploadLimit'

/**
 * The line that names the files a choice left behind for their size, with the
 * server's limit, until the person closes it or chooses again. The library
 * and the editor's assistant show it where files are taken in.
 */
export function UploadRefusal({
  className,
  onDismiss,
  refused,
}: {
  className?: string
  onDismiss: () => void
  refused: RefusedUpload | null
}) {
  const { locale, t } = useLocale()
  if (!refused || refused.names.length === 0) return null
  return (
    <p className={cn('flex items-start gap-1 t-meta text-warning', className)} data-upload-refused role="status">
      <span className="min-w-0 flex-1 pt-1">
        {fill(t.common.tooLargeToUpload, {
          limit: formatBytes(refused.limitBytes, locale),
          names: refused.names.join(', '),
        })}
      </span>
      <Button aria-label={t.common.close} onClick={onDismiss} size="icon" type="button" variant="ghost">
        <X aria-hidden />
      </Button>
    </p>
  )
}
