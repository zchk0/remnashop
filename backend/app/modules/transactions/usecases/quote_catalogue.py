from decimal import Decimal
from typing import Optional

from app.core.db.uow import UnitOfWork
from app.core.enums import PurchaseType
from app.core.exceptions import AppError
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.plans import PlanDto
from app.modules.pricing import PricingRepository
from app.modules.settings import SettingsRepository
from app.modules.subscriptions import SubscriptionDto, SubscriptionRepository, get_owned_target
from app.modules.transactions.checkout_pricing import CheckoutPricer
from app.modules.transactions.dto import (
    CataloguePlanDto,
    CatalogueQuotesDto,
    ListPaymentMethodsDto,
    MethodQuoteDto,
    PaymentMethodDto,
    PlanQuotesDto,
    QuoteCheckoutDto,
)
from app.modules.transactions.pricing import quote_price
from app.modules.transactions.usecases.list_payment_methods import ListPaymentMethodsUseCase
from app.modules.transactions.usecases.quote_checkout import QuoteCheckoutUseCase
from app.modules.users import UserDto


class QuoteCatalogueUseCase(UseCase[list[CataloguePlanDto], CatalogueQuotesDto, UserDto]):
    """Checkout's own prices in Telegram for many plans at once. A plan checkout would
    refuse carries the refusal and doesn't hide the others."""

    required_permission = Permission.PUBLIC

    def __init__(
        self,
        pricer: CheckoutPricer,
        list_payment_methods_use_case: ListPaymentMethodsUseCase,
        quote_checkout_use_case: QuoteCheckoutUseCase,
        settings_repository: SettingsRepository,
        subscription_repository: SubscriptionRepository,
        pricing_repository: PricingRepository,
        uow: UnitOfWork,
    ) -> None:
        self._pricer = pricer
        self._list_payment_methods_use_case = list_payment_methods_use_case
        self._quote_checkout_use_case = quote_checkout_use_case
        self._settings_repository = settings_repository
        self._subscription_repository = subscription_repository
        self._pricing_repository = pricing_repository
        self._uow = uow

    async def _execute(self, actor: UserDto, data: list[CataloguePlanDto]) -> CatalogueQuotesDto:
        async with self._uow:
            username = (await self._settings_repository.get_bot_settings()).username
            payments = (await self._settings_repository.get_access_settings()).payments_enabled
            shop = await self._settings_repository.get_shop_settings()
        methods: list[PaymentMethodDto] = []
        if username and payments:
            methods = await self._list_payment_methods_use_case(
                actor, ListPaymentMethodsDto(in_telegram=True, split_methods=True)
            )
        if not methods:
            return CatalogueQuotesDto(
                bot_username=username,
                plans={item.plan_id: PlanQuotesDto() for item in data},
                depends_on_usage=False,
            )

        quotes: dict[int, PlanQuotesDto] = {}
        fixed: list[tuple[CataloguePlanDto, PlanDto]] = []
        credited: list[CataloguePlanDto] = []
        known_squads = await self._pricer.known_squads()
        async with self._uow:
            loaded, user = await self._pricer.load_purchasable_plans(
                actor.id, data, known_squads=known_squads
            )
            targets: dict[int, SubscriptionDto] = {}
            for item in data:
                plan = loaded[item.plan_id]
                if isinstance(plan, AppError):
                    quotes[item.plan_id] = PlanQuotesDto(refusal=plan)
                elif item.purchase is not PurchaseType.CHANGE:
                    fixed.append((item, plan))
                elif refused := await self._refused_change(actor, item, targets):
                    quotes[item.plan_id] = refused
                elif shop.plan_change_credit_enabled:
                    credited.append(item)
                else:
                    fixed.append((item, plan))
        if fixed:
            quotes |= await self._quote_fixed(user, fixed, methods)
        for item in credited:
            quotes[item.plan_id] = await self._quote_credited(actor, item, methods)
        return CatalogueQuotesDto(
            bot_username=username,
            plans=quotes,
            depends_on_usage=shop.plan_change_credit_enabled
            and any(item.purchase is PurchaseType.CHANGE for item in data),
        )

    async def _refused_change(
        self, actor: UserDto, item: CataloguePlanDto, targets: dict[int, SubscriptionDto]
    ) -> Optional[PlanQuotesDto]:
        if item.target_id is None:
            return None
        try:
            # one subscription stands behind every change of a catalogue
            target = targets.get(item.target_id) or await get_owned_target(
                self._subscription_repository, item.target_id, actor.id
            )
        except AppError as error:
            return PlanQuotesDto(refusal=error)
        targets[item.target_id] = target
        # the apps also list the current unlimited plan: it can't be changed to itself
        return (
            PlanQuotesDto(is_current=True) if target.plan_snapshot.plan_id == item.plan_id else None
        )

    async def _quote_fixed(
        self,
        user: UserDto,
        plans: list[tuple[CataloguePlanDto, PlanDto]],
        methods: list[PaymentMethodDto],
    ) -> dict[int, PlanQuotesDto]:
        user = await self._pricer.drop_dead_promocode_discounts(user)
        fees: list[tuple[PaymentMethodDto, Decimal, Optional[Decimal]]] = []
        async with self._uow:
            rates = await self._pricing_repository.get_rate_table()
            for method in methods:
                fees.append(
                    (
                        method,
                        await self._pricer.method_markup(method.gateway_type, method.method),
                        await self._pricer.gateway_min_amount(method.gateway_type, method.currency),
                    )
                )
            uses = {
                plan.id: await self._pricer.plan_discount_uses(plan, user.id) for _, plan in plans
            }
        quotes: dict[int, PlanQuotesDto] = {}
        for item, plan in plans:
            try:
                quotes[plan.id] = PlanQuotesDto(
                    durations={
                        days: [
                            MethodQuoteDto(
                                method=method,
                                price=quote_price(
                                    plan,
                                    days,
                                    method.currency,
                                    user,
                                    rates,
                                    method_markup_percent=markup,
                                    gateway_min_amount=minimum,
                                    plan_discount_uses=uses[plan.id],
                                ),
                            )
                            for method, markup, minimum in fees
                        ]
                        for days in item.days
                    }
                )
            except AppError as error:
                quotes[plan.id] = PlanQuotesDto(refusal=error)
        return quotes

    async def _quote_credited(
        self, actor: UserDto, item: CataloguePlanDto, methods: list[PaymentMethodDto]
    ) -> PlanQuotesDto:
        # the credit may depend on live usage: checkout's own calculation, method by method
        durations: dict[int, list[MethodQuoteDto]] = {}
        try:
            for days in dict.fromkeys(item.days):
                durations[days] = [
                    MethodQuoteDto(
                        method=method,
                        price=await self._quote_checkout_use_case(
                            actor,
                            QuoteCheckoutDto(
                                plan_id=item.plan_id,
                                duration_days=days,
                                currency=method.currency,
                                plan_code=item.code,
                                gateway_type=method.gateway_type,
                                payment_method=method.method,
                                change_subscription_id=item.target_id,
                            ),
                        ),
                    )
                    for method in methods
                ]
        except AppError as error:
            return PlanQuotesDto(refusal=error)
        return PlanQuotesDto(durations=durations)
