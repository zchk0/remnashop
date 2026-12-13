btn-back =
    .general = ⬅️ Back
    .menu = ↩️ Main menu
    .menu-return = ↩️ Return to main menu
    .dashboard = ↩️ Return to dashboard
    .referrals = 👪 Referral list

btn-common =
    .notification-close = ❌ Close
    .devices-empty = ⚠️ You have no connected devices
    .cancel = Cancel
    .confirm-delete = ✅ Yes, delete
    .next = ▶️ Next
    .prev = ◀️ Previous

    .squad-choice = { $selected ->
    [1] 🔘
    *[0] ⚪
    } { $name }

    .duration = ⌛ { $value ->
    [0] { unlimited }
    *[OTHER] { unit-day }
    }

btn-devices =
    .delete-all = 🗑 Delete all devices
    .reissue = 🔄 Reissue subscription
    .confirm-delete = ✅ Yes, delete
    .confirm-reissue = ✅ Yes, reset
    .cancel-reissue = ❌ No

    .item = { $platform_icon } { $platform } { $device_model ->
    [0] { space }
    *[HAS] ({ $device_model }){ space }
    }— { $created_at }

btn-backup =
    .active-toggle = { $enabled ->
        [1] 🟢 Enabled
        *[0] 🔴 Disabled
    }
    .set-interval = 🕐 Interval
    .set-max-files = 📁 Number of files
    .send-toggle = { $send_to_chat ->
        [1] ✅ Send to chat: enabled
        *[0] ❌ Send to chat: disabled
    }
    .backup-assets = 📦 Back up assets
    .backup-db = 🗄 Back up database

btn-remnashop-info =
    .release-latest = 👀 View
    .how-upgrade = ❓ How to update
    .github = ⭐ GitHub
    .telegram = 👪 Telegram
    .donate = 💰 Support the developer
    .docs = 📖 Documentation

btn-requirement =
    .rules-accept = ✅ Accept terms
    .channel-join = ❤️ Open channel
    .channel-confirm = ✅ Confirm

btn-menu =
    .trial = 🎁 TRY FOR FREE
    .trial-paid = 🚀 TRY FOR { $trial_price }
    .connect = 🚀 Connect
    .connect-reserve = 🔗 Connect (backup)
    .devices = 📱 Devices
    .subscription = 💳 Subscription
    .invite = 👥 Invite
    .support = 🆘 Support
    .web-cabinet = 🌐 My account
    .dashboard = 🛠 Dashboard

    .connect-not-available =
    ⚠️ { $status ->
    [LIMITED] TRAFFIC LIMIT EXCEEDED
    [EXPIRED] SUBSCRIPTION EXPIRED
    *[OTHER] YOUR SUBSCRIPTION IS NOT WORKING
    } ⚠️

btn-invite =
    .copy-web = 📋 Website link
    .position = 📋 { $channel } · { $position ->
        [top] top
        [bottom] bottom
        [hidden] hidden
        *[middle] middle
    }
    .about = ❓ About the reward
    .copy = 📋 Telegram link
    .send = 📩 Invite
    .qr = 🧾 QR code
    .withdraw-points = 💎 Exchange points
    .reset-referral = 🔄 Reset referral link

btn-dashboard =
    .statistics = 📊 Statistics
    .users = 👥 Users
    .broadcast = 📢 Broadcasts
    .promocodes = 🎟 Promo codes
    .access = 🔓 Access mode
    .remnawave = 🌊 RemnaWave
    .remnashop = 🛍 RemnaShop
    .transactions = 🧾 Transactions
    .importer = 📥 Import users

btn-statistics =
    .users = 👥 Users
    .subscriptions = 💳 Subscriptions
    .transactions = 🧾 Transactions
    .promocodes = 🎁 Promo codes
    .referrals = 👪 Referrals

    .subscription-page =
    { $page ->
        [0] { $is_current ->
            [1] [ Overall statistics ]
            *[0] Overall statistics
        }
        *[OTHER] { $is_current ->
            [1] [ { $plan_name } ]
            *[0] { $plan_name }
        }
    }

    .transaction-page =
    { $page ->
        [0] { $is_current ->
            [1] [ Overall statistics ]
            *[0] Overall statistics
        }
        *[OTHER] { $is_current ->
            [1] [ { gateway-type } ]
            *[0] { gateway-type }
        }
    }

btn-users =
    .search = 🔍 Find user
    .recent-registered = 🆕 Recently registered
    .recent-activity = 📝 Recently active
    .blacklist = 🚫 Blocklist
    .unblock-all = 🔓 Unblock all
    .blacklist-view = 🗒️ Blocked users
    .blacklist-block = ⛔ Block by ID
    .blacklist-sources = 🔗 Auto-updated lists
    .source-keep = Keep
    .source-disable = Disable
    .source-delete = Delete
    .blacklist-sources-sync = 🔄 Synchronize
    .blacklist-block-clear = 🗑 Clear ID list

    .blacklist-source = 🔗 { $source }

btn-yookassa-autopay-settings = YooKassa automatic renewal
btn-yookassa-autopay-consent = Enable automatic renewal
btn-yookassa-autopay-cancel = Disable automatic renewal

btn-user =
    .discount = 💸 Discount
    .discount-personal = 👤 Personal discount
    .discount-purchase = 🎟 Next purchase discount
    .points = 💎 Points
    .statistics = 📊 Statistics
    .referrals = 👪 Referrals
    .message = 📩 Message
    .role = 👮‍♂️ Role
    .transactions = 🧾 Transactions
    .give-access = 🔑 Plan access
    .current-subscription = 💳 Current subscription
    .subscription-traffic-limit = 🌐 Traffic limit
    .subscription-device-limit = 📱 Device limit
    .subscription-expire-time = ⏳ Expiration time
    .subscription-squads = 🔗 Squads
    .subscription-traffic-reset = 🔄 Reset traffic
    .subscription-devices = 🗒️ Device list
    .subscription-url = 📋 Copy link
    .subscription-delete = ❌ Delete
    .subscription-reissue = ♻️ Reissue
    .message-preview = 👀 Preview
    .message-confirm = ✅ Send
    .referral-reset = 🔄 Reset referral link
    .sync = 🌀 Synchronize
    .sync-remnawave = 🌊 Use Remnawave data
    .sync-remnashop = 🛍 Use Remnashop data
    .give-subscription = 🎁 Grant subscription
    .payment-recheck = 🔄 Recheck payment
    .issue-order = Grant without payment
    .refund-order = Refund payment
    .subscription-internal-squads = ⏺️ Internal squads
    .subscription-external-squads = ⏹️ External squad

    .allowed-plan-choice = { $selected ->
    [1] 🔘
    *[0] ⚪
    } { $plan_name }

    .subscription-active-toggle = { $is_active ->
    [1] 🔴 Disable
    *[0] 🟢 Enable
    }

    .transaction = { $status ->
    [PENDING] 🕓
    [COMPLETED] ✅
    [CANCELED] ❌
    [REFUNDED] 💸
    [FAILED] ⚠️
    *[OTHER] { $status }
    } { $created_at } · { gateway-type }

    .trial-toggle = { $is_trial_available ->
    [1] 🧪 Trial: available
    *[0] 🧪 Trial: unavailable
    }

    .block = { $is_blocked ->
    [1] 🔓 Unblock
    *[0] 🔒 Block
    }

btn-broadcast =
    .audience = 👥 Audience
    .delivery = 📮 Delivery channel
    .delivery-telegram = 💬 Telegram direct messages
    .delivery-channel = 📣 Telegram channel post
    .delivery-email = ✉️ Email
    .schedule = 🕒 Send time
    .schedule-confirm = ✅ Schedule broadcast
    .send-now = Send immediately
    .email-subject = ✏️ Email subject
    .copy-draft = 📋 Copy to draft
    .save-draft = 💾 Save draft
    .edit-draft = ✏️ Open draft
    .remove = 🗑 Remove from list
    .section-buy = 🛒 Choose a plan
    .section-devices = 📱 My devices
    .section-terms = 📄 Legal documents
    .list = 🗒️ All broadcasts
    .all = 👥 Everyone
    .plan = 📦 By plan
    .subscribed = ✅ Subscribed
    .unsubscribed = ❌ Unsubscribed
    .expired = ⌛ Expired subscriptions
    .trial = ✳️ Trial users
    .available-tasks = 📋 Available tasks
    .content = ✉️ Edit content
    .buttons = ✳️ Edit buttons
    .custom-button = Custom button
    .custom-button-text = ✏️ Edit text
    .custom-button-url = 🔗 Edit link
    .custom-button-delete = 🗑️ Delete custom button
    .link-preview = { $enabled ->
        [1] 🔘
       *[0] ⚪
    } Link previews
    .excluded-users = 🚫 Exclusions ({ $count } IDs, { $registration_days ->
        [7] older than 7 days
        [30] older than 30 days
        [90] older than 90 days
       *[0] no age filter
    })
    .excluded-users-reset = 🗑️ Clear exclusions
    .registration-exclusion = { $selected ->
        [1] 🔘
       *[0] ⚪
    } { $days ->
        [7] Exclude accounts older than a week
        [30] Exclude accounts older than a month
        [90] Exclude accounts older than a quarter
       *[0] Do not exclude by registration time
    }
    .preview = 👀 Preview
    .repeat = 🔁 Send to new recipients
    .repeat-all = 🔁 Send to everyone
    .confirm = ✅ Start broadcast
    .refresh = 🔄 Refresh data
    .cancel = ⛔ Stop broadcast
    .delete = ❌ Delete sent messages

    .plan-title = { $is_active ->
    [1] 🟢
    *[0] 🔴
    } { $name }

    .button-choice = { $selected ->
    [1] 🔘
    *[0] ⚪
    }

    .title = { $status ->
        [DRAFT] 📝 Draft · { $created_at }
        [SCHEDULED] 🕒 Scheduled · { $created_at }
    [PROCESSING] ⏳
    [COMPLETED] ✅
    [CANCELED] ⛔
    [DELETED] ❌
    [ERROR] ⚠️
    *[OTHER] { $status }
    } { $created_at }

btn-tobevpn-broadcast =
    .open = 🔔 TobeVPN
    .title = 🔔 ToBeVPN · { $title } · { $created_at }
    .scheduled-title = 🕒 ToBeVPN · { $title } · { $created_at }
    .all = 👥 All installations
    .guests = Telegram not linked
    .telegram-linked = Telegram linked
    .action = { $open_plans ->
        [1] ☑️ Open plans button
       *[0] ⬜ Open plans button
    }
    .open-channel = { $open_channel ->
        [1] ☑️ Open channel button
       *[0] ⬜ Open channel button
    }
    .open-year-summary = { $open_year_summary ->
        [1] ☑️ Open year summary button
       *[0] ⬜ Open year summary button
    }
    .schedule = 🕒 Set send time
    .clear-schedule = Clear schedule
    .publish = { $has_schedule ->
        [1] ✅ Schedule
       *[0] ✅ Publish to TobeVPN
    }
    .delete = { $is_scheduled ->
        [1] Cancel scheduled broadcast
       *[0] 🗑️ Delete for everyone
    }

btn-goto =
    .share-referral = 📤 Share invite
    .subscription = 💳 Buy subscription
    .promocode = 🎟 Redeem promo code
    .invite = 👥 Invite
    .earning = 🎁 Open tasks
    .subscription-renew = 🔄 Renew subscription
    .user-profile = 👤 Open user
    .referrer-profile = 🤝 Open inviter
    .contact-support = 📩 Contact support

btn-promocodes =
    .save = ✅ Save
    .create = 🆕 Create promo code
    .confirm = ✅ Create promo code
    .delete = 🗑️ Delete
    .regenerate = 🔄 Regenerate
    .code = 🏷️ Code
    .type = 🔖 Reward type
    .availability = ✴️ Access
    .reward = 🎁 Reward
    .plan = 📦 Plan
    .expires = ⌛ Validity period
    .max-activations = 🔢 Redemption limit
    .reset = 🔄 Reset

    .plan-duration = { $days ->
        [one] { $days } day
        [few] { $days } days
        *[more] { $days } days
    }

    .item = 🎟 { $code } — { promocode-type }

    .active-toggle = { $is_active ->
    [1] 🟢 Enabled
    *[0] 🔴 Disabled
    }

    .reusable-toggle = 🔁 { $is_reusable ->
    [1] Repeat: yes
    *[0] Repeat: no
    }
    .reset-traffic-toggle = { $reset_traffic ->
        [1] ☑️ Reset traffic
       *[0] ⬜ Reset traffic
    }

btn-access =
    .mode = { access-mode }
    .conditions = ⚙️ Access requirements
    .rules = ✳️ Terms acceptance
    .channel = ❇️ Channel membership

    .payments-toggle = { $enabled ->
    [1] 🔘
    *[0] ⚪
    } Payments

    .registration-toggle = { $enabled ->
    [1] 🔘
    *[0] ⚪
    } Registration

    .condition-toggle = { $enabled ->
    [1] 🔘 Enabled
    *[0] ⚪ Disabled
    }

btn-remnashop =
    .admins = 👮‍♂️ Administrators
    .gateways = 🌐 Payment providers
    .referral = 👥 Referral system
    .advertising = 🎯 Advertising
    .plans = 📦 Plans
    .notifications = 🔔 Notifications
    .logs = 📄 Logs
    .menu-editor = 🎛 Main menu editor
    .backup = 💾 Backup
    .extra = ⚙️ Additional settings

btn-remnashop-transaction = { $status ->
    [PENDING] 🕓
    [COMPLETED] ✅
    [CANCELED] ❌
    [REFUNDED] 💸
    [FAILED] ⚠️
    *[OTHER] { $status }
    } #{ $user_id } · { gateway-type } · { $created_at }

btn-remnashop-extra =
    .device-single = { $enabled ->
        [1] 🟢
        *[0] 🔴
    } Delete device

    .device-all = { $enabled ->
        [1] 🟢
        *[0] 🔴
    } Delete all devices

    .link-reset = { $enabled ->
        [1] 🟢
        *[0] 🔴
    } Reissue subscription
    .referral-reset = { $enabled ->
        [1] 🟢
        *[0] 🔴
    } Reset referral link

    .trial-channel-guard = { $enabled ->
        [1] 🟢
        *[0] 🔴
    } Auto-disable trial

    .mini-app-reserve = { $enabled ->
        [1] 🟢
        *[0] 🔴
    } Backup connection button

    .toggle = { $enabled ->
        [1] 🟢 Enabled
        *[0] 🔴 Disabled
    }

btn-menu-editor =
    .text = 🏷️ Text
    .availability = ✴️ Access
    .type = 🔖 Type
    .payload = 📄 Data
    .color = 🎨 Color
    .confirm = ✅ Save
    .color-default = No color
    .color-primary = Primary
    .color-success = Green
    .color-danger = Red

    .button = { $is_active ->
        [1] 🟢
        *[0] 🔴
    } { $text }

    .active-toggle = { $is_active ->
        [1] 🟢 Enabled
        *[0] 🔴 Disabled
    }

    .subscribers-only-toggle = { $subscribers_only ->
        [1] 💳 Subscribed
        *[0] 👥 Everyone
    }

btn-rivara-methods = 💳 Payment methods
btn-rivara-method-toggle = { $enabled ->
    [1] 🔴 Disable method
   *[other] 🟢 Enable method
    }

btn-gateway =
    .title = { gateway-type }
    .setting = { $field ->
        [AUTOPAY_DISPLAY_NAME] 🏷️ Auto-payment name
        *[other] { $field }
        }
    .display-name = 🏷️ Display name
    .webhook-copy = 📋 Copy webhook
    .test = 🐞 Test
    .default-currency = 💸 Default currency
    .placement = 🔢 Change order
    .field-reset = ♻️ Reset value

    .active-toggle = { $is_active ->
    [1] 🟢 Enabled
    *[0] 🔴 Disabled
    }

    .default-currency-choice = { $enabled ->
    [1] 🔘
    *[0] ⚪
    } { $symbol } { $currency }

btn-referral =
    .level = 🔢 Level
    .reward-type = 🎀 Reward type
    .accrual-strategy = 📍 Reward trigger
    .reward-strategy = ⚖️ Payment reward calculation
    .reward = 🎁 Payment reward
    .invitation-reward = 👥 Invitation reward

    .active-toggle = { $is_enable ->
    [1] 🟢 Enabled
    *[0] 🔴 Disabled
    }

    .level-choice = { $type ->
    [1] 1️⃣
    [2] 2️⃣
    [3] 3️⃣
    *[OTHER] { $type }
    }

    .reward-choice = { $type ->
    [POINTS] 💎 Points
    [EXTRA_DAYS] ⏳ Days
    *[OTHER] { $type }
    }

    .accrual-strategy-choice = { $type ->
    [ON_FIRST_PAYMENT] 💳 First payment
    [ON_EACH_PAYMENT] 💸 Every payment
    [ON_INVITATION] 👥 Invitation
    [ON_FIRST_PAYMENT_AND_INVITATION] 💳 First payment + invitation
    [ON_EACH_PAYMENT_AND_INVITATION] 💸 Every payment + invitation
    *[OTHER] { $type }
    }

    .reward-strategy-choice = { $type ->
    [AMOUNT] 🔸 Fixed
    [PERCENT] 🔹 Percentage
    *[OTHER] { $type }
    }

btn-notifications =
    .user = 👥 User
    .system = ⚙️ System
    .route = 📡 Route
    .default-route = 📡 Default route
    .chat-id = 💬 Change chat
    .thread-id = 📁 Change thread
    .route-clear = ❌ Delete route

    .user-choice = { $enabled ->
    [1] 🔘
    *[0] ⚪
    } { notification-type }

    .system-choice = { $enabled ->
    [1] 🔘
    *[0] ⚪
    } { $has_route ->
    [1] 📡
    *[0] { space }
    } { notification-type }

    .active-toggle = { $is_active ->
    [1] 🟢 Enabled
    *[0] 🔴 Disabled
    }

btn-plans =
    .save = ✅ Save
    .create = 🆕 Create plan
    .create-confirm = ✅ Create plan
    .delete = ❌ Delete
    .name = 🏷️ Name
    .description = 💬 Description
    .description-remove = ❌ Delete current description
    .tag = 📌 Tag
    .tag-remove = ❌ Delete current tag
    .type = 🔖 Type
    .availability = ✴️ Access
    .durations-prices = ⏳ Durations and 💰 Prices
    .duration-discount-toggle = { $show_duration_discount ->
    [1] 🔘
    *[0] ⚪
    } Show duration discount
    .traffic = 🌐 Traffic
    .devices = 📱 Devices
    .allowed = 👥 Allowed users
    .squads = 🔗 Squads
    .internal-squads = ⏺️ Internal squads
    .external-squads = ⏹️ External squad
    .duration-add = 🆕 Add duration
    .price-choice = 💸 { $price } { $currency }
    .export = 📤 Export
    .import = 📥 Import
    .exporting = 📤 Export
    .importing = 📥 Import
    .url = 📋 Copy plan link

    .trial = { $is_trial ->
    [1] 🔘
    *[0] ⚪
    } Trial

    .export-choice = { $selected ->
    [1] 🔘
    *[0] ⚪
    } { $name }

    .title = { $is_active ->
    [1] 🟢
    *[0] 🔴
    } { $name }

    .active-toggle = { $is_active ->
    [1] 🟢 Enabled
    *[0] 🔴 Disabled
    }

    .type-choice = { $type ->
    [TRAFFIC] 🌐 Traffic
    [DEVICES] 📱 Devices
    [BOTH] 🔗 Traffic + devices
    [UNLIMITED] ♾️ Unlimited
    *[OTHER] { $type }
    }

    .availability-choice = { $type ->
    [ALL] 🌍 Everyone
    [NEW] 🌱 New users
    [EXISTING] 👥 Customers
    [INVITED] ✉️ Invited users
    [ALLOWED] 🔐 Allowed users
    [LINK] 🔗 Via link
    *[OTHER] { $type }
    }

    .traffic-strategy-choice = { $selected ->
    [1] 🔘 { traffic-strategy }
    *[0] ⚪ { traffic-strategy }
    }


btn-remnawave =
    .users = 👥 Users
    .hosts = 🌐 Hosts
    .nodes = 🖥️ Nodes
    .inbounds = 🔌 Inbounds

btn-importer =
    .from-xui = 💩 Import from 3X-UI panel
    .sync-from-panel = 🌀 Synchronization: panel → bot
    .sync-from-bot = 🤖 Synchronization: bot → panel
    .sync-start = ▶️ Synchronize
    .squads = 🔗 Internal squads
    .import-all = ✅ Import all
    .import-active = ❇️ Import active

btn-subscription =
    .duration-month = { $value } mo.
    .plan = 💳 Get a subscription
    .new = 💸 Buy subscription
    .renew = 🔄 Renew
    .change = 🔃 Change
    .promocode = 🎟 Redeem promo code
    .promocode-confirm = ✅ Confirm
    .pay = 💳 Pay
    .get = 🎁 Get for free
    .back-plans = ⬅️ Back to plan selection
    .back-duration = ⬅️ Change duration
    .back-payment-method = ⬅️ Change payment method
    .connect = 🚀 Connect

    .payment-method = { $is_recommended ->
        [1] ⭐ { $gateway_title }
       *[0] { $gateway_title }
    } | { $final_amount ->
    [0] 🎁
    *[HAS] { $final_amount }{ $currency }
    }

    .duration = { $period } | { $final_amount ->
    [0] 🎁
    *[HAS] { $final_amount }{ $currency }
    }{ $duration_discount_percent ->
    [0] { space }
    *[HAS] { space }(-{ $duration_discount_percent }%)
    }

btn-gateway-recommended = ⭐ Recommended payment method
btn-gateway-recommendation-item = { $selected ->
    [1] ✅ { $title }
   *[0] { $title }
}
btn-gateway-recommendation-clear = Clear recommendation
btn-gateway-markups = Payment method markups
btn-gateway-markups-toggle = { $enabled ->
    [1] Markups enabled
   *[0] Markups disabled
}

btn-ad-links =
    .finance = 💰 Cost and share
    .channel-bot = { $enabled ->
        [1] ✅ Bot
       *[0] ❌ Bot
    }
    .channel-web = { $enabled ->
        [1] ✅ Web
       *[0] ❌ Web
    }
    .save = ✅ Save
    .create = 🆕 Create link
    .create-confirm = ✅ Create link
    .delete = ❌ Delete link
    .name = 🏷️ Name
    .code = 🔗 Code
    .regenerate = 🔄 Regenerate
    .stats = 📊 Statistics
    .url = 📋 Telegram link

    .title = { $is_active ->
    [1] 🟢
    *[0] 🔴
    } { $name }

    .active-toggle = { $is_active ->
    [1] 🟢 Enabled
    *[0] 🔴 Disabled
    }

btn-reset-bot-menu = 🔄 Reset bot menu
btn-menu-emoji = ⭐ Premium emoji
btn-menu-emoji-clear = Remove icon

btn-device-rename = Rename
btn-device-clear-name = Clear name
btn-device-delete = Delete device
btn-sync-import-users = Sync and import missing users
btn-sync-existing-users = Sync existing users

btn-report-schedule = 🕒 { $shop_timezone } · { $report_hour }:05


btn-trial-captcha =
    { $trial_captcha_mode ->
        [always] 🧩 Trial CAPTCHA · Always
        [surge] 🧩 Trial CAPTCHA · During a surge
       *[off] 🧩 Trial CAPTCHA · Off
    }
btn-subscription-limit = 📦 Subscription limit · { $max_subscriptions }
btn-plan-renewal =
    { $renewal_mode ->
        [on] 🔄 Renewals · Allowed
        [off] 🔄 Renewals · Disabled
       *[auto] 🔄 Renewals · While on sale
    }
btn-additional = ➕ Buy another subscription
btn-connections = 🚀 Choose a subscription to connect
btn-renew-extra = 🔄 Renew { $title }

btn-expiry-options = ⏳ Expiry and access
btn-expiry-grace = Grace period · { $grace_enabled ->
    [1] On
   *[0] Off
    }
btn-expiry-disable = Auto-disable · { $expiry_disable_enabled ->
    [1] On
   *[0] Off
    }
btn-expiry-leave = On leaving · { $revoke_leave ->
    [1] Revoke
   *[0] Pause
    }
btn-expiry-block = Revoke on bot block · { $revoke_block ->
    [1] On
   *[0] Off
    }

btn-shop-pricing = Prices and discounts

btn-ref-links = 👥 Invited users and bonus days
btn-ref-apply = Confirm change
btn-redeem-days = 🎁 Bonus days · { $bonus_days }
btn-days-confirm = Confirm redemption
