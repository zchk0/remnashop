import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";

import { EMPTY_AUDIENCE } from "@entities/broadcasts/api";
import type { BroadcastDelivery } from "@entities/broadcasts/api";
import { ArrowUpDown, ImageIcon, Link2, Mail, Megaphone, Send } from "lucide-react";

import { TELEGRAM_CHANNEL_SECTION_ID } from "@features/bot-requirements/TelegramChannelForm";
import { Row } from "@shared/ui/glass/Row";
import { Switch } from "@shared/ui/glass/Switch";
import { PillTabs } from "@shared/ui/PillTabs";
import { SelectDropdown } from "@shared/ui/SelectDropdown";

import { AppAudiencePicker } from "@pages/broadcasts/editor/AppAudiencePicker";
import { sendsTelegram, setDelivery, setEmailFallback } from "@pages/broadcasts/editor/form";
import type { EditorForm } from "@pages/broadcasts/editor/form";
import { allValues } from "@shared/lib/all-values";

const DELIVERIES = allValues<BroadcastDelivery>()(["TELEGRAM", "EMAIL", "ALL", "APP"]);
const PREVIEW_SIZES = allValues<EditorForm["link_preview"]["size"]>()(["AUTO", "SMALL", "LARGE"]);

interface DeliveryPickerProps {
  form: EditorForm;
  onChange: (form: EditorForm) => void;
  channelName: string | null;
  channelMissing: boolean;
  hasMedia: boolean;
  disabled: boolean;
}

export function DeliveryPicker({ form, onChange, channelName, channelMissing, hasMedia, disabled }: DeliveryPickerProps) {
  const { t } = useTranslation();
  const telegram = sendsTelegram(form);
  const preview = form.link_preview;
  const updatePreview = (patch: Partial<typeof preview>) =>
    onChange({ ...form, link_preview: { ...preview, ...patch } });
  return (
    <>
      <Row
        icon={Send}
        label={t("broadcasts.editor.delivery.title")}
        description={t(`broadcasts.editor.delivery.hint.${form.delivery}`)}
      >
        {/* phone: three options don't fit beside the icon, a dropdown does */}
        <div className="max-md:hidden">
          <PillTabs
            items={DELIVERIES.map((delivery) => ({ key: delivery, label: t(`broadcasts.editor.delivery.option.${delivery}`) }))}
            activeKey={form.delivery}
            onSelect={(delivery) => onChange(setDelivery(form, delivery))}
            disabled={disabled}
          />
        </div>
        <div className="md:hidden">
          <SelectDropdown
            size="compact"
            glassPopover
            value={form.delivery}
            placeholder=""
            options={DELIVERIES.map((delivery) => ({ value: delivery, label: t(`broadcasts.editor.delivery.option.${delivery}`) }))}
            onChange={(delivery) => onChange(setDelivery(form, delivery as BroadcastDelivery))}
            disabled={disabled}
          />
        </div>
      </Row>
      {form.delivery === "APP" && (
        <AppAudiencePicker
          value={form.audience.app_audience}
          disabled={disabled}
          // customer filters don't apply to installations
          onChange={(app_audience) => onChange({ ...form, audience: { ...EMPTY_AUDIENCE, app_audience } })}
        />
      )}
      {form.delivery === "TELEGRAM" && (
        <Row
          icon={Mail}
          label={t("broadcasts.editor.delivery.fallback.title")}
          description={t("broadcasts.editor.delivery.fallback.hint")}
        >
          <Switch
            checked={form.email_fallback}
            disabled={disabled}
            onChange={(on) => onChange(setEmailFallback(form, on))}
          />
        </Row>
      )}
      {telegram && (
        <Row
          icon={Megaphone}
          label={
            channelName
              ? t("broadcasts.editor.channel.titleNamed", { name: channelName })
              : t("broadcasts.editor.channel.title")
          }
          description={
            channelMissing ? (
              <Link
                to={`/dashboard/settings/bot#${TELEGRAM_CHANNEL_SECTION_ID}`}
                className="text-primary hover:underline"
              >
                {t("broadcasts.editor.channel.missing")}
              </Link>
            ) : (
              t("broadcasts.editor.channel.hint")
            )
          }
        >
          <Switch
            checked={form.post_to_channel}
            disabled={disabled || (channelMissing && !form.post_to_channel)}
            onChange={(post_to_channel) => onChange({ ...form, post_to_channel })}
          />
        </Row>
      )}
      {telegram && (
        <Row
          icon={Link2}
          label={t("broadcasts.editor.linkPreview.title")}
          description={hasMedia ? t("broadcasts.editor.linkPreview.media") : t("broadcasts.editor.linkPreview.hint")}
        >
          <Switch
            checked={preview.enabled && !hasMedia}
            disabled={disabled || hasMedia}
            onChange={(enabled) => updatePreview({ enabled })}
          />
        </Row>
      )}
      {telegram && preview.enabled && !hasMedia && (
        <>
          <Row icon={ArrowUpDown} label={t("broadcasts.editor.linkPreview.position")} stackOnPhone>
            <PillTabs
              items={[
                { key: "below", label: t("broadcasts.editor.linkPreview.below") },
                { key: "above", label: t("broadcasts.editor.linkPreview.above") },
              ]}
              activeKey={preview.above_text ? "above" : "below"}
              onSelect={(key) => updatePreview({ above_text: key === "above" })}
              disabled={disabled}
            />
          </Row>
          <Row
            icon={ImageIcon}
            label={t("broadcasts.editor.linkPreview.size")}
            description={t("broadcasts.editor.linkPreview.sizeHint")}
            stackOnPhone
          >
            <PillTabs
              items={PREVIEW_SIZES.map((key) => ({ key, label: t(`broadcasts.editor.linkPreview.sizes.${key}`) }))}
              activeKey={preview.size}
              onSelect={(size) => updatePreview({ size })}
              disabled={disabled}
            />
          </Row>
        </>
      )}
    </>
  );
}
