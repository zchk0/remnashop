event-error =
    .general =
    #ErrorEvent

    <b>🔅 Событие: Произошла ошибка!</b>

    { frg-build-info }

    { $telegram_id ->
    [0] { space }
    *[HAS]
    { hdr-user }
    { frg-user-info }
    }

    { hdr-error }
    <blockquote>
    { $error }
    </blockquote>

    .payment-timeout =
    #ErrorEvent

    <b>⏱ Событие: Таймаут платёжной системы!</b>

    { frg-build-info }

    { $telegram_id ->
    [0] { space }
    *[HAS]
    { hdr-user }
    { frg-user-info }
    }

    { hdr-error }
    <blockquote>
    • <b>Платёжная система</b>: { gateway-type }
    • <b>Причина</b>: { $timeout_phase ->
        [connect] Истекло время ожидания подключения к API.
        [read] Истекло время ожидания ответа API.
        [write] Истекло время передачи запроса в API.
        [pool] Истекло время ожидания свободного соединения с API.
        *[OTHER] Истекло время выполнения запроса к API.
    }
    • <b>Запрос</b>: <code>{ $request_method } { $request_host }</code>
    { $has_timeout ->
    [1] • <b>Лимит ожидания</b>: { NUMBER($timeout_seconds, useGrouping: 0) } с
    *[0] { empty }
    }
    • <b>Тип ошибки</b>: <code>{ $timeout_type }</code>
    </blockquote>

    .remnawave-version =
    #RemnawaveVersionWarningEvent

    <b>⚠️ Событие: Возможная несовместимость с Remnawave!</b>

    <blockquote>
    Версия панели <b>{ $panel_version }</b> выше протестированной версии <b>{ $max_version }</b>. Некоторые функции бота могут работать некорректно.
    </blockquote>

    { frg-build-info }

    .remnawave =
    #RemnawaveErrorEvent

    <b>🔅 Событие: Ошибка при подключении к Remnawave!</b>

    <blockquote>
    Без активного подключения корректная работа бота невозможна!
    </blockquote>

    { frg-build-info }

    { hdr-error }
    <blockquote>
    { $error }
    </blockquote>

    .webhook =
    #ErrorEvent

    <b>🔅 Событие: Зафиксирована ошибка вебхука!</b>

    { hdr-error }
    <blockquote>
    { $error }
    </blockquote>

    .channel-check =
    #ChannelCheckErrorEvent

    <b>⚠️ Событие: Ошибка проверки подписки на канал/группу!</b>

    { hdr-user }
    { frg-user-info }

    <blockquote>
    • <b>Причина</b>: <code>{ $reason }</code>
    </blockquote>

    Проверьте, что бот является администратором канала/группы с правом просмотра участников.

    .notification =
    #NotificationErrorEvent

    <b>⚠️ Событие: Ошибка доставки системного уведомления!</b>

    <blockquote>
    • <b>Маршрут</b>: { NUMBER($chat_id, useGrouping: 0) }{ $thread_id ->
        [0] { space }
        *[HAS] :{ NUMBER($thread_id, useGrouping: 0) }
    }
    • <b>Причина</b>: <code>{ $reason }</code>
    </blockquote>

    Проверьте маршрут уведомлений и убедитесь, что бот является участником группы с правами на отправку сообщений.


event-bot =
    .startup =
    #BotStartupEvent

    <b>🔅 Событие: Бот запущен!</b>

    { frg-build-info }

    <b>🔓 Доступность</b>:
    <blockquote>
    • <b>Режим</b>: { access-mode }
    • <b>Платежи</b>: { $payments_allowed ->
    [0] запрещены
    *[1] разрешены
    }
    • <b>Регистрация</b>: { $registration_allowed ->
    [0] запрещена
    *[1] разрешена
    }
    </blockquote>

    .inline-mode-disabled =
    #BotInlineModeDisabledEvent

    <b>⚠️ Событие: Inline-режим отключен в BotFather!</b>

    <blockquote>
    Бот не настроен для работы в inline-режиме. Некоторые функции бота могут работать некорректно.

    Включите Inline Mode в BotFather: <b>@BotFather → /mybots → Bot Settings → Inline Mode → Enable</b>
    </blockquote>

    .shutdown =
    #BotShutdownEvent

    <b>🔅 Событие: Бот остановлен!</b>

    { frg-build-info }

    <blockquote>
    • <b>Аптайм</b>: { $uptime }
    </blockquote>

    .update =
    #BotUpdateEvent

    <b>🔅 Событие: Обнаружено обновление Remnashop!</b>

    <b>📑 Версии</b>:
    <blockquote>
    • <b>Текущая</b>: { $local_version }
    • <b>Последняя</b>: { $remote_version }
    </blockquote>


event-user =
    .registered =
    #UserRegisteredEvent

    <b>🔅 Событие: Новый пользователь!</b>

    { hdr-user }
    { frg-user-info }

    { $referrer_user_id ->
    [0] { empty }
    *[HAS]
    <b>🤝 Пригласитель</b>:
    <blockquote>
    { $referrer_telegram_id ->
        [0] • <b>Почта</b>: <code>{ $referrer_email }</code>
        *[HAS] • <b>ID</b>: <code>{ NUMBER($referrer_telegram_id, useGrouping: 0) }</code>
    }
    • <b>Имя</b>: { $referrer_name } { $referrer_username ->
        [0] { empty }
        *[HAS] (<a href="tg://user?id={ $referrer_telegram_id }">@{ $referrer_username }</a>)
    }
    </blockquote>
    }

    { $ad_link_id ->
    [0] { empty }
    *[HAS]
    <b>🎯 Рекламная ссылка</b>:
    <blockquote>
    • <b>Название</b>: { $ad_link_name }
    • <b>Код</b>: <code>{ $ad_link_code }</code>
    </blockquote>
    }

    .first-connected =
    #UserFirstConnectionEvent

    <b>🔅 Событие: Первое подключение пользователя!</b>

    { hdr-user }
    { frg-user-info }

    { hdr-subscription }
    { frg-subscription-details }

    .device-added =
    #UserDeviceAddedEvent

    <b>🔅 Событие: Пользователь добавил новое устройство!</b>

    { hdr-user }
    { frg-user-info }

    { hdr-hwid }
    { frg-user-hwid }

    .device-deleted =
    #UserDeviceDeletedEvent

    <b>🔅 Событие: Пользователь удалил устройство!</b>

    { hdr-user }
    { frg-user-info }

    { hdr-hwid }
    { frg-user-hwid }


event-blacklist =
    .registration-attempt =
    #BlacklistRegistrationAttemptEvent

    <b>🔅 Событие: Попытка регистрации из черного списка!</b>

    { hdr-user }
    { frg-user-info }


event-subscription =
    .trial =
    #SubscriptionTrialEvent

    <b>🔅 Событие: Получение пробной подписки!</b>

    { hdr-user }
    { frg-user-info }

    { hdr-plan }
    { frg-plan-snapshot }

    .new =
    #SubscriptionNewEvent

    <b>🔅 Событие: Покупка подписки!</b>

    { hdr-payment }
    { frg-payment-info }

    { hdr-user }
    { frg-user-info }

    { hdr-plan }
    { frg-plan-snapshot }

    .renew =
    #SubscriptionRenewEvent

    <b>🔅 Событие: Продление подписки!</b>

    { hdr-payment }
    { frg-payment-info }

    { hdr-user }
    { frg-user-info }

    { hdr-plan }
    { frg-plan-snapshot }

    .change =
    #SubscriptionChangeEvent

    <b>🔅 Событие: Изменение подписки!</b>

    { hdr-payment }
    { frg-payment-info }

    { hdr-user }
    { frg-user-info }

    { hdr-plan }
    { frg-plan-snapshot-comparison }

    .expiring =
    { $is_trial ->
    [0]
    <b>⚠️ Внимание! Ваша подписка закончится через { unit-day }.</b>

    Продлите ее заранее, чтобы не терять доступ к сервису!
    *[1]
    <b>⚠️ Внимание! Ваш бесплатный пробник закончится через { unit-day }.</b>

    Оформите подписку, чтобы не терять доступ к сервису!
    }

    .expired =
    <b>⛔ Внимание! Доступ приостановлен — VPN не работает.</b>

    { $is_trial ->
    [0] Ваша подписка истекла, продлите ее, чтобы продолжить пользоваться VPN!
    *[1] Ваш бесплатный пробный период закончился. Оформите подписку, чтобы продолжить пользоваться сервисом!
    }

    .expired-ago =
    <b>⛔ Внимание! Доступ приостановлен — VPN не работает.</b>

    { $is_trial ->
    [0] Ваша подписка истекла { unit-day } назад, продлите ее, чтобы продолжить пользоваться сервисом!
    *[1] Ваш бесплатный пробный период закончился { unit-day } назад. Оформите подписку, чтобы продолжить пользоваться сервисом!
    }

    .limited =
    <b>⛔ Внимание! Доступ приостановлен — VPN не работает.</b>

    Ваш трафик израсходован. { $traffic_strategy ->
    [NO_RESET] { $is_trial ->
        [0] Продлите подписку, чтобы сбросить трафик и продолжить пользоваться сервисом!
        *[1] Оформите подписку, чтобы продолжить пользоваться сервисом!
        }
    *[RESET] { $reset_at ->
        [0] Точное время восстановления трафика пока неизвестно.
        *[DATE] Трафик будет восстановлен { $reset_at } ({ $has_reset_time ->
            [1] через { $reset_time }
            *[0] менее чем через минуту
            }).
        } { $is_trial ->
        [0] Вы также можете продлить подписку, чтобы сбросить трафик.
        *[1] Вы также можете оформить подписку, чтобы пользоваться сервисом без ограничений.
        }
    }

    .not-connected =
    <b>🔌 Не получилось подключиться?</b>

    Если у вас возникли сложности с настройкой VPN — мы готовы помочь! Напишите в поддержку, и мы разберемся вместе.

    .revoked =
    #SubscriptionRevokedEvent

    <b>🔅 Событие: Пользователь перевыпустил подписку!</b>

    { hdr-user }
    { frg-user-info }

    { hdr-subscription }
    { frg-subscription-details }


event-node =
    .connection-lost =
    #NodeConnectionLostEvent

    <b>🔅 Событие: Соединение с узлом потеряно!</b>

    { hdr-node }
    { frg-node-info }

    .connection-restored =
    #NodeConnectionRestoredEvent

    <b>🔅 Событие: Соединение с узлом восстановлено!</b>

    { hdr-node }
    { frg-node-info }

    .traffic-reached =
    #NodeTrafficReachedEvent

    <b>🔅 Событие: Узел достиг порога лимита трафика!</b>

    { hdr-node }
    { frg-node-info }


event-torrent-blocker =
    .user-blocked =
    <b>⛔ Доступ на сервере временно ограничен.</b>

    На ноде <b>{ $node_name }</b> зафиксирован BitTorrent трафик.
    Ограничение будет действовать еще <b>{ $block_duration }</b>.

    Если нужна помощь с настройкой подключения, обратитесь в поддержку.

    .report =
    #TorrentBlockedEvent

    <b>⚠️ Событие: Обнаружен BitTorrent трафик!</b>

    { hdr-user }
    { frg-user-info }

    <blockquote>
    • <b>Нода</b>: { $node_name }
    • <b>IP</b>: <code>{ $blocked_ip }</code>
    • <b>Длительность блока</b>: { $block_duration }
    • <b>Разблокировка</b>: { $will_unblock_at }
    • <b>Протокол</b>: <code>{ $protocol }</code>
    • <b>Источник</b>: <code>{ $source }</code>
    • <b>Назначение</b>: <code>{ $destination }</code>
    </blockquote>


event-referral =
    .attached =
    <b>🎉 Вы пригласили друга!</b>

    <blockquote>
    Пользователь <b>{ $name }</b> присоединился по вашей пригласительной ссылке! Условия вознаграждения доступны в разделе «Пригласить».
    </blockquote>

    .reward =
    <b>💰 Вам начислена награда!</b>

    <blockquote>
    Пользователь <b>{ $name }</b> совершил платеж. Вы получили { $reward_type ->
    [POINTS] <b>{ $value } { $value ->
        [one] балл
        [few] балла
        *[more] баллов
        }</b>

    <i>Для использования баллов перейдите в раздел "Пригласить" в боте, чтобы узнать о доступных наградах и способах их использования.</i>
    [EXTRA_DAYS] <b>{ $value } доп. { $value ->
        [one] день
        [few] дня
        *[more] дней
        }</b> к вашей подписке!
    *[OTHER] <b>{ $value } { $reward_type }</b>
    }
    </blockquote>

    .reward-failed =
    <b>❌ Не получилось выдать награду!</b>

    <blockquote>
    Пользователь <b>{ $name }</b> совершил платеж, но мы не смогли начислить вам вознаграждение из-за того что <b>у вас нет купленной подписки</b>, к которой можно было бы добавить { $value } { $reward_type ->
    [POINTS] { $value ->
        [one] балл
        [few] балла
        *[more] баллов
        }
    [EXTRA_DAYS] доп. { $value ->
        [one] день
        [few] дня
        *[more] дней
        }
    *[OTHER] { $reward_type }
    }.

    <i>Купите подписку, чтобы получать бонусы за приглашенных друзей!</i>
    </blockquote>

    .invitation-reward =
    <b>🎁 Вам начислена награда за приглашение!</b>

    <blockquote>
    Пользователь <b>{ $name }</b> зарегистрировался по вашей ссылке. Вы получили <b>{ $value } { $reward_type ->
    [POINTS] { $value ->
        [one] балл
        [few] балла
        *[more] баллов
        }
    [EXTRA_DAYS] доп. { $value ->
        [one] день
        [few] дня
        *[more] дней
        }
    *[OTHER] { $reward_type }
    }</b>{ $reward_type ->
    [EXTRA_DAYS] { space }к вашей подписке!
    *[OTHER] !
    }
    </blockquote>

    .invitation-reward-failed =
    <b>❌ Не получилось выдать награду за приглашение!</b>

    <blockquote>
    Пользователь <b>{ $name }</b> зарегистрировался по вашей ссылке, но начислить награду не удалось: <b>у вас нет подписки</b>, к которой можно было бы добавить бонусные дни.

    <i>Оформите пробную или купленную подписку, чтобы получать дни за приглашения.</i>
    </blockquote>

event-promocode =
    .activated =
    #PromocodeActivatedEvent

    <b>🔅 Событие: Активация промокода!</b>

    { hdr-user }
    { frg-user-info }

    <b>🎟 Промокод</b>:
    <blockquote>
    • <b>Код</b>: <code>{ $promocode_code }</code>
    • <b>Тип</b>: { promocode-type }
    • <b>Награда</b>: { frg-promocode-reward }
    </blockquote>

event-payment =
    .refunded =
    #PaymentRefundedEvent

    <b>⚠️ Событие: Платеж возвращен!</b>

    { hdr-payment }
    { frg-payment-info }

    { hdr-user }
    { frg-user-info }

    Требуется ручная проверка — подписка пользователя могла остаться активной.

    .referral-failed =
    <b>⚠️ Не удалось начислить реферальную награду</b>

    { hdr-payment }
    { frg-payment-info }

    { hdr-user }
    { frg-user-info }

    Покупка завершена успешно, но при начислении реферальной награды произошла ошибка. Требуется ручная проверка.

    .purchase-failed =
    <b>⚠️ Событие: Ошибка обработки платежа!</b>

    { hdr-payment }
    { frg-payment-info }

    { hdr-user }
    { frg-user-info }

    Платеж получен, но не удалось выдать подписку. Транзакция помечена как FAILED. Требуется ручная проверка.

event-earning-task-completed =
    #TaskCompletedEvent

    <b>✅ Событие: Выполнение задания!</b>

    { hdr-user }
    { frg-user-info }

    <b>📣 Выполненное задание</b>:
    <blockquote>
    • <b>Канал</b>: <a href="{ $channel_url }">{ $channel_title }</a>
    • <b>ID канала</b>: <code>{ $channel_id }</code>
    </blockquote>

    <b>🎁 Награда</b>:
    <blockquote>
    { $days ->
        [0] { empty }
        *[HAS] • <b>Дни подписки</b>: +{ NUMBER($days, useGrouping: 0) }
        • <b>Срок подписки</b>: { $expire_before } → { $expire_after }
    }
    { $plan_changed ->
        [1] • <b>Тариф</b>: { $plan_before } → { $plan_after }
        *[0] { empty }
    }
    { $kind_changed ->
        [1] • <b>Тип подписки</b>: { $kind_before } → { $kind_after }
        *[0] { empty }
    }
    { $traffic_limit_changed ->
        [1] • <b>Лимит трафика</b>: { $traffic_limit_before } → { $traffic_limit_after }
        *[0] { empty }
    }
    { $device_limit_changed ->
        [1] • <b>Лимит устройств</b>: { $device_limit_before } → { $device_limit_after }
        *[0] { empty }
    }
    { $reset_traffic ->
        [1] • <b>Сброс трафика</b>: { $traffic_before } → { $traffic_after }
        *[0] { empty }
    }
    { $discount ->
        [0] { empty }
        *[HAS] • <b>Скидка на следующую покупку</b>: { NUMBER($discount_before, useGrouping: 0) }% → { NUMBER($discount_after, useGrouping: 0) }%
    }
    </blockquote>

earning-event-unknown = Нет данных
earning-event-no-subscription = Нет подписки
earning-event-trial = Пробная
earning-event-regular = Обычная

event-remnashop-welcome =
    <b>💎 Meow VPN (ToBeVPN) v{ $version }</b>

    ВПН сервис реализующий полный цикл предоставления услуг от собственных решений на различные платформы до выдачи простых конфиг-подписок для ваших приложений-клиентов.

    ⭐ <i>Поставьте звездочку на <a href="{ $repository }">GitHub</a> и присоединяйтесь к нашему <a href="https://t.me/@alstrive">сообществу</a>.</i>

event-shop-report =
    📊 <b>Отчёт за { $day } · { $zone }</b>
    Регистрации — { $new_users }
    Начали пробный период — { $new_trials }
    Первые оплаты — { $payers }, из них после триала — { $converted }

    <b>Выручка за день — { $revenue }</b>
    Покупки — { $new }
    Продления — { $renew }
    Смены тарифа — { $change }

    <b>Сейчас активны</b>
    Пробные подписки — { $active_trials }
    Оплаченные подписки — { $active_paid }
    Из них без первого подключения — { $never }

    <b>Лидеры по приглашениям за день</b>
    { $top }

service-issue =
    { $kind ->
    [smtp] ошибки доставки SMTP
    [gateway] неудачные платежи через { $gateway } за час
    [outbox] события промокодов в очереди более 5 минут
    [exhausted] исчерпаны попытки доставки событий промокодов
    [signup] всплеск регистраций за час
    [trial] всплеск активаций триала за час
    *[other] сбой сервиса
    }

event-service-alert =
    ⚠️ <b>Требуется внимание</b>
    { service-issue }{ $kind ->
    [smtp] .
    *[other] { " — " }{ $value }
    }

event-service-recovered =
    ✅ <b>Сигнал снят</b>
    { service-issue }
