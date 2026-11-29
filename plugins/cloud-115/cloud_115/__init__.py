# SPDX-License-Identifier: GPL-3.0-or-later
"""115 网盘后端与影巢资源转存插件。"""

from __future__ import annotations

from movieclaw_api.plugins.keys import HOST_OPS, PLUGIN_DATA
from movieclaw_kernel import DURABLE_EVENTS, Context, plugin
from movieclaw_sdk.drives import DRIVE_BACKENDS
from movieclaw_sdk.events import SUBSCRIPTION_CREATED

from .backend import Pan115
from .transfer import on_subscription_created


@plugin(
    "cloud-115",
    title="115 网盘",
    inject=(HOST_OPS, PLUGIN_DATA, DURABLE_EVENTS),
    permissions=("drives.accounts.list", "drives.accounts.receive_share"),
)
async def apply(ctx: Context) -> None:
    ctx.contribute(DRIVE_BACKENDS, "115", Pan115())
    ops = await ctx.use(HOST_OPS).client(ctx)
    store = ctx.use(PLUGIN_DATA).scoped(ctx)

    async def handle(event) -> None:
        await on_subscription_created(event, ops=ops, store=store)

    ctx.on(SUBSCRIPTION_CREATED, handle, id="transfer-subscription-resource", durable=True)
