MAIL_EVENTS = (
    "account.registered.v1",
    "account.password_reset_requested.v1",
    "account.verification_requested.v1",
    "account.login_code_requested.v1",
    "account.provider_linked.v1",
    "account.provider_unlinked.v1",
    "moderation.content_hidden.v1",
    "escrow.status_changed.v1",
)
REPLY_CREATED = "discussion.reply_created.v1"
WORKER_EVENTS = (*MAIL_EVENTS, REPLY_CREATED)
