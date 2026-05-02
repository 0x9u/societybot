from collections.abc import AsyncIterator
from typing import TypeVar, Union, Generic

T = TypeVar("T")

class PeekableIterator(Generic[T]):
    # indicates end of iterator
    _sentinel = object()
    
    def __init__(self, iterator : AsyncIterator[T]):
        self._iterator = iterator
        self._peaked : Union[T, object] = self._sentinel
    
    async def __anext__(self) -> T:
        # is there buffered value from peaking?
        if self._peaked is not self._sentinel:
            value = self._peaked
            self._peaked = self._sentinel
            return value
        
        return await anext(self._iterator)

    async def has_next(self) -> bool:
        if self._peaked is not self._sentinel:
            return True
        try:
            self._peaked = await anext(self._iterator)
            return True
        except StopAsyncIteration:
            return False
    
    async def peek(self) -> T:
        if await self.has_next():
            return self._peaked
        else:
            raise StopAsyncIteration

    def __aiter__(self):
        return self
