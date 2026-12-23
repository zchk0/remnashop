import { CalendarCheck, CalendarRange, ChevronRight, Hourglass, ListChecks, Plus, Send } from "lucide-react";
import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";

import {
  getTaskerSettings,
  getTaskerSummary,
  listChannelTasks,
  updateChannelTask,
  type ChannelTask,
} from "@entities/tasker/api";
import { channelTaskState, describeTaskReward, TASK_STATE_TONE } from "@entities/tasker/display";
import { usePermissions } from "@entities/user/use-current-user";
import { ChannelTaskDetailsDialog } from "@features/channel-task-details/ChannelTaskDetailsDialog";
import { ChannelTaskCreateDialog } from "@features/channel-task-edit/ChannelTaskCreateDialog";
import { TaskClaimsList } from "@features/task-claims/TaskClaimsList";
import { TaskerSettingsForm } from "@features/tasker-settings/TaskerSettingsForm";
import { getErrorMessage } from "@shared/api/http";
import { LoadGate, LoadGateHold } from "@shared/lib/load-gate";
import { toast } from "@shared/lib/toast";
import { useAsyncResource } from "@shared/lib/use-async-resource";
import { Button } from "@shared/ui/Button";
import { CellText } from "@shared/ui/CellText";
import { GLASS_LIST_HEAD_CLASS, LIST_BODY_CLASS, LIST_SCROLL_X_CLASS, PAGE_CLASS, PAGE_SCROLL_CLASS } from "@shared/ui/classes";
import { EmptyState, ErrorState } from "@shared/ui/glass/EmptyState";
import { IconCircle } from "@shared/ui/glass/IconCircle";
import { Section } from "@shared/ui/glass/Section";
import { Switch } from "@shared/ui/glass/Switch";
import { KpiTile } from "@shared/ui/KpiTile";
import { ListRow } from "@shared/ui/ListRow";
import { Spinner } from "@shared/ui/Spinner";

// the 48px column is the switch's, laid over the row: a button can't hold another one
const ROW_GRID_CLASSNAME =
  "grid grid-cols-[32px_minmax(0,1fr)_minmax(0,1.3fr)_88px_72px_80px_48px_16px] items-center gap-3";

export function TaskerPage() {
  const { t, i18n } = useTranslation();
  const permissions = usePermissions();
  const canCreate = permissions.includes("TASKER_TASKS_CREATE");
  const canUpdate = permissions.includes("TASKER_TASKS_UPDATE");
  const canViewClaims = permissions.includes("TASKER_CLAIMS_VIEW");
  const canViewSummary = permissions.includes("TASKER_SUMMARY_VIEW");
  const canViewSettings = permissions.includes("TASKER_SETTINGS_VIEW");

  const [tasksState, reloadTasks, setTasks] = useAsyncResource(listChannelTasks);
  const [summaryState, reloadSummary] = useAsyncResource((signal) =>
    canViewSummary ? getTaskerSummary(signal) : Promise.resolve(null),
  );
  const [settingsState, , setSettings] = useAsyncResource((signal) =>
    canViewSettings ? getTaskerSettings(signal) : Promise.resolve(null),
  );
  const [claimsToken, setClaimsToken] = useState(0);
  const [isCreateOpen, setIsCreateOpen] = useState(false);
  const [detailsTask, setDetailsTask] = useState<ChannelTask | null>(null);
  const [togglingId, setTogglingId] = useState<number | null>(null);

  const tasks = tasksState.kind === "ready" ? tasksState.data : [];
  const summary = summaryState.kind === "ready" ? summaryState.data : null;
  const settings = settingsState.kind === "ready" ? settingsState.data : null;
  const none = t("common.none");
  const count = (value: number) => value.toLocaleString(i18n.language);

  const reloadCounts = useCallback(() => {
    reloadTasks();
    reloadSummary();
  }, [reloadTasks, reloadSummary]);
  const reloadAll = () => {
    reloadCounts();
    setClaimsToken((token) => token + 1);
  };

  const handleToggle = async (task: ChannelTask) => {
    setTogglingId(task.id);
    try {
      const updated = await updateChannelTask(task.id, { is_active: !task.is_active });
      setTasks((prev) => prev.map((item) => (item.id === updated.id ? updated : item)));
      reloadSummary();
    } catch (err) {
      toast.error(getErrorMessage(err, t("tasker.form.error")));
    } finally {
      setTogglingId(null);
    }
  };

  return (
    <div data-fills-main data-under-header className={PAGE_CLASS}>
      <div className={`${PAGE_SCROLL_CLASS} flex flex-col gap-5`}>
        <LoadGate>
          <LoadGateHold
            isLoading={[tasksState, summaryState, settingsState].some((state) => state.kind === "loading")}
          />
          <div className="flex flex-col gap-5">
            {canViewSummary && (
              <div className="grid shrink-0 grid-cols-2 gap-5 lg:grid-cols-4">
                <KpiTile
                  panel
                  icon={CalendarCheck}
                  label={t("tasker.summary.today")}
                  value={summary ? count(summary.completed_today) : none}
                  hint={summary ? t("tasker.summary.week", { formatted: count(summary.completed_week) }) : undefined}
                />
                <KpiTile
                  panel
                  icon={CalendarRange}
                  label={t("tasker.summary.month")}
                  value={summary ? count(summary.completed_month) : none}
                  hint={summary ? t("tasker.summary.total", { formatted: count(summary.completed_total) }) : undefined}
                />
                <KpiTile
                  panel
                  icon={ListChecks}
                  label={t("tasker.summary.active")}
                  value={summary ? count(summary.active_tasks) : none}
                  hint={summary ? t("tasker.summary.full", { formatted: count(summary.full_tasks) }) : undefined}
                />
                <KpiTile
                  panel
                  icon={Hourglass}
                  label={t("tasker.summary.pending")}
                  value={summary ? count(summary.pending_claims) : none}
                  hint={summary ? t("tasker.summary.pendingHint") : undefined}
                />
              </div>
            )}

            {canViewClaims && (summary === null || summary.pending_claims > 0) && (
              <Section icon={Hourglass} title={t("tasker.claims.pendingTitle")} description={t("tasker.claims.pendingDescription")}>
                <div className="mt-4">
                  <TaskClaimsList
                    status="pending"
                    emptyText={t("tasker.claims.pendingEmpty")}
                    refreshToken={claimsToken}
                    onChanged={reloadCounts}
                  />
                </div>
              </Section>
            )}

            <Section
              icon={ListChecks}
              title={t("tasker.list.title")}
              description={t(settings && !settings.enabled ? "tasker.list.descriptionOff" : "tasker.list.description")}
              aside={
                canCreate && (
                  <Button variant="glassAccent" icon={Plus} onClick={() => setIsCreateOpen(true)}>
                    {t("tasker.create")}
                  </Button>
                )
              }
            >
              {tasksState.kind === "loading" && <Spinner size="card" />}
              {tasksState.kind === "error" && <ErrorState text={t("common.loadError")} />}
              {tasksState.kind === "ready" && tasks.length === 0 && (
                <EmptyState text={t("tasker.list.empty")} icon={ListChecks} />
              )}
              {tasks.length > 0 && (
                <div className={`mt-4 ${LIST_SCROLL_X_CLASS}`}>
                  <div className="min-w-[800px]">
                    <div className={`${ROW_GRID_CLASSNAME} ${GLASS_LIST_HEAD_CLASS}`}>
                      <span className="col-span-2">{t("tasker.columns.task")}</span>
                      <span>{t("tasker.columns.reward")}</span>
                      <span className="text-right">{t("tasker.columns.completed")}</span>
                      <span className="text-right">{t("tasker.columns.limit")}</span>
                      <span className="text-right">{t("tasker.columns.placesLeft")}</span>
                      <span />
                      <span />
                    </div>
                    <div className={LIST_BODY_CLASS}>
                      {tasks.map((task) => (
                        <div key={task.id} className="relative rounded-full">
                          <ListRow onClick={() => setDetailsTask(task)} className={ROW_GRID_CLASSNAME}>
                            <IconCircle icon={Send} tone={TASK_STATE_TONE[channelTaskState(task)]} />
                            <CellText title={task.title} sub={task.channel_url} />
                            <span className="truncate text-sm text-foreground">{describeTaskReward(task, t)}</span>
                            <span className="text-right text-sm font-semibold tabular-nums text-foreground">
                              {count(task.completed_count)}
                            </span>
                            <span className="text-right text-sm tabular-nums text-foreground">
                              {task.max_claims === null ? "∞" : count(task.max_claims)}
                            </span>
                            <span
                              className={`text-right text-sm tabular-nums ${task.is_full ? "text-warning" : "text-foreground"}`}
                            >
                              {task.places_left === null ? "∞" : count(task.places_left)}
                            </span>
                            <span />
                            <ChevronRight className="size-4 text-muted-foreground" />
                          </ListRow>
                          {/* 14px inset, the 16px chevron, the 12px gap */}
                          <div className="absolute right-[42px] top-1/2 flex -translate-y-1/2">
                            <Switch
                              checked={task.is_active}
                              onChange={() => void handleToggle(task)}
                              disabled={!canUpdate || togglingId !== null}
                            />
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              )}
            </Section>

            {settings && (
              <TaskerSettingsForm settings={settings} onSaved={(saved) => setSettings(saved)} />
            )}
            {settingsState.kind === "error" && (
              <Section icon={ListChecks} title={t("tasker.settings.title")}>
                <ErrorState text={t("common.loadError")} />
              </Section>
            )}
          </div>
        </LoadGate>
      </div>

      {isCreateOpen && <ChannelTaskCreateDialog onClose={() => setIsCreateOpen(false)} onSaved={reloadCounts} />}
      {detailsTask && (
        <ChannelTaskDetailsDialog task={detailsTask} onChanged={reloadAll} onClose={() => setDetailsTask(null)} />
      )}
    </div>
  );
}
