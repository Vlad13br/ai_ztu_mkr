from types import SimpleNamespace

from budget_bot.bot.access import AccessMiddleware


async def handler(event, data):
    return "handled"


async def test_allows_whitelisted():
    mw = AccessMiddleware([1])
    assert await mw(handler, SimpleNamespace(from_user=SimpleNamespace(id=1)), {}) == "handled"


async def test_blocks_others_and_anonymous():
    mw = AccessMiddleware([1])
    assert await mw(handler, SimpleNamespace(from_user=SimpleNamespace(id=2)), {}) is None
    assert await mw(handler, SimpleNamespace(from_user=None), {}) is None


async def test_blocks_group_chats():
    mw = AccessMiddleware([1])
    me = SimpleNamespace(id=1)
    assert await mw(handler, SimpleNamespace(from_user=me, chat=SimpleNamespace(type="group")), {}) is None
    assert await mw(handler, SimpleNamespace(from_user=me, chat=SimpleNamespace(type="private")), {}) == "handled"


async def test_stray_token_is_deleted():
    from budget_bot.bot.connect import stray_token

    class Msg:
        deleted, answers = False, []

        async def delete(self):
            Msg.deleted = True

        async def answer(self, text, **kw):
            Msg.answers.append(text)
    await stray_token(Msg())
    assert Msg.deleted and "видалив" in Msg.answers[-1]
