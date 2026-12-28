// How often an operator alert that lasts is sent to Discord again; only on the operator's account.
import { useState } from "react"
import { toast } from "sonner"

import { Field, FieldLabel } from "@/components/ui/field"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { fetchApiJson } from "@/lib/api_client"
import type { AccountDiscordWebhook } from "@/lib/api_types"

// The reminder choices; the API takes any whole hour from 0 to 168, and one set there shows too.
const operatorAlertRepeatHourChoices = [0, 1, 2, 4, 8, 12, 24]

function describeOperatorAlertRepeatHours(repeatHours: number): string {
  if (repeatHours === 0) return "Off, alert once"
  return repeatHours === 1 ? "Every hour" : `Every ${repeatHours} hours`
}

export function OperatorAlertRepeatField({
  repeatHours,
  onSaved,
  onActionFailure,
}: {
  repeatHours: number
  onSaved(updatedDiscordWebhook: AccountDiscordWebhook): void
  onActionFailure(actionFailure: unknown): Promise<void>
}) {
  const [isSaving, setIsSaving] = useState(false)
  const repeatHourChoices = operatorAlertRepeatHourChoices.includes(repeatHours)
    ? operatorAlertRepeatHourChoices
    : [...operatorAlertRepeatHourChoices, repeatHours].sort((left, right) => left - right)

  async function saveRepeatHours(nextRepeatHours: number) {
    setIsSaving(true)
    try {
      const updatedDiscordWebhook = await fetchApiJson<AccountDiscordWebhook>("/api/v1/account/discord-webhook/operator-alert-repeat", {
        method: "PUT",
        body: { operator_alert_repeat_hours: nextRepeatHours },
      })
      onSaved(updatedDiscordWebhook)
      toast.success(nextRepeatHours === 0 ? "Alert reminders off." : `Alert reminders ${describeOperatorAlertRepeatHours(nextRepeatHours).toLowerCase()}.`)
    } catch (saveFailure) {
      await onActionFailure(saveFailure)
    } finally {
      setIsSaving(false)
    }
  }

  return (
    <Field>
      <FieldLabel htmlFor="settings_operator_alert_repeat_select">Alert reminders</FieldLabel>
      <Select value={String(repeatHours)} disabled={isSaving} onValueChange={(nextValue) => void saveRepeatHours(Number(nextValue))}>
        <SelectTrigger id="settings_operator_alert_repeat_select" className="h-12! w-full rounded-xl text-base">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {repeatHourChoices.map((repeatHourChoice) => (
            <SelectItem key={repeatHourChoice} value={String(repeatHourChoice)} className="min-h-11">
              {describeOperatorAlertRepeatHours(repeatHourChoice)}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <p className="px-1 text-sm text-muted-foreground">
        How often a problem that needs you is sent here again while it lasts. Activity shows each one either way.
      </p>
    </Field>
  )
}
