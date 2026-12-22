from aiogram import Router

from src.core.seller import manual as manual_enabled
from src.telegram import receipts
from src.telegram.purchase_widget import router as purchase_widget_router

from . import dashboard, extra, menu, subscription
from .extra import monitor, owner


def setup_routers(router: Router) -> None:
    if manual_enabled():
        from .manual import router as access_router  # noqa: PLC0415

        router.include_routers(
            monitor.router, extra.notification.router, extra.key_list.router, access_router
        )
        return
    # WARNING: The order of router registration matters!
    routers = [
        extra.payment.router,
        extra.notification.router,
        extra.test.router,
        monitor.router,
        owner.router,
        extra.commands.router,
        extra.member.router,
        extra.channel_member.router,
        extra.payment_check.router,
        extra.key_list.router,
        extra.goto.router,
        extra.inline.router,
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
