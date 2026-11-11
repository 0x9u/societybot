import asyncio

from utils.peekable_iterator import PeekableIterator
from views.pagination import PaginationView, Page


async def agen(items):
    for item in items:
        yield item


def test_peekable_iterator():
    async def run():
        it = PeekableIterator(agen([1, 2]))
        assert await it.peek() == 1 and await it.peek() == 1  # peek doesn't consume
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
    # forcing on an empty buffer doesn't make an empty embed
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


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
