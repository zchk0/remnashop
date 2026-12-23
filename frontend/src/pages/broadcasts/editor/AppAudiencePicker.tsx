import { Smartphone } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { AppAudience } from "@entities/broadcasts/api";
import { allValues } from "@shared/lib/all-values";
import { Row } from "@shared/ui/glass/Row";
import { PillTabs } from "@shared/ui/PillTabs";

const AUDIENCES = allValues<AppAudience>()(["EVERYONE", "CUSTOMERS", "GUESTS"]);

interface AppAudiencePickerProps {
  value: AppAudience;
  onChange: (value: AppAudience) => void;
  disabled: boolean;
}

export function AppAudiencePicker({ value, onChange, disabled }: AppAudiencePickerProps) {
  const { t } = useTranslation();
  return (
    <Row
      icon={Smartphone}
      label={t("broadcasts.editor.app.audience")}
      description={t(`broadcasts.editor.app.audienceHint.${value}`)}
    >
      <PillTabs
        items={AUDIENCES.map((key) => ({ key, label: t(`broadcasts.editor.app.audienceOption.${key}`) }))}
        activeKey={value}
        onSelect={onChange}
        disabled={disabled}
      />
    </Row>
  );
}
