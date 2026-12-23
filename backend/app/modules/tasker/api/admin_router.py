from typing import Final, Optional

from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Depends, Query, status

from app.api.dependencies.admin import require_admin
from app.api.errors import error_responses
from app.core.actor import Actor
from app.core.constants import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from app.modules.tasker.api.schemas import (
    ChannelTaskListResponse,
    ChannelTaskResponse,
    CreateChannelTaskRequest,
    LookupTaskChannelRequest,
    TaskChannelResponse,
    TaskClaimOutcomeResponse,
    TaskClaimPageResponse,
    TaskClaimResponse,
    TaskerSettingsResponse,
    TaskerSummaryResponse,
    UpdateChannelTaskRequest,
    UpdateTaskerSettingsRequest,
)
from app.modules.tasker.dto import (
    CreateChannelTaskDto,
    ListTaskClaimsDto,
    LookupTaskChannelDto,
    TaskClaimStatus,
    UpdateChannelTaskDto,
    UpdateTaskerSettingsDto,
)
from app.modules.tasker.usecases import (
    CloseTaskClaimUseCase,
    CreateChannelTaskUseCase,
    DeleteChannelTaskUseCase,
    GetChannelTaskUseCase,
    GetTaskerSettingsUseCase,
    GetTaskerSummaryUseCase,
    ListChannelTasksUseCase,
    ListTaskClaimsUseCase,
    LookupTaskChannelUseCase,
    ResetTaskCompletionsUseCase,
    RetryTaskClaimUseCase,
    UpdateChannelTaskUseCase,
    UpdateTaskerSettingsUseCase,
)

# what an admin can lift by sending null
_CLEARABLE_TASK_FIELDS: Final[frozenset[str]] = frozenset(
    {"max_claims", "plan_id", "trial_plan_id", "trial_days"}
)
_CLEARABLE_SETTINGS: Final[frozenset[str]] = frozenset({"button_color"})

router = APIRouter(prefix="/tasker", tags=["tasker"])


@router.get("/tasks", response_model=ChannelTaskListResponse)
@inject
async def list_channel_tasks(
    use_case: FromDishka[ListChannelTasksUseCase], actor: Actor = Depends(require_admin)
) -> ChannelTaskListResponse:
    tasks = await use_case(actor)
    return ChannelTaskListResponse(
        items=[ChannelTaskResponse.model_validate(task, from_attributes=True) for task in tasks],
        total=len(tasks),
    )


@router.post(
    "/tasks",
    response_model=ChannelTaskResponse,
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(400),
)
@inject
async def create_channel_task(
    payload: CreateChannelTaskRequest,
    use_case: FromDishka[CreateChannelTaskUseCase],
    actor: Actor = Depends(require_admin),
) -> ChannelTaskResponse:
    task = await use_case(
        actor,
        CreateChannelTaskDto(
            title=payload.title,
            channel_id=payload.channel_id,
            channel_url=payload.channel_url,
            days=payload.days,
            reset_traffic=payload.reset_traffic,
            discount=payload.discount,
            max_claims=payload.max_claims,
            is_active=payload.is_active,
            plan_id=payload.plan_id,
            trial_plan_id=payload.trial_plan_id,
            trial_days=payload.trial_days,
        ),
    )
    return ChannelTaskResponse.model_validate(task, from_attributes=True)


@router.get(
    "/tasks/{task_id:int}", response_model=ChannelTaskResponse, responses=error_responses(404)
)
@inject
async def get_channel_task(
    task_id: int,
    use_case: FromDishka[GetChannelTaskUseCase],
    actor: Actor = Depends(require_admin),
) -> ChannelTaskResponse:
    return ChannelTaskResponse.model_validate(await use_case(actor, task_id), from_attributes=True)


@router.patch(
    "/tasks/{task_id:int}",
    response_model=ChannelTaskResponse,
    responses=error_responses(400, 404, 409),
)
@inject
async def update_channel_task(
    task_id: int,
    payload: UpdateChannelTaskRequest,
    use_case: FromDishka[UpdateChannelTaskUseCase],
    actor: Actor = Depends(require_admin),
) -> ChannelTaskResponse:
    task = await use_case(
        actor,
        UpdateChannelTaskDto(
            task_id=task_id,
            title=payload.title,
            channel_id=payload.channel_id,
            channel_url=payload.channel_url,
            days=payload.days,
            reset_traffic=payload.reset_traffic,
            discount=payload.discount,
            max_claims=payload.max_claims,
            is_active=payload.is_active,
            plan_id=payload.plan_id,
            trial_plan_id=payload.trial_plan_id,
            trial_days=payload.trial_days,
            cleared=frozenset(
                name
                for name in _CLEARABLE_TASK_FIELDS & payload.model_fields_set
                if getattr(payload, name) is None
            ),
        ),
    )
    return ChannelTaskResponse.model_validate(task, from_attributes=True)


@router.delete(
    "/tasks/{task_id:int}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(404),
)
@inject
async def delete_channel_task(
    task_id: int,
    use_case: FromDishka[DeleteChannelTaskUseCase],
    actor: Actor = Depends(require_admin),
) -> None:
    await use_case(actor, task_id)


@router.post(
    "/tasks/{task_id:int}/actions/reset-completions",
    response_model=ChannelTaskResponse,
    responses=error_responses(404),
)
@inject
async def reset_channel_task_completions(
    task_id: int,
    use_case: FromDishka[ResetTaskCompletionsUseCase],
    actor: Actor = Depends(require_admin),
) -> ChannelTaskResponse:
    return ChannelTaskResponse.model_validate(await use_case(actor, task_id), from_attributes=True)


@router.post(
    "/actions/lookup-channel", response_model=TaskChannelResponse, responses=error_responses(400)
)
@inject
async def lookup_task_channel(
    payload: LookupTaskChannelRequest,
    use_case: FromDishka[LookupTaskChannelUseCase],
    actor: Actor = Depends(require_admin),
) -> TaskChannelResponse:
    channel = await use_case(actor, LookupTaskChannelDto(reference=payload.reference))
    return TaskChannelResponse.model_validate(channel, from_attributes=True)


@router.get("/claims", response_model=TaskClaimPageResponse)
@inject
async def list_task_claims(
    use_case: FromDishka[ListTaskClaimsUseCase],
    actor: Actor = Depends(require_admin),
    task_id: Optional[int] = Query(None),
    claim_status: Optional[TaskClaimStatus] = Query(None, alias="status"),
    page: int = Query(1, ge=1),
    page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
) -> TaskClaimPageResponse:
    claims, total = await use_case(
        actor,
        ListTaskClaimsDto(task_id=task_id, status=claim_status, page=page, page_size=page_size),
    )
    return TaskClaimPageResponse(
        items=[TaskClaimResponse.model_validate(claim, from_attributes=True) for claim in claims],
        total=total,
    )


@router.post(
    "/claims/{claim_id:int}/actions/retry",
    response_model=TaskClaimOutcomeResponse,
    responses=error_responses(404, 409),
)
@inject
async def retry_task_claim(
    claim_id: int,
    use_case: FromDishka[RetryTaskClaimUseCase],
    actor: Actor = Depends(require_admin),
) -> TaskClaimOutcomeResponse:
    return TaskClaimOutcomeResponse(outcome=await use_case(actor, claim_id))


@router.post(
    "/claims/{claim_id:int}/actions/close",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(404, 409),
)
@inject
async def close_task_claim(
    claim_id: int,
    use_case: FromDishka[CloseTaskClaimUseCase],
    actor: Actor = Depends(require_admin),
) -> None:
    await use_case(actor, claim_id)


@router.get("/summary", response_model=TaskerSummaryResponse)
@inject
async def get_tasker_summary(
    use_case: FromDishka[GetTaskerSummaryUseCase], actor: Actor = Depends(require_admin)
) -> TaskerSummaryResponse:
    return TaskerSummaryResponse.model_validate(await use_case(actor), from_attributes=True)


@router.get("/settings", response_model=TaskerSettingsResponse)
@inject
async def get_tasker_settings(
    use_case: FromDishka[GetTaskerSettingsUseCase], actor: Actor = Depends(require_admin)
) -> TaskerSettingsResponse:
    return TaskerSettingsResponse.model_validate(await use_case(actor), from_attributes=True)


@router.patch("/settings", response_model=TaskerSettingsResponse, responses=error_responses(404))
@inject
async def update_tasker_settings(
    payload: UpdateTaskerSettingsRequest,
    use_case: FromDishka[UpdateTaskerSettingsUseCase],
    actor: Actor = Depends(require_admin),
) -> TaskerSettingsResponse:
    settings = await use_case(
        actor,
        UpdateTaskerSettingsDto(
            enabled=payload.enabled,
            audience=payload.audience,
            allowed_telegram_ids=payload.allowed_telegram_ids,
            button_text=payload.button_text,
            button_color=payload.button_color,
            subscriber_price=payload.subscriber_price,
            cleared=frozenset(
                name
                for name in _CLEARABLE_SETTINGS & payload.model_fields_set
                if getattr(payload, name) is None
            ),
        ),
    )
    return TaskerSettingsResponse.model_validate(settings, from_attributes=True)
