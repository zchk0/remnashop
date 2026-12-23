import {
  CalendarDays,
  CalendarPlus,
  CircleCheckBig,
  Gift,
  Hash,
  History,
  Info,
  Link2,
  ListChecks,
  Package,
  Pause,
  Pencil,
  Percent,
  Play,
  Repeat,
  RotateCcw,
  Send,
  Settings2,
  Trash2,
  Users,
} from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { listPlans } from "@entities/plans/api";
import {
  deleteChannelTask,
  getChannelTask,
  resetTaskCompletions,
  updateChannelTask,
  type ChannelTask,
} from "@entities/tasker/api";
import { channelTaskState, TASK_STATE_TONE } from "@entities/tasker/display";
import { usePermissions } from "@entities/user/use-current-user";
import { ChannelTaskForm } from "@features/channel-task-edit/ChannelTaskForm";
import { useChannelTaskForm } from "@features/channel-task-edit/use-channel-task-form";
import { TaskClaimsList } from "@features/task-claims/TaskClaimsList";
import { getErrorMessage } from "@shared/api/http";
import { formatDate } from "@shared/lib/relative-time";
import { toast } from "@shared/lib/toast";
import { useAsyncResource } from "@shared/lib/use-async-resource";
import { ActionMenu, type ActionMenuItem } from "@shared/ui/ActionMenu";
import { Badge } from "@shared/ui/Badge";
import { Button } from "@shared/ui/Button";
import { GLASS_DIALOG_BODY_CLASS, GLASS_DIALOG_FOOTER_CLASS } from "@shared/ui/classes";
import { ConfirmDialog } from "@shared/ui/ConfirmDialog";
import { DialogTabs, type DialogTabItem } from "@shared/ui/DialogTabs";
import { AnimatedHeight } from "@shared/ui/glass/AnimatedHeight";
import { DialogCard } from "@shared/ui/glass/DialogCard";
import { DialogHeader } from "@shared/ui/glass/DialogHeader";
import { InfoRow } from "@shared/ui/InfoRow";
import { Modal } from "@shared/ui/Modal";
import { useModalClose } from "@shared/ui/modal-hooks";

type DetailsTab = "overview" | "history";

const FORM_ID = "channel-task-edit-form";

interface ChannelTaskDetailsDialogProps {
  task: ChannelTask;
  /** the task or one of its rewards changed: the page refetches */
  onChanged: () => void;
  onClose: () => void;
}

export function ChannelTaskDetailsDialog({ onClose, ...props }: ChannelTaskDetailsDialogProps) {
  return (
    <Modal onClose={onClose} size="lg" scrollable>
      <ChannelTaskDetailsDialogBody {...props} />
    </Modal>
  );
}

function ChannelTaskDetailsDialogBody({
  task: initialTask,
  onChanged,
}: Omit<ChannelTaskDetailsDialogProps, "onClose">) {
  const { t } = useTranslation();
  const close = useModalClose();
  const permissions = usePermissions();
  const canUpdate = permissions.includes("TASKER_TASKS_UPDATE");
  const canReset = permissions.includes("TASKER_COMPLETIONS_RESET");
  const canDelete = permissions.includes("TASKER_TASKS_DELETE");
  const canViewClaims = permissions.includes("TASKER_CLAIMS_VIEW");
  const canRefetch = permissions.includes("TASKER_TASKS_DETAIL_VIEW");
  const [task, setTask] = useState(initialTask);
  const [tab, setTab] = useState<DetailsTab>("overview");
  const [isEditing, setIsEditing] = useState(false);
  const [confirming, setConfirming] = useState<"reset" | "delete" | null>(null);
  const [claimsToken, setClaimsToken] = useState(0);

  const state = channelTaskState(task);

  const saved = (updated: ChannelTask) => {
    setTask(updated);
    onChanged();
  };

  const handleClaimsChanged = () => {
    onChanged();
    if (canRefetch) void getChannelTask(task.id).then(setTask, () => {});
  };

  const handleToggle = async () => {
    try {
      saved(await updateChannelTask(task.id, { is_active: !task.is_active }));
    } catch (err) {
      toast.error(getErrorMessage(err, t("tasker.form.error")));
    }
  };

  const handleReset = async () => {
    setConfirming(null);
    try {
      saved(await resetTaskCompletions(task.id));
      setClaimsToken((token) => token + 1);
      toast.success(t("tasker.reset.done"));
    } catch (err) {
      toast.error(getErrorMessage(err, t("tasker.reset.error")));
    }
  };

  const handleDelete = async () => {
    setConfirming(null);
    try {
      await deleteChannelTask(task.id);
      onChanged();
      close();
    } catch (err) {
      toast.error(getErrorMessage(err, t("tasker.delete.error")));
    }
  };

  const tabs: DialogTabItem<DetailsTab>[] = [
    { key: "overview", label: t("tasker.details.tabs.overview"), icon: Info },
    ...(canViewClaims ? [{ key: "history" as const, label: t("tasker.details.tabs.history"), icon: History }] : []),
  ];
  const menuItems: ActionMenuItem[] = [
    ...(canUpdate
      ? [
          { label: t("common.edit"), icon: Pencil, onClick: () => setIsEditing(true) },
          {
            label: t(task.is_active ? "tasker.disable" : "tasker.enable"),
            icon: task.is_active ? Pause : Play,
            onClick: () => void handleToggle(),
          },
        ]
      : []),
    ...(canReset
      ? [
          {
            label: t("tasker.reset.button"),
            icon: RotateCcw,
            onClick: () => setConfirming("reset"),
            variant: "danger" as const,
            separatorBefore: true,
            disabled: task.completed_count === 0,
            hint: task.completed_count === 0 ? t("tasker.reset.nothing") : undefined,
          },
        ]
      : []),
    ...(canDelete
      ? [
          {
            label: t("common.delete"),
            icon: Trash2,
            onClick: () => setConfirming("delete"),
            variant: "danger" as const,
            separatorBefore: !canReset,
          },
        ]
      : []),
  ];

  return (
    <>
      <DialogHeader
        icon={ListChecks}
        title={task.title}
        id={task.id}
        actions={<Badge tone={TASK_STATE_TONE[state]}>{t(`tasker.state.${state}`)}</Badge>}
      />
      {isEditing ? (
        <ChannelTaskEditor
          task={task}
          onSaved={(updated) => {
            saved(updated);
            setIsEditing(false);
          }}
          onCancel={() => setIsEditing(false)}
        />
      ) : (
        <>
          {tabs.length > 1 && (
            <div className="px-3 pt-3">
              <DialogTabs items={tabs} activeKey={tab} onSelect={setTab} />
            </div>
          )}
          <div className={GLASS_DIALOG_BODY_CLASS}>
            <AnimatedHeight>
              {tab === "overview" ? (
                <TaskOverview task={task} />
              ) : (
                <DialogCard>
                  <TaskClaimsList
                    taskId={task.id}
                    emptyText={t("tasker.claims.historyEmpty")}
                    refreshToken={claimsToken}
                    onChanged={handleClaimsChanged}
                  />
                </DialogCard>
              )}
            </AnimatedHeight>
          </div>
          {menuItems.length > 0 && (
            <div className={`${GLASS_DIALOG_FOOTER_CLASS} shrink-0 items-center justify-end`}>
              <ActionMenu trigger={{ label: t("users.details.actions"), icon: Settings2 }} items={menuItems} />
            </div>
          )}
        </>
      )}
      {confirming === "reset" && (
        <ConfirmDialog
          title={t("tasker.reset.confirmTitle")}
          message={t("tasker.reset.confirmText", { title: task.title, count: task.completed_count })}
          confirmLabel={t("common.reset")}
          cancelLabel={t("common.cancel")}
          danger
          onConfirm={() => void handleReset()}
          onCancel={() => setConfirming(null)}
        />
      )}
      {confirming === "delete" && (
        <ConfirmDialog
          title={t("tasker.delete.confirmTitle")}
          message={t("tasker.delete.confirmText", { title: task.title })}
          confirmLabel={t("common.delete")}
          cancelLabel={t("common.cancel")}
          danger
          onConfirm={() => void handleDelete()}
          onCancel={() => setConfirming(null)}
        />
      )}
    </>
  );
}

function ChannelTaskEditor({
  task,
  onSaved,
  onCancel,
}: {
  task: ChannelTask;
  onSaved: (task: ChannelTask) => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const form = useChannelTaskForm(task, onSaved);
  return (
    <>
      <div className={GLASS_DIALOG_BODY_CLASS}>
        <ChannelTaskForm id={FORM_ID} form={form} />
      </div>
      <div className={`${GLASS_DIALOG_FOOTER_CLASS} shrink-0 items-center justify-end`}>
        <Button variant="glass" onClick={onCancel}>
          {t("common.cancel")}
        </Button>
        <Button variant="glassAccent" type="submit" form={FORM_ID} isLoading={form.isSubmitting}>
          {t("common.save")}
        </Button>
      </div>
    </>
  );
}

function TaskOverview({ task }: { task: ChannelTask }) {
  const { t, i18n } = useTranslation();
  const canViewPlans = usePermissions().includes("PLANS_VIEW");
  const [plansState] = useAsyncResource((signal) => (canViewPlans ? listPlans(signal) : Promise.resolve([])));
  const plans = plansState.kind === "ready" ? plansState.data : [];
  const planName = (id: number) => plans.find((plan) => plan.id === id)?.name ?? `#${id}`;
  const count = (value: number) => value.toLocaleString(i18n.language);
  const noLimit = t("tasker.noLimit");

  return (
    <div className="flex flex-col gap-3">
      <DialogCard title={t("tasker.form.channelSection")} icon={Send}>
        <InfoRow icon={Link2} label={t("tasker.form.channelUrlLabel")} copyValue={task.channel_url} mono>
          <span className="truncate">{task.channel_url}</span>
        </InfoRow>
        <InfoRow icon={Hash} label={t("tasker.form.channelIdLabel")} copyValue={String(task.channel_id)} mono>
          <span className="truncate">{task.channel_id}</span>
        </InfoRow>
      </DialogCard>

      <DialogCard title={t("tasker.form.rewardSection")} icon={Gift}>
        {task.days > 0 && (
          <InfoRow icon={CalendarPlus} label={t("tasker.form.daysLabel")}>
            {t("tasker.reward.days", { count: task.days })}
          </InfoRow>
        )}
        {task.discount > 0 && (
          <InfoRow icon={Percent} label={t("tasker.form.discountLabel")}>
            {task.discount}%
          </InfoRow>
        )}
        {task.reset_traffic && (
          <InfoRow icon={RotateCcw} label={t("tasker.form.resetTrafficLabel")}>
            {t("common.yes")}
          </InfoRow>
        )}
        {task.days > 0 && (
          <InfoRow icon={Package} label={t("tasker.form.planLabel")}>
            <span className="truncate">{task.plan_id === null ? t("tasker.form.planNone") : planName(task.plan_id)}</span>
          </InfoRow>
        )}
        {task.trial_plan_id !== null && (
          <InfoRow icon={Repeat} label={t("tasker.form.trialPlanLabel")}>
            <span className="truncate">
              {planName(task.trial_plan_id)} · {t("tasker.reward.days", { count: task.trial_days ?? task.days })}
            </span>
          </InfoRow>
        )}
      </DialogCard>

      <DialogCard title={t("tasker.details.progress")} icon={Users}>
        <InfoRow icon={CircleCheckBig} label={t("tasker.columns.completed")}>
          {count(task.completed_count)}
        </InfoRow>
        <InfoRow icon={Users} label={t("tasker.form.maxClaimsLabel")}>
          {task.max_claims === null ? noLimit : count(task.max_claims)}
        </InfoRow>
        {task.places_left !== null && (
          <InfoRow icon={ListChecks} label={t("tasker.columns.placesLeft")}>
            {count(task.places_left)}
          </InfoRow>
        )}
        {task.created_at && (
          <InfoRow icon={CalendarDays} label={t("tasker.details.createdAt")} mono>
            {formatDate(task.created_at, i18n.language)}
          </InfoRow>
        )}
      </DialogCard>
    </div>
  );
}
