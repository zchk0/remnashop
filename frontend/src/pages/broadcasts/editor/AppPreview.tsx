import { useTranslation } from "react-i18next";

import { GLASS_PLATE_CLASS } from "@shared/ui/classes";

import type { EditorForm } from "@pages/broadcasts/editor/form";

/** The announcement as the app's feed opens it; the push shows the same title and the text's start. */
export function AppPreview({ form }: { form: EditorForm }) {
  const { t } = useTranslation();
  const text = form.app.text.trim();
  return (
    <div className={`${GLASS_PLATE_CLASS} mt-4 flex flex-col gap-2 p-4`}>
      <span className="break-words text-base font-semibold text-foreground">
        {form.title?.trim() || t("broadcasts.untitled")}
      </span>
      <span className={`whitespace-pre-wrap break-words text-sm leading-relaxed ${text ? "text-foreground" : "text-muted-foreground"}`}>
        {text || t("broadcasts.editor.preview.empty")}
      </span>
      {form.app.button && (
        <span className="mt-1 truncate rounded-lg border border-white/[0.12] px-3 py-2 text-center text-sm text-foreground">
          {t(`broadcasts.editor.app.buttonKind.${form.app.button}`)}
        </span>
      )}
    </div>
  );
}
