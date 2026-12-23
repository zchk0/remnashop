import { Banknote, MousePointerClick, Palette, Settings2, Users } from "lucide-react";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import {
  BUTTON_TEXT_MAX_LENGTH,
  SUBSCRIBER_PRICE_MAX_LENGTH,
  updateTaskerSettings,
  type TaskerAudience,
  type TaskerSettings,
} from "@entities/tasker/api";
import { usePermissions } from "@entities/user/use-current-user";
import { getErrorMessage } from "@shared/api/http";
import { allValues } from "@shared/lib/all-values";
import { normalizePositiveInt } from "@shared/lib/chip-normalizers";
import { toast } from "@shared/lib/toast";
import { useFieldValidation } from "@shared/lib/use-field-validation";
import { ChipsInput } from "@shared/ui/ChipsInput";
import { Field } from "@shared/ui/glass/Field";
import { Input } from "@shared/ui/glass/Input";
import { Row } from "@shared/ui/glass/Row";
import { Section, SectionRows } from "@shared/ui/glass/Section";
import { StatusSwitch } from "@shared/ui/glass/StatusSwitch";
import { PillTabs } from "@shared/ui/PillTabs";
import { SaveFooter } from "@shared/ui/SaveFooter";

const AUDIENCES = allValues<TaskerAudience>()(["admins", "selected", "all"]);
type ButtonColor = NonNullable<TaskerSettings["button_color"]>;
const BUTTON_COLORS = allValues<ButtonColor>()(["primary", "success", "danger"]);
// Telegram's own look, null in the API
const DEFAULT_COLOR = "default";

interface TaskerSettingsFormProps {
  settings: TaskerSettings;
  onSaved: (settings: TaskerSettings) => void;
}

export function TaskerSettingsForm({ settings, onSaved }: TaskerSettingsFormProps) {
  const { t } = useTranslation();
  const canUpdate = usePermissions().includes("TASKER_SETTINGS_UPDATE");
  const [draft, setDraft] = useState(settings);
  const [isSaving, setIsSaving] = useState(false);
  const validation = useFieldValidation<"text" | "price">();
  const isLocked = !canUpdate || isSaving;

  const patch = (changes: Partial<TaskerSettings>) => setDraft((prev) => ({ ...prev, ...changes }));

  const required = (value: string) => (value.trim() ? null : t("errors.validation.required"));
  const textError = validation.visible("text", required(draft.button_text));
  const priceError = validation.visible("price", required(draft.subscriber_price));

  const dirty =
    draft.enabled !== settings.enabled ||
    draft.audience !== settings.audience ||
    draft.allowed_telegram_ids.join() !== settings.allowed_telegram_ids.join() ||
    draft.button_text !== settings.button_text ||
    draft.button_color !== settings.button_color ||
    draft.subscriber_price !== settings.subscriber_price;

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    validation.submit();
    if (required(draft.button_text) || required(draft.subscriber_price)) return;
    setIsSaving(true);
    try {
      const saved = await updateTaskerSettings({
        enabled: draft.enabled,
        audience: draft.audience,
        allowed_telegram_ids: draft.allowed_telegram_ids,
        button_text: draft.button_text.trim(),
        button_color: draft.button_color,
        subscriber_price: draft.subscriber_price.trim(),
      });
      setDraft(saved);
      onSaved(saved);
      validation.reset();
      toast.success(t("common.saved"));
    } catch (err) {
      toast.error(getErrorMessage(err, t("common.errors.generic")));
    } finally {
      setIsSaving(false);
    }
  };

  return (
    <form noValidate onSubmit={(event) => void handleSubmit(event)}>
      <Section
        icon={Settings2}
        title={t("tasker.settings.title")}
        description={t("tasker.settings.description")}
        aside={
          <StatusSwitch
            checked={draft.enabled}
            onChange={(enabled) => patch({ enabled })}
            saved={settings.enabled}
            disabled={isLocked}
            label={t(settings.enabled ? "tasker.settings.enabled" : "tasker.settings.disabled")}
          />
        }
        footer={canUpdate && <SaveFooter dirty={dirty} saving={isSaving} />}
      >
        <fieldset disabled={isLocked} className="contents">
          <SectionRows>
            <Row
              icon={Users}
              label={t("tasker.settings.audienceLabel")}
              description={t(`tasker.settings.audienceHint.${draft.audience}`)}
              expanded={draft.audience === "selected"}
              chevron={false}
              panel={
                <Field
                  label={t("tasker.settings.telegramIdsLabel")}
                  htmlFor="tasker-telegram-ids"
                  hint={draft.allowed_telegram_ids.length === 0 ? t("tasker.settings.telegramIdsEmpty") : undefined}
                >
                  <ChipsInput
                    id="tasker-telegram-ids"
                    values={draft.allowed_telegram_ids.map(String)}
                    onChange={(ids) => patch({ allowed_telegram_ids: ids.map(Number) })}
                    normalize={normalizePositiveInt}
                    inputMode="numeric"
                    placeholder="123456789"
                  />
                </Field>
              }
            >
              <PillTabs
                items={AUDIENCES.map((audience) => ({ key: audience, label: t(`tasker.settings.audience.${audience}`) }))}
                activeKey={draft.audience}
                onSelect={(audience) => patch({ audience })}
                disabled={isLocked}
              />
            </Row>
            <Row
              icon={MousePointerClick}
              label={t("tasker.settings.buttonTextLabel")}
              description={textError ? <span className="text-error">{textError}</span> : t("tasker.settings.buttonTextHint")}
            >
              <Input
                size="sm"
                className="w-72 max-w-full"
                value={draft.button_text}
                onChange={(event) => patch({ button_text: event.target.value })}
                onBlur={validation.touch("text")}
                aria-invalid={textError !== undefined}
                maxLength={BUTTON_TEXT_MAX_LENGTH}
              />
            </Row>
            <Row icon={Palette} label={t("tasker.settings.buttonColorLabel")}>
              <PillTabs
                items={[
                  { key: DEFAULT_COLOR, label: t("tasker.settings.buttonColorDefault") },
                  ...BUTTON_COLORS.map((color) => ({ key: color, label: t(`dialogs.inspector.buttonStyles.${color}`) })),
                ]}
                activeKey={draft.button_color ?? DEFAULT_COLOR}
                onSelect={(color) => patch({ button_color: BUTTON_COLORS.find((value) => value === color) ?? null })}
                disabled={isLocked}
              />
            </Row>
            <Row
              icon={Banknote}
              label={t("tasker.settings.subscriberPriceLabel")}
              description={
                priceError ? <span className="text-error">{priceError}</span> : t("tasker.settings.subscriberPriceHint")
              }
            >
              <Input
                size="sm"
                className="w-72 max-w-full"
                value={draft.subscriber_price}
                onChange={(event) => patch({ subscriber_price: event.target.value })}
                onBlur={validation.touch("price")}
                aria-invalid={priceError !== undefined}
                maxLength={SUBSCRIBER_PRICE_MAX_LENGTH}
              />
            </Row>
          </SectionRows>
        </fieldset>
      </Section>
    </form>
  );
}
