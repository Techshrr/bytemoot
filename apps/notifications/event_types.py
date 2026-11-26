MAIL_EVENTS = (
    "account.registered.v1",
    "account.password_reset_requested.v1",
    "account.verification_requested.v1",
)
REPLY_CREATED = "discussion.reply_created.v1"
WORKER_EVENTS = (*MAIL_EVENTS, REPLY_CREATED)
