import type { TranslationDictionary } from '@/i18n/translations'
import { intlLocale } from '@/lib/time'

export function formatCost(micros: number, locale: string) {
  return new Intl.NumberFormat(intlLocale(locale), {
    style: 'currency', currency: 'USD', maximumFractionDigits: 6,
  }).format(micros / 1e6)
}

/** The same meter names apply to running totals and a child's partial result. */
export function meterNames(labels: TranslationDictionary['agent']['overview']): Record<string, string> {
  return {
    tokens: labels.rowTokens, model_calls: labels.usageModel, tool_calls: labels.rowToolCalls, searches: labels.usageSearch,
    input_tokens: labels.usageInput, output_tokens: labels.usageOutput, wall_seconds: labels.usageTime,
    cost_micros: labels.usageCost, children: labels.usageChildren,
  }
}
