import asyncio

from utils.peekable_iterator import PeekableIterator
from views.pagination import PaginationView, Page


async def agen(items):
    for item in items:
        yield item


def test_peekable_iterator():
    async def run():
        it = PeekableIterator(agen([1, 2]))
        assert await it.peek() == 1 and await it.peek() == 1  # peek doesnt consume
        assert await anext(it) == 1
        assert await it.has_next() and await anext(it) == 2
        assert not await it.has_next()
        try:
            await it.peek()
        except StopAsyncIteration:
            pass
        else:
            raise AssertionError("peek past the end")
        assert [x async for x in PeekableIterator(agen("ab"))] == ["a", "b"]
    asyncio.run(run())


def chunk(pages, per_page):
    async def run():
        return [e async for e in PaginationView.chunk_data(agen(pages), per_page, False, title="T")]
    return asyncio.run(run())


def names(embeds):
    return [[f.name for f in e.fields] for e in embeds]


def test_chunk_data_groups_pages():
    embeds = chunk([Page(str(i), "v") for i in range(5)], 2)
    assert names(embeds) == [["0", "1"], ["2", "3"], ["4"]]
    assert all(e.title == "T" for e in embeds)
    assert chunk([], 2) == []


def test_chunk_data_force_new_page():
    embeds = chunk([Page("a", "v", True), Page("b", "v"), Page("c", "v", True), Page("d", "v")], 3)
    # forcing on an empty buffer doesnt make an empty embed
    assert names(embeds) == [["a", "b"], ["c", "d"]]


class Press:
    """A button press: its own token edits the message."""
    def __init__(self, user):
        self.user, self.edits = user, []
        self.response = self

    async def defer(self):
        pass

    async def edit_original_response(self, **fields):
        self.edits.append(fields)


def test_pages_turn_with_one_edit_through_the_press():
    async def run():
        from types import SimpleNamespace
        user = SimpleNamespace(id=1)
        view = PaginationView(agen([Page(str(i), "v") for i in range(3)]), user, False, 1)  # type: ignore[arg-type]
        view.pages.append(await anext(view.generator))
        view.message = None  # type: ignore[assignment]  # an edit through the opening token would crash
        press = Press(user)
        await view.next_button.callback(press)  # type: ignore[arg-type]
        await view.next_button.callback(press)  # type: ignore[arg-type]
        assert len(press.edits) == 2 and press.edits[-1]["embed"].fields[0].name == "2"
        assert view.next_button.disabled and not view.previous_button.disabled
    asyncio.run(run())


def test_help_dropdown_restarts_the_pages_for_the_picked_category():
    async def run():
        from types import SimpleNamespace
        from cogs.server.help import HelpView, ALL

        def pages_for(category):
            return agen([Page(f"{category or 'all'} {i}", "v") for i in range(3)])
        user = SimpleNamespace(id=1)
        view = HelpView(pages_for(None), user, False, 1, pages_for=pages_for, categories=["Games", "Society"],  # type: ignore[arg-type]
                        selected=None, title="Help")
        view.pages.append(await anext(view.generator))
        view.message = None  # type: ignore[assignment]
        press = Press(user)
        await view.next_button.callback(press)  # type: ignore[arg-type]

        view.category_select._values = ["Games"]  # type: ignore[attr-defined]  # what discord sets on a pick
        await view.category_select.callback(press)  # type: ignore[arg-type]
        shown = press.edits[-1]["embed"]
        assert shown.title == "Help: Games" and shown.fields[0].name == "Games 0"
        assert view.current_page == 0 and view.previous_button.disabled and not view.next_button.disabled
        assert [o.default for o in view.category_select.options] == [False, True, False]

        view.category_select._values = [ALL]  # type: ignore[attr-defined]
        await view.category_select.callback(press)  # type: ignore[arg-type]
        assert press.edits[-1]["embed"].title == "Help" and press.edits[-1]["embed"].fields[0].name == "all 0"
    asyncio.run(run())


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
