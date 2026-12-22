from aiogram import Router

from src.core.seller import manual as manual_enabled

from . import extra
from .extra import monitor


def setup_routers(router: Router) -> None:
    if manual_enabled():
        from .manual import router as access_router  # noqa: PLC0415

        router.include_routers(
            monitor.router, extra.notification.router, extra.key_list.router, access_router
        )
        return
    from src.telegram import receipts  # noqa: PLC0415
    from src.telegram.purchase_widget import router as purchase_widget_router  # noqa: PLC0415

    from . import dashboard, menu, subscription  # noqa: PLC0415
    from .extra import (  # noqa: PLC0415
        channel_member,
        commands,
        goto,
        inline,
        member,
        owner,
        payment,
        payment_check,
        test,
    )

    # WARNING: The order of router registration matters!
    routers = [
        payment.router,
        extra.notification.router,
        test.router,
        monitor.router,
        owner.router,
        commands.router,
        member.router,
        channel_member.router,
        payment_check.router,
        extra.key_list.router,
        goto.router,
        inline.router,
        purchase_widget_router.router,
        #
        receipts.router,
        menu.handlers.router,
        menu.dialog.router,
        #
        subscription.dialog.router,
        #
        dashboard.dialog.router,
        dashboard.statistics.dialog.router,
        dashboard.access.dialog.router,
        dashboard.broadcast.dialog.router,
        dashboard.promocodes.dialog.router,
        #
        dashboard.remnashop.dialog.router,
        dashboard.remnashop.gateways.dialog.router,
        dashboard.remnashop.referral.dialog.router,
        dashboard.remnashop.notifications.dialog.router,
        dashboard.remnashop.plans.dialog.router,
        dashboard.remnashop.menu_editor.dialog.router,
        dashboard.remnashop.backup.dialog.router,
        dashboard.remnashop.advertising.dialog.router,
        dashboard.remnashop.extra.dialog.router,
        #
        dashboard.users.dialog.router,
        dashboard.users.user.dialog.router,
    ]

    router.include_routers(*routers)
