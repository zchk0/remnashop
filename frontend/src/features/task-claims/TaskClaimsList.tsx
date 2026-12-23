import { CircleCheckBig, RotateCw } from "lucide-react";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import {
  closeTaskClaim,
  listTaskClaims,
  retryTaskClaim,
  type TaskClaim,
  type TaskClaimOutcome,
  type TaskClaimStatus,
} from "@entities/tasker/api";
import {
  describeClaimError,
  describeTaskReward,
  TASK_CLAIM_STATE_TONE,
  taskClaimState,
} from "@entities/tasker/display";
import { usePermissions } from "@entities/user/use-current-user";
import { useCanOpenUsers } from "@features/open-user/openable-user";
import { getErrorMessage } from "@shared/api/http";
import { useOpenEntity } from "@shared/lib/entity-dialogs";
import { initials } from "@shared/lib/initials";
import { formatDateTime } from "@shared/lib/relative-time";
import { toast } from "@shared/lib/toast";
import { usePaginatedList } from "@shared/lib/use-paginated-list";
import { Badge } from "@shared/ui/Badge";
import { Button } from "@shared/ui/Button";
import { ConfirmDialog } from "@shared/ui/ConfirmDialog";
import { EmptyState, ErrorState } from "@shared/ui/glass/EmptyState";
import { Row } from "@shared/ui/glass/Row";
import { SectionRows } from "@shared/ui/glass/Section";
import { LoadMoreButton } from "@shared/ui/LoadMoreButton";
import { Spinner } from "@shared/ui/Spinner";

interface TaskClaimsListProps {
  /** one task's history; every task otherwise, each row naming its own */
  taskId?: number;
  status?: TaskClaimStatus;
  emptyText: string;
  /** a new value refetches */
  refreshToken?: number;
  /** a reward was retried or closed */
  onChanged: () => void;
}

export function TaskClaimsList({ taskId, status, emptyText, refreshToken = 0, onChanged }: TaskClaimsListProps) {
  const { t, i18n } = useTranslation();
  const { openUser } = useOpenEntity();
  const canOpenUsers = useCanOpenUsers();
  const permissions = usePermissions();
  const canRetry = permissions.includes("TASKER_CLAIMS_RETRY");
  const canClose = permissions.includes("TASKER_CLAIMS_CLOSE");
  const [retryingId, setRetryingId] = useState<number | null>(null);
  const [closingId, setClosingId] = useState<number | null>(null);
  const [confirmingClose, setConfirmingClose] = useState<TaskClaim | null>(null);

  const filters = useMemo(() => ({ taskId, status, refreshToken }), [taskId, status, refreshToken]);
  const { state, isLoadingMore, hasMore, loadMore, reload } = usePaginatedList(
    (current, page, signal) => listTaskClaims(current, page, signal),
    filters,
  );

  const changed = () => {
    reload();
    onChanged();
  };

  const showOutcome = (outcome: TaskClaimOutcome) => {
    if (outcome === "done") toast.success(t("tasker.claims.outcome.done"));
    else if (outcome === "delayed") toast.info(t("tasker.claims.outcome.delayed"));
    else if (outcome === "unavailable") toast.warning(t("tasker.claims.outcome.unavailable"));
    else toast.warning(t("tasker.claims.outcome.review"));
  };

  const handleRetry = async (claim: TaskClaim) => {
    setRetryingId(claim.id);
    try {
      showOutcome(await retryTaskClaim(claim.id));
    } catch (err) {
      toast.error(getErrorMessage(err, t("tasker.claims.retryError")));
    } finally {
      setRetryingId(null);
      changed();
    }
  };

  const handleClose = async (claim: TaskClaim) => {
    setConfirmingClose(null);
    setClosingId(claim.id);
    try {
      await closeTaskClaim(claim.id);
      toast.success(t("tasker.claims.closed"));
    } catch (err) {
      toast.error(getErrorMessage(err, t("tasker.claims.closeError")));
    } finally {
      setClosingId(null);
      changed();
    }
  };

  if (state.kind === "loading") return <Spinner size="card" />;
  if (state.kind === "error") return <ErrorState text={t("common.loadError")} />;
  if (state.items.length === 0) return <EmptyState text={emptyText} icon={CircleCheckBig} />;

  return (
    <>
      <SectionRows flush>
        {state.items.map((claim) => {
          const claimState = taskClaimState(claim);
          const isPending = claimState !== "completed";
          const isBusy = retryingId !== null || closingId !== null || claimState === "running";
          return (
            <Row
              key={claim.id}
              glyph={<span className="text-xs font-bold">{initials(claim.user_name)}</span>}
              label={
                <>
                  <span className="min-w-0 break-words">{claim.user_name || t("users.unnamed")}</span>
                  <span className="shrink-0 font-mono text-xs font-normal text-muted-foreground">#{claim.user_id}</span>
                </>
              }
              description={
                <>
                  <p>
                    {taskId === undefined && `${claim.task_title} · `}
                    {describeTaskReward(claim, t)}
                  </p>
                  <p className="tabular-nums">
                    {t("tasker.claims.startedAt", { date: formatDateTime(claim.created_at, i18n.language) })}
                    {claim.completed_at &&
                      ` · ${t("tasker.claims.completedAt", { date: formatDateTime(claim.completed_at, i18n.language) })}`}
                    {claimState === "waiting" &&
                      claim.next_attempt_at &&
                      ` · ${t("tasker.claims.nextAttemptAt", { date: formatDateTime(claim.next_attempt_at, i18n.language) })}`}
                  </p>
                  {isPending && claim.last_error && (
                    <p className="break-words text-error">{describeClaimError(claim.last_error, t)}</p>
                  )}
                </>
              }
              onClick={canOpenUsers ? () => openUser(claim.user_id) : undefined}
            >
              <Badge tone={TASK_CLAIM_STATE_TONE[claimState]}>{t(`tasker.claims.state.${claimState}`)}</Badge>
              {isPending && canRetry && (
                <Button
                  variant="glass"
                  size="sm"
                  icon={RotateCw}
                  disabled={isBusy}
                  isLoading={retryingId === claim.id}
                  onClick={() => void handleRetry(claim)}
                >
                  {t("tasker.claims.retry")}
                </Button>
              )}
              {isPending && canClose && (
                <Button
                  variant="glassDanger"
                  size="sm"
                  disabled={isBusy}
                  isLoading={closingId === claim.id}
                  onClick={() => setConfirmingClose(claim)}
                >
                  {t("tasker.claims.close")}
                </Button>
              )}
            </Row>
          );
        })}
      </SectionRows>
      {hasMore && (
        <div className="px-3 pb-1 pt-3">
          <LoadMoreButton
            onClick={() => void loadMore()}
            isLoading={isLoadingMore}
            shown={state.items.length}
            total={state.total}
          />
        </div>
      )}
      {confirmingClose && (
        <ConfirmDialog
          title={t("tasker.claims.closeConfirmTitle")}
          message={t("tasker.claims.closeConfirmText", {
            name: confirmingClose.user_name || t("users.unnamed"),
            reward: describeTaskReward(confirmingClose, t),
          })}
          confirmLabel={t("tasker.claims.close")}
          cancelLabel={t("common.cancel")}
          danger
          onConfirm={() => void handleClose(confirmingClose)}
          onCancel={() => setConfirmingClose(null)}
        />
      )}
    </>
  );
}
