from src.core.seller import manual

if manual():
    from . import key_list, notification

    __all__ = ["key_list", "notification"]
else:
    from . import (
        channel_member,
        commands,
        goto,
        inline,
        key_list,
        member,
        notification,
        payment,
        payment_check,
        test,
    )

    __all__ = [
        "channel_member",
        "commands",
        "goto",
        "inline",
        "key_list",
        "member",
        "notification",
        "payment",
        "payment_check",
        "test",
    ]
