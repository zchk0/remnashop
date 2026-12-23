import { Package, Search } from "lucide-react";
import { useTranslation } from "react-i18next";

import { listPlans } from "@entities/plans/api";
import { CHANNEL_URL_MAX_LENGTH, TASK_DAYS_MAX, TASK_TITLE_MAX_LENGTH } from "@entities/tasker/api";
import { usePermissions } from "@entities/user/use-current-user";
import type { ChannelTaskFormState } from "@features/channel-task-edit/use-channel-task-form";
import { blockNonIntegerKeys } from "@shared/lib/number-input";
import { useAsyncResource } from "@shared/lib/use-async-resource";
import { Button } from "@shared/ui/Button";
import { DialogCard } from "@shared/ui/glass/DialogCard";
import { Field } from "@shared/ui/glass/Field";
import { Input } from "@shared/ui/glass/Input";
import { Switch } from "@shared/ui/glass/Switch";
import { SelectDropdown } from "@shared/ui/SelectDropdown";

function SwitchRow({
  label,
  hint,
  checked,
  onChange,
}: {
  label: string;
  hint: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <div className="flex items-center gap-3">
      <div className="min-w-0 flex-1">
        <p className="text-sm font-medium text-foreground">{label}</p>
        <p className="text-xs text-muted-foreground">{hint}</p>
      </div>
      <Switch checked={checked} onChange={onChange} />
    </div>
  );
}

/** The dialog's save button submits it via form={id}. */
export function ChannelTaskForm({ id, form }: { id: string; form: ChannelTaskFormState }) {
  const { t } = useTranslation();
  const permissions = usePermissions();
  const canLookup = permissions.includes("TASKER_CHANNEL_LOOKUP");
  const canViewPlans = permissions.includes("PLANS_VIEW");
  const [plansState] = useAsyncResource((signal) => (canViewPlans ? listPlans(signal) : Promise.resolve([])));
  const plans = plansState.kind === "ready" ? plansState.data.filter((plan) => !plan.is_trial) : [];
  const { draft, patch, shown, touch, isChannelLocked } = form;

  const planOptions = (selected: string, none: string) => [
    { value: "", label: none },
    ...plans.map((plan) => ({ value: String(plan.id), label: plan.name })),
    // a plan the list doesn't have: deleted, or hidden from this admin
    ...(selected && !plans.some((plan) => String(plan.id) === selected) ? [{ value: selected, label: `#${selected}` }] : []),
  ];
  const watch = (name: Parameters<typeof shown>[0]) => ({
    onBlur: touch(name),
    "aria-invalid": shown(name) !== undefined,
  });
  const daysSuffix = t("tasker.form.daysSuffix");

  return (
    <form
      id={id}
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        if (!form.isSubmitting) void form.submit();
      }}
      className="flex flex-col gap-3"
    >
      {!form.isNew && <p className="px-1 text-xs text-muted-foreground">{t("tasker.form.editNote")}</p>}

      <DialogCard variant="form">
        <Field
          label={t("tasker.form.titleLabel")}
          htmlFor="task-title"
          required
          hint={t("tasker.form.titleHint")}
          error={shown("title")}
        >
          <Input
            id="task-title"
            value={draft.title}
            onChange={(event) => patch({ title: event.target.value })}
            placeholder={t("tasker.form.titlePlaceholder")}
            maxLength={TASK_TITLE_MAX_LENGTH}
            {...watch("title")}
          />
        </Field>
      </DialogCard>

      <DialogCard variant="form" title={t("tasker.form.channelSection")}>
        {canLookup && !isChannelLocked && (
          <Field
            label={t("tasker.form.referenceLabel")}
            htmlFor="task-reference"
            hint={
              form.foundTitle === null
                ? t("tasker.form.referenceHint")
                : t("tasker.form.found", { title: form.foundTitle })
            }
          >
            <div className="flex gap-2">
              <Input
                id="task-reference"
                value={form.reference}
                onChange={(event) => form.setReference(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key !== "Enter") return;
                  event.preventDefault();
                  if (form.reference.trim() && !form.isLookingUp) void form.lookup();
                }}
                placeholder={t("tasker.form.referencePlaceholder")}
                maxLength={CHANNEL_URL_MAX_LENGTH}
                autoComplete="off"
                className="min-w-0 flex-1"
              />
              <Button
                variant="glass"
                icon={Search}
                disabled={!form.reference.trim()}
                isLoading={form.isLookingUp}
                onClick={() => void form.lookup()}
              >
                {t("tasker.form.lookup")}
              </Button>
            </div>
          </Field>
        )}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field
            label={t("tasker.form.channelIdLabel")}
            htmlFor="task-channel-id"
            required
            hint={isChannelLocked ? t("tasker.form.channelLocked") : undefined}
            error={shown("channelId")}
          >
            <Input
              id="task-channel-id"
              value={draft.channelId}
              onChange={(event) => patch({ channelId: event.target.value })}
              placeholder="-1001234567890"
              disabled={isChannelLocked}
              autoComplete="off"
              mono
              {...watch("channelId")}
            />
          </Field>
          <Field
            label={t("tasker.form.channelUrlLabel")}
            htmlFor="task-channel-url"
            required
            hint={t("tasker.form.channelUrlHint")}
            error={shown("channelUrl")}
          >
            <Input
              id="task-channel-url"
              value={draft.channelUrl}
              onChange={(event) => patch({ channelUrl: event.target.value })}
              placeholder="https://t.me/channel"
              maxLength={CHANNEL_URL_MAX_LENGTH}
              autoComplete="off"
              {...watch("channelUrl")}
            />
          </Field>
        </div>
      </DialogCard>

      <DialogCard variant="form" title={t("tasker.form.rewardSection")}>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field label={t("tasker.form.daysLabel")} htmlFor="task-days" error={shown("days")}>
            <Input
              id="task-days"
              type="number"
              min={0}
              max={TASK_DAYS_MAX}
              step="1"
              onKeyDown={blockNonIntegerKeys}
              value={draft.days}
              onChange={(event) => patch({ days: event.target.value })}
              placeholder="0"
              suffix={daysSuffix}
              {...watch("days")}
            />
          </Field>
          <Field
            label={t("tasker.form.discountLabel")}
            info={t("tasker.form.discountHint")}
            htmlFor="task-discount"
            error={shown("discount")}
          >
            <Input
              id="task-discount"
              type="number"
              min={0}
              max={100}
              step="1"
              onKeyDown={blockNonIntegerKeys}
              value={draft.discount}
              onChange={(event) => patch({ discount: event.target.value })}
              placeholder="0"
              suffix="%"
              {...watch("discount")}
            />
          </Field>
        </div>
        <SwitchRow
          label={t("tasker.form.resetTrafficLabel")}
          hint={t("tasker.form.resetTrafficHint")}
          checked={draft.resetTraffic}
          onChange={(resetTraffic) => patch({ resetTraffic })}
        />
        {shown("reward") && <p className="text-xs text-error">{shown("reward")}</p>}
      </DialogCard>

      {form.hasDays && (
        <DialogCard variant="form" title={t("tasker.form.plansSection")}>
          <Field label={t("tasker.form.planLabel")} htmlFor="task-plan" hint={t("tasker.form.planHint")}>
            <SelectDropdown
              variant="well"
              size="compact"
              id="task-plan"
              value={draft.planId}
              onChange={(planId) => patch({ planId })}
              icon={Package}
              placeholder={t("tasker.form.planNone")}
              options={planOptions(draft.planId, t("tasker.form.planNone"))}
            />
          </Field>
          <Field label={t("tasker.form.trialPlanLabel")} htmlFor="task-trial-plan" hint={t("tasker.form.trialPlanHint")}>
            <SelectDropdown
              variant="well"
              size="compact"
              id="task-trial-plan"
              value={draft.trialPlanId}
              onChange={(trialPlanId) => patch({ trialPlanId })}
              icon={Package}
              placeholder={t("tasker.form.trialPlanNone")}
              options={planOptions(draft.trialPlanId, t("tasker.form.trialPlanNone"))}
            />
          </Field>
          {draft.trialPlanId && (
            <Field
              label={t("tasker.form.trialDaysLabel")}
              htmlFor="task-trial-days"
              hint={t("tasker.form.trialDaysHint")}
              error={shown("trialDays")}
            >
              <Input
                id="task-trial-days"
                type="number"
                min={1}
                max={TASK_DAYS_MAX}
                step="1"
                onKeyDown={blockNonIntegerKeys}
                value={draft.trialDays}
                onChange={(event) => patch({ trialDays: event.target.value })}
                placeholder={draft.days}
                suffix={daysSuffix}
                {...watch("trialDays")}
              />
            </Field>
          )}
        </DialogCard>
      )}

      <DialogCard variant="form">
        <Field
          label={t("tasker.form.maxClaimsLabel")}
          htmlFor="task-max-claims"
          hint={t("tasker.form.maxClaimsHint")}
          error={shown("maxClaims")}
        >
          <Input
            id="task-max-claims"
            type="number"
            min={1}
            step="1"
            onKeyDown={blockNonIntegerKeys}
            value={draft.maxClaims}
            onChange={(event) => patch({ maxClaims: event.target.value })}
            placeholder={t("tasker.noLimit")}
            {...watch("maxClaims")}
          />
        </Field>
        {form.isNew && (
          <SwitchRow
            label={t("tasker.form.activeLabel")}
            hint={t("tasker.form.activeHint")}
            checked={draft.isActive}
            onChange={(isActive) => patch({ isActive })}
          />
        )}
      </DialogCard>
    </form>
  );
}
