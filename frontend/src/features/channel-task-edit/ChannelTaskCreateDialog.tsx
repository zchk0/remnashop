import { ListChecks } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { ChannelTask } from "@entities/tasker/api";
import { ChannelTaskForm } from "@features/channel-task-edit/ChannelTaskForm";
import { useChannelTaskForm } from "@features/channel-task-edit/use-channel-task-form";
import { Button } from "@shared/ui/Button";
import { GLASS_DIALOG_BODY_CLASS, GLASS_DIALOG_FOOTER_CLASS } from "@shared/ui/classes";
import { DialogHeader } from "@shared/ui/glass/DialogHeader";
import { Modal } from "@shared/ui/Modal";
import { useModalClose } from "@shared/ui/modal-hooks";

const FORM_ID = "channel-task-create-form";

interface ChannelTaskCreateDialogProps {
  onClose: () => void;
  onSaved: (task: ChannelTask) => void;
}

export function ChannelTaskCreateDialog({ onClose, onSaved }: ChannelTaskCreateDialogProps) {
  return (
    <Modal onClose={onClose} size="lg" scrollable>
      <ChannelTaskCreateDialogBody onSaved={onSaved} />
    </Modal>
  );
}

function ChannelTaskCreateDialogBody({ onSaved }: Pick<ChannelTaskCreateDialogProps, "onSaved">) {
  const { t } = useTranslation();
  const close = useModalClose();
  const form = useChannelTaskForm(null, (task) => {
    onSaved(task);
    close();
  });

  return (
    <>
      <DialogHeader icon={ListChecks} title={t("tasker.form.createTitle")} />
      <div className={GLASS_DIALOG_BODY_CLASS}>
        <ChannelTaskForm id={FORM_ID} form={form} />
      </div>
      <div className={`${GLASS_DIALOG_FOOTER_CLASS} shrink-0 items-center justify-end`}>
        <Button variant="glass" onClick={close}>
          {t("common.cancel")}
        </Button>
        <Button variant="glassAccent" type="submit" form={FORM_ID} isLoading={form.isSubmitting}>
          {t("common.create")}
        </Button>
      </div>
    </>
  );
}
