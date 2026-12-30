"""Ending a coding session ends what the CLI started, too."""

from __future__ import annotations

import asyncio

from nox_plugin_coding import session

from tests.unit.test_stop_children import Tree, tree

__all__ = ["tree"]


async def test_ending_the_cli_ends_its_children(tree: Tree) -> None:
    process = await asyncio.create_subprocess_exec(*tree.argv)
    await tree.started()

    await session._kill(process, None)

    await tree.assert_ended()
