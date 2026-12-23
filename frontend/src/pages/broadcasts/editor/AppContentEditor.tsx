import { useTranslation } from "react-i18next";

import { MAX_APP_TEXT_LENGTH, MAX_APP_TITLE_LENGTH } from "@entities/broadcasts/api";
import type { AppButtonKind } from "@entities/broadcasts/api";
import { allValues } from "@shared/lib/all-values";
import { ChoiceChip } from "@shared/ui/ChoiceChip";
import { Field } from "@shared/ui/glass/Field";
import { Input, TextArea } from "@shared/ui/glass/Input";

import type { EditorForm } from "@pages/broadcasts/editor/form";

const APP_BUTTONS = allValues<AppButtonKind>()(["APP_PLANS", "APP_CHANNEL", "APP_YEAR_SUMMARY"]);
const TEXT_ROWS = 8;

interface AppContentEditorProps {
  form: EditorForm;
  onChange: (form: EditorForm) => void;
  disabled: boolean;
}

/** An app announcement: a title, plain text and at most one button; one version for every language. */
export function AppContentEditor({ form, onChange, disabled }: AppContentEditorProps) {
  const { t } = useTranslation();
  const setApp = (patch: Partial<EditorForm["app"]>) => onChange({ ...form, app: { ...form.app, ...patch } });

  return (
    <div className="mt-4 flex flex-col gap-3">
      <Field label={t("broadcasts.editor.app.title")} htmlFor="broadcast-app-title" required>
        <Input
          id="broadcast-app-title"
          type="text"
          value={form.title ?? ""}
          maxLength={MAX_APP_TITLE_LENGTH}
          disabled={disabled}
          onChange={(event) => onChange({ ...form, title: event.target.value || null })}
        />
      </Field>
      <Field
        label={t("broadcasts.editor.app.text")}
        htmlFor="broadcast-app-text"
        required
        hint={`${form.app.text.length} / ${MAX_APP_TEXT_LENGTH}`}
      >
        <TextArea
          id="broadcast-app-text"
          rows={TEXT_ROWS}
          value={form.app.text}
          maxLength={MAX_APP_TEXT_LENGTH}
          disabled={disabled}
          onChange={(event) => setApp({ text: event.target.value })}
        />
      </Field>
      <Field label={t("broadcasts.editor.app.button")} hint={t("broadcasts.editor.app.buttonHint")}>
        <div className="flex flex-wrap gap-1.5">
          <ChoiceChip active={form.app.button === null} disabled={disabled} onClick={() => setApp({ button: null })}>
            {t("broadcasts.editor.app.noButton")}
          </ChoiceChip>
          {APP_BUTTONS.map((kind) => (
            <ChoiceChip key={kind} active={form.app.button === kind} disabled={disabled} onClick={() => setApp({ button: kind })}>
              {t(`broadcasts.editor.app.buttonKind.${kind}`)}
            </ChoiceChip>
          ))}
        </div>
      </Field>
    </div>
  );
}
